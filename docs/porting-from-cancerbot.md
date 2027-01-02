# Porting search/matcher changes from CancerBot (CB) → EXACT

**Audience:** AI agents (and humans) porting changes from CancerBot into EXACT.
**Status:** rules of engagement. Follow them; they exist to keep ports cheap and correct.

## Why this exists
- **CB is the primary / upstream** for search & matcher logic
  (`/Users/lm/work/biblum/cancerbot`). EXACT is **downstream** and receives ported changes
  periodically.
- The therapy matcher/queryset/config code is **~95% identical** between the two repos. The cheap
  thing is to keep it that way. The expensive thing — and the #1 source of port pain — is
  **divergence**, especially *structural* divergence.
- EXACT additionally needs an **OMOP** variant of therapy matching (see
  `.gstack/omop_therapy_migration_plan.md`). The whole point of the rules below is to keep that OMOP
  delta from leaking into the code that gets ported.

## Golden rules (non-negotiable)
1. **Port verbatim. Do not "improve" during a port.** Apply the CB diff to EXACT as-is. Refactoring,
   renaming, re-styling, or restructuring ported code mid-port is forbidden — it creates drift that
   makes every *future* port conflict.
2. **Legacy-mode EXACT must stay byte-identical to CB.** The OMOP feature flag defaults **OFF**.
   With the flag off, EXACT's therapy matching must produce exactly what CB produces. A port must
   never silently change legacy behavior.
3. **All OMOP-specific divergence lives behind the seam** (`TherapyMatchProfile`, below) and the
   feature flag — never hardcoded into matcher/queryset/config bodies.
4. **Enabling refactors are upstreamed to CB first.** If a change is needed to make the seam work,
   make it a *behavior-preserving* refactor in CB, merge it there, then port it down. Never create
   an EXACT-only abstraction that CB doesn't have — CB owns the stable extension point.
5. **EXACT holds no clinical record.** Never replicate OMOP vocab tables or hierarchy expansion in
   EXACT; patient OMOP concepts are supplied by the API consumer and trial OMOP columns are owned
   and filled by CB. A patient's clinical facts arrive with the request and are never stored.

   This rule used to read "EXACT is stateless and read-only. Never add patient persistence." It was
   narrowed deliberately on 2026-09-26, not eroded, and the difference is worth stating because the
   old sentence was load-bearing: it is why EXACT could be re-seeded, re-scaled and replaced freely,
   and why compromising EXACT exposed no patient data.

   **The second of those is no longer true, and pretending otherwise is the failure mode here.** A
   saved filter set holds what somebody searched for: a disease, a treatment, a postcode, a
   distance. Keyed to a verified identity, that is health-inferable data about a named person, and
   a `SELECT` joining the table to `identity` is a diagnosis register. It arrives as "UI state"
   because that is what the page calls it; it is not what it contains. The `default` database is
   therefore sensitive from the first row, and its backups with it — which is a decision about how
   that database is handled, not a sentence in a doc, and it is owed to whoever handles it.

   What may now be stored is state about a USER of the trials page that only the trials page gives
   meaning to — saved filters, score weights, bookmarks, and which trials they registered interest
   in. Three conditions come with it, and a change that cannot meet all three does not belong here:

   - **Keyed on the identity in the verified token**, never on a parameter. `PartnerAuthentication`
     derives issuer+sub from a signature EXACT checks itself, and `AUTH_USER_MODEL` is that
     identity. The `person_id` a host sends arrives in the request body and is not bound to the
     caller (`?person_id=` is gated off for the same reason), so keying on it would let anyone
     write into anyone's rows.
   - **On the `default` alias**, never the `trials` one. That database is routinely dropped and
     restored from CB dumps; anything user-scoped there is gone at the next restore.
   - **Erasable before the first row is written**, and erasable means a PATH, not a function. A
     `forget_identity` nothing calls, nothing configures and nothing logs satisfies a code review
     and no data subject: deleting a patient in PROMOP has to actually delete this too, or EXACT
     ends up holding "this identity bookmarked these oncology trials" with no owner. The path needs
     a caller, a credential that is configured rather than defaulted to empty, a log line, and a
     way to run it by hand when the caller is broken.

   Clinical events are the edge of this. Registration interest is one, and it is moving here by an
   explicit decision that also accepted, in writing, that EXACT has no audit journal for it.
6. **Two-part self-review before EVERY PR / push — mandatory, no exceptions.** Before pushing a
   branch or opening a PR, run BOTH: (a) a **Claude fresh-context review in a separate subagent**
   (not inline — so the reviewer isn't anchored on the choices that produced the code), and
   (b) **`codex review`** (e.g. `codex review --base 2omop`). Reconcile findings and push only after
   addressing them (or consciously deferring with a tracked issue). This mirrors the global
   `~/.claude/CLAUDE.md` rule; see the dedicated section at the bottom.

## The seam: `TherapyMatchProfile`
All therapy differences (legacy vs OMOP) are expressed by selecting a profile, not by editing logic.
The profile is a small dataclass/module with **two instances** (legacy, omop) — not a plugin
framework. It must cover **every profile-dependent operation**, because OMOP leaks through "small"
hardcoded spots otherwise:

- **Field-name groups** — required/excluded field names for therapies, therapy_components,
  therapy_types, planned, supportive (legacy `therapies_required` … vs `omop_therapies_required` …).
- **No-prior-therapy predicate fields** — the empty-list filter in
  `eligible_for_therapy_related_things_from_lines` (`trials/querysets/trial.py:~1036`) currently
  hardcodes the three legacy `*_required` fields; it must read them from the profile.
- **Patient concept-set builder** — returns the three explicitly named sets (therapies / components /
  types) **plus an answered/unknown/no-therapy state**, NOT bare lists (see semantics rule below).
  - legacy impl = today's internal-M2M expansion (therapy → components → categories).
  - omop impl = read the consumer-provided OMOP concepts flat (no expansion in EXACT).
- **Display-label / detail resolver** — matcher detail output
  (`user_to_trial_attr_matcher.py:~202`) builds labels/display maps, not just raw sets; these are
  profile-dependent too.
- **Generic field access** — the generic matcher access point
  (`user_to_trial_attr_matcher.py:~339`) and config/count/detail metadata
  (`THERAPIES_ATTRS_UNDERSCORED`, `TRIAL_ATTRS_JSON_AS_A_LIST`, `SUBFORM_ATTRS_MAPPING`) must resolve
  through the profile.

Keep it thin: an operations profile with the items above, two concrete profiles, no method forking.

## Semantics that MUST be preserved (easy to break)
- Distinguish three patient states end-to-end: **"no therapy"** vs **"unknown / not answered"** vs
  **"resolved to an empty set"**. The matcher's matched / not_matched / unknown outcomes depend on
  this (`therapy_related_things_mismatch_status()`, `_match_therapy_things()`). Under OMOP an empty
  consumer set must NOT be silently read as "unknown".
- Required-empty = trial imposes no requirement (match). Excluded overlap = hard reject. Patient
  empty/unknown = do not filter in queryset; matcher may return `unknown`.
- Authoring-level symmetry: trial fields (CB-authored) and patient concepts (consumer-supplied) must
  use the same OMOP leveling, especially for exclusions — an over-broad patient set can spuriously
  trigger `*_excluded`.
- **A stored 0 is "not entered" unless the field opts in and the host proves it is a reading.**
  ANC, platelets, haemoglobin, WBC, ALC, clonal plasma cells, FLIPI, eGFR, creatinine clearance
  and total/direct bilirubin carry `zero_is_a_reading` (cb#5986/#6045, EXACT #786/#509/#3124);
  every other numeric field keeps the legacy 0 = blank/unknown rule, even with a marker, and
  ULN ratios use the same field policy (`get_uln_value` returns 0 for a confirmed zero bilirubin,
  None for an unconfirmed/blank zero). The proof — CB's `zero_is_confirmed_answer` over `user_confirmed_fields` /
  the PROMOP record — is host state, and the package holds no record. CB's
  `_narrow_for_zero_readings` pre-filter is therefore **not** ported; the package reads a marker
  the host sets on the patient (`_confirmed_zero_readings`, see
  `exact_matching/patient_info/zero_readings.py`). EXACT's PROMOP row adapter derives it from a
  populated source column or a `user_edited_fields` edit, and the package's `PatientRecordSurface`
  derives the same marker (#6045 source mappings for WBC/ALC/clonal plasma cells, plus eGFR/CrCl/
  total bilirubin for #509; direct bilirubin has no canonical source, so only a self-named direct
  field/edit can prove it); an inline payload may name it, and its own lab value cannot
  prove itself (the retired seed wrote the same 0). A host that has not adopted the contract keeps
  the legacy behaviour, so this is not a port to "fix" by adding a second filter. **CB must set
  this marker in the same change that deletes its pre-filter** — otherwise its confirmed zeros fall
  back to Unknown on the next package bump. The #509 renal/liver opt-ins are currently EXACT-first
  and still need the matching CB port; they are not yet CB parity. For a
  disease-gated numeric criterion with a confirmed zero (ALC is CLL-only), the package queryset
  applies a trial-scoped disease check using the trial's own disease title, case- and
  whitespace-insensitively, like CB's `_narrow_for_zero_readings`; non-applicable trials are not
  narrowed. The confirmed zero also feeds the clinical derivations that read the raw value (a
  haemoglobin of 0 meets CRAB's anaemia criterion, which moves `meets_crab` and `progression`; a
  confirmed 0% clonal plasma cell count resolves `meets_slim_s_sixty_percent` to False, moving
  `meets_slim` from Unknown to False when the other SLiM inputs are known); that is CB parity, not
  drift. A floor outside the attribute's `sane_range` is still nullified as
  "not in the canonical unit yet", for a confirmed zero too — CB's pre-filter applies the same
  band.
- **Hepatic and haematological adequacy are investigator-assessed (cb#6155).** Both mapping
  entries carry `investigator_assessed: True`: a trial requiring adequacy is `unknown` (POTENTIAL)
  whatever the patient answered, Yes included; a trial not requiring it is `matched`.
  `is_attr_blank` always reads them blank (so the counts put the trial in the potential tab), no
  fill-in list ever offers them (mapper, typed runtime, the backend for hosts older than cb#6155,
  and the federation detail page's legacy "Missing attributes" row heuristic),
  `profile_completeness` leaves them out, and the graph's `answeredReview` takes a Yes as
  well as a No. The cb#5986 "answered No is not a fill-in" rule (`false_is_an_answer`) stays in the
  code but no live field relies on it alone.

## Port workflow (do this every time)
1. Identify the CB commit/diff range to port.
2. Apply the CB diff to EXACT **as-is** for matcher/queryset/config bodies.
3. Resolve conflicts ONLY in: (a) the profile/seam module, (b) EXACT's known structural adaptations
   (dispatch tables — see below). Do **not** alter ported logic to resolve a conflict.
4. If the CB change introduces a **new therapy/trial field or a new field reference**, add it to the
   profile in **both** repos (upstream to CB first), never hardcode it in EXACT.
5. If the CB change touches **patient-therapy set construction**, route it through the profile's
   set-builder; ensure the OMOP profile has a matching (often no-op / consumer-provided) variant.
6. Run verification (below). Keep the OMOP flag OFF for the port itself.

## Known intentional divergences (do NOT "fix" or mistake for drift)
These already differ from CB on purpose. Leave them; do not try to re-sync them to CB:
- EXACT uses **dispatch tables** for custom_search (`trials/querysets/trial.py` `_CUSTOM_SEARCH_*`,
  matcher `_CUSTOM_SEARCH_NAMED_HANDLERS`) vs CB's `if/elif` chain.
- **FLIPI zero and dispatch (#3124).** The patient payload carries the computed
  integer `flipi_score`; CB owns the five-input calculation. EXACT keeps a
  dedicated `flipi_score` dispatch entry and `eligible_for_flipi_score(...,
  skip_blank=False)` because the generic `min_max_value` helper treats 0 as
  blank. A zero is a reading only when the host proves it: the record adapter
  adds `flipi_score` to `_confirmed_zero_readings` when the record column holds
  0, and `PROMOP_ZERO_SOURCES` carries the same name. `flipi_score_options`
  survives only as a `normalize` fallback for a payload with no score.
- **Mutation catalog (#5297).** `trials/services/genetic_mutation_catalog.py` is a verbatim
  copy of CB's module and the loader lists match CB. The EXACT-only parts are:
  `trials/services/loaders/reconcile_genetic_mutations.py` (deletes the codes CB's migrations
  0456-0460 retire, because EXACT owns no trials-DB data migrations; `seed_reference_data` calls
  it before loading), the loader's tuple guard (it removes a row that already holds the corrected
  `V422del` label under another code and keeps the canonical code, since `promop_adapter` always
  emits that code; the module's `PREVIOUS_LABELS` carries that derived code so an answer stored
  against it still renders a label), and `promop_adapter._mutation_code` (normalizes PROMOP's
  display labels through the catalog transform, case-insensitively for the stable `V422del`
  title). The mutation lists carry no PALB2; #4812 is a separate port.
- EXACT extracted `_match_therapy_related_things` / `_match_therapy_things` helpers.
- `websearch_to_tsquery` (EXACT) vs legacy tsquery (CB).
- `expand_receptor_values()` for ER/PR/HR (EXACT only).
- Parent-stage regex matching (EXACT only).
- DB routing / read-only trials DB / OMOP fields (EXACT only).
- **`tri_boolean` coverage (#788).** CB presents roughly forty patient answers
  with CB's `tri_boolean` type and Yes/No/Unknown options (its
  `TRI_BOOLEAN_FIELDS`); EXACT presents
  `hepaticAdequacyStatus` / `haematologicalAdequacyStatus` and the eleven
  "refractory to" answers (cb#5684), and the rest as plain `boolean`. Those are ported as-is (the row carries the type, the
  options and the nullable `uvalue`); widening the vocabulary to the remaining
  answers is separate presentation work, not matching drift.
- **Patient language pairs are built by EXACT** (`trials/services/omop/patient_languages.py`,
  no CB counterpart on purpose). An exception to golden rule 5: PROMOP serves
  `english_*`/`spanish_*` capability booleans and EXACT turns them into
  `"<language_concept_id>:<skill_concept_id>"` pairs from the `Language` / `LanguageSkillLevel`
  vocab rows it reads, instead of PROMOP emitting a pair field (promop#1635 was closed for this).
  In split-DB mode those rows are in the CB trials DB, so patient and trial pairs come from the
  same rows. PROMOP unrolls only English and Spanish, so a trial language beyond those drops out
  of the OMOP requirement; `check_omop_languages_readiness` lists such languages as a warning.
  The `EXACT_OMOP_LANGUAGES` readiness gate (`trials/services/omop/languages_readiness.py`)
  refuses the OMOP path while the vocab is unloaded, while the trial column is out of step with
  the legacy list or with the vocab ids, and while any trial's language requirement maps to no
  pair at all (cancerbot-org/cancerbot#5356).
  On the OMOP path the patient also carries which languages were ASKED (any of the four
  booleans non-null), and the verdict distinguishes "asked, does not have the skill"
  (not_matched, excluded) from "never asked" (unknown, potential). That honours the rule above
  that an empty consumer set must not read as unknown. The state model is written down in
  `patient_languages.py`; queryset, matcher, potential count and attrs-to-fill-in share it
  through `exact_matching/omop/languages_verdict.py`.
- **The legacy language path has the same asked state** (#605, ported from cb-like-trials
  #597/#607; fixes #591 on this line). `resolve.languages_skills_from_capabilities` turns the
  same eight booleans into legacy codes (`languages_skills`, speak/write only) and
  `languages_asked`; `exact_matching/patient_info/language_capability.py` applies the same five
  cases over codes. `resolve.translate_language_capabilities` builds the legacy fields first
  (keeping the booleans) and the OMOP pairs second, so both paths have their input whichever the
  readiness snapshot picks. Callers that send codes and no booleans keep the plain overlap.
- **The graph payload carries five buckets plus one EXACT-only bucket (#794).** `_bucket_by_matching_type`
  matches CB's helper bucket-for-bucket — `matched`, `notMatched`, `missing`, `notEvaluated`
  (cb#4881), `answeredReview` (cb#5986/cb#6044) — and the federation frontend draws all five.
  One asymmetry to know before "fixing" it: nothing in EXACT emits `notEvaluated` today — both
  call sites feed the helper this matcher's own rows, and it treats an out-of-band threshold as no
  constraint and reports it `matched`; CB's guarded reporting (cb#4881) is not ported. The key is
  part of the shared renderer contract and exists for a future port, not because a producer fills
  it. `answeredReview` is narrower than CB's too: the typed inventory
  (`exact_matching.contracts.inventory.CRITERIA`, 55 fields) does not include the two adequacy
  answers, so only the legacy templates produce such a row today. The helper is shape-agnostic, so
  a typed adequacy criterion will land in the same bucket without a graph change.
  EXACT additionally emits **`systemUnavailable`** for a row whose patient field is
  `unavailable`/`unsupported` in the typed runtime (a system gap, not a missing answer). CB has no
  such bucket; a CB-fed payload simply never fills it, so a renderer must treat it as optional. The
  federated remote draws it in the "Not evaluated" band, together with `notEvaluated`: in both
  cases nothing was compared.
  The two payloads are otherwise interchangeable, which is what lets one vendored remote serve
  both. Port-level adaptations in `trials/api/graph_view.py` (not drift, not verbatim either):
  EXACT's graph has no `trials/matching/explain` module, so the answered-without-verdict predicate
  lives inline in the view rather than as CB's `explain.answered_without_verdict`, and CB's
  `is_answered_for_fill_in` is not ported because EXACT's fill-in list uses
  `answered_false_is_not_missing` from the mapper instead. The keyword-only, required
  `patient_info` signature is CB's own, not an EXACT change.
Maintain an up-to-date inventory of these so agents can tell *intended* divergence from *drift*.

- **What EXACT could not read keeps a treatment history open (cb#5684).** CB's
  `refractory_exposure.py` proves "never received this drug" from the whole record. EXACT drops
  or clears some of it on the way in: PROMOP's supportive therapies are free text, a line
  without a known code or concept becomes blank, and `normalize` clears the record of a patient
  with no prior therapy. So the hosts name what was lost: `_unread_therapy_columns` (the PROMOP
  adapter, `_build_in_memory`, `PatientRecordSurface`) and `_no_prior_therapy_conflicts`
  (`_build_in_memory`, before normalization). Both make the answer Unknown, never "never
  received". CB keeps the whole record and sets neither.
  PROMOP is the source of truth about the patient, and EXACT does not second-guess it. Its count
  of lines, zero included, is a lower bound until `therapy_history_complete` is true, so an
  unconfirmed history rules no drug out. Every drug in `therapy_component_ids` was received. A
  drug missing from a confirmed record is a PROMOP defect and is fixed there (promop#3494).
  For an unconfirmed "no prior therapy" the fill-in list names `prior_therapy`: EXACT has no
  attribute for the confirmation, so a PROMOP host should ask for that instead.
  Under OMOP therapy a line is a concept_id; the helper reads it as the one `Therapy` that has
  this concept_id, and as unknown when none or several do.
  The regimen name of a `PatientRecordSurface` is not a code, so such a record rules no drug
  out.
- **Tri-state subform answers (cb#5684).** The eleven "refractory to" answers have the
  `tri_boolean` type and its options in the subform. Their `value` stays a nullable boolean, as
  every EXACT value does; CB sends `'true'` / `'false'` / `''`.
- **Renal criteria presentation name (cb#5987/#6132).** EXACT exposes the
  criteria column as `renalAdequacyCriteriaRequired`; CB aliases the same column
  to `renalAdequacyRequired` and uses that name to replace its retired Boolean
  row. The matching attribute is `renal_adequacy_criteria` in both; only the
  Trial Details key differs on purpose.
- **Disease applicability is patient-side in EXACT, trial-side in CB.** The
  mapper gates `disease` entries on the patient's code; CB's host matcher gates
  on the trial's. Pre-existing for every disease-scoped entry; the `disease`
  criterion itself normally removes cross-disease trials first. Do not "fix"
  one side without the other.

## Deploy order: trial columns come from CB
EXACT never migrates the CB-owned trials DB (`exact/db_router.py` `allow_migrate`, unless
`TRIALS_DB_MIGRATE`), yet every Trial query SELECTs every concrete field. So a column EXACT's
`Trial` model gains must exist in the trials DB **before** an EXACT build containing it is
deployed, or every trial query fails with `UndefinedColumn`, whatever feature flag is set.

- `omop_languages_skills_required` (EXACT migration 0023): apply **CB migration 0421** to the
  trials DB EXACT reads first. As of 2026-09-29 that migration is on CB's `promop` branch, not
  yet on CB `dev`/`main`.
- Ionized / albumin-corrected / combined OR calcium trial columns (EXACT migration 0031,
  cancerbot#6282): apply **CB migration 0486** to the trials DB EXACT reads first. It is on
  CB's `promop` branch (merged as CB #6286) and adds the six nullable trial columns.
- Five refractory drug and class lists (EXACT migration 0032, cancerbot#5684): apply **CB
  migration 0503** to the trials DB EXACT reads first. As of 2027-01-02 it is on CB `dev` only
  (merged as CB #6404), not on `promop` or `main`.
- Then load and backfill (`load_language_omop_concept_ids`,
  `backfill_omop_languages_skills_column`). In split-DB mode both write the `trials` models,
  which route to the CB trials DB, so **CB runs them there** (CB has the same commands). EXACT
  runs them only in single-DB (local) mode. Then run `check_omop_languages_readiness` (EXACT,
  read-only) before setting `EXACT_OMOP_LANGUAGES`. The flag falls back to legacy on its own
  while not ready.

## Anti-patterns (never do during a port)
- Restyling/restructuring ported code to EXACT conventions.
- Hardcoding `omop_*` (or legacy `therapies_required` etc.) field names in active matcher/queryset/
  config code.
- Building a general plugin/strategy framework where a 2-instance profile suffices.
- Adding patient state to EXACT, or porting CB's internal-M2M expansion into EXACT's OMOP path.
- Letting a port flip the OMOP flag or change legacy output.

## Guardrails / CI (detect drift early)
1. **Drift detector** — a CI script comparing normalized therapy-relevant files (or AST/function
   bodies) between CB and EXACT, with an **allowlist** for the profile module and the known
   structural divergences above. Fails when unexplained divergence grows.
2. **Hardcoded-field scanner** — fails if active matcher/queryset/config code introduces raw
   `therapies_required`, `therapy_components_required`, `therapy_types_required`, etc. (or their
   `omop_*` forms) **outside** the profile module.
3. **Parity test** — legacy-mode EXACT output must equal CB output on a shared corpus; OMOP-mode
   tested separately.

## Verification before declaring a port done
- **Two-part self-review run and reconciled (see below) — required before push/PR.**
- `python manage.py makemigrations --check` → "No changes detected" (if models touched).
- Therapy matcher/queryset/config tests pass.
- Drift detector + hardcoded-field scanner pass.
- Legacy parity unchanged; OMOP flag still OFF by default.

## Mandatory: two-part self-review before every PR / push
This is not optional and applies to **every** branch push / PR (not just therapy ports). It mirrors
the global `~/.claude/CLAUDE.md` rule and is the project's standard.

1. **Claude fresh-context review** — spawn a **separate subagent** (Agent tool), not an inline
   review, and have it review the diff cold (e.g. `git diff <base>`), checking correctness, CB
   parity, and the rules above. A fresh context avoids anchoring on the authoring choices.
2. **codex review** — run `codex review` against the PR base (e.g. `codex review --base 2omop`,
   or `--uncommitted` for a pre-commit pass).

Reconcile both: fix what they surface, or defer consciously with a tracked GitHub issue (note it in
the PR/commit). Only then push / open the PR. A `git push` PreToolUse hook prints this checklist as a
reminder, but the review itself is the author's responsibility — the hook cannot run it for you.
