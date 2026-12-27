# PatientRecord read adaptation in EXACT

This inventory compares CB `f85382e`'s `trials/matching/promop_surface.py`
with EXACT's `trials/services/patient_info/promop_adapter.py`. It records the
scope of #627, not a claim of complete CB/EXACT behavioral equivalence.
EXACT remains stateless: this path constructs a request-local DTO and never
writes to PROMOP or persists patient data.

## Canonical lab fallbacks (#627, #631)

| Matcher field | PatientRecord source | Source unit / scale |
| --- | --- | --- |
| `white_blood_cell_count` | `wbc_count_thousand_per_ul` | Multiply by 1000, pair with `CELLS/UL` |
| `platelet_count` | `platelet_count_thousand_per_ul` | Multiply by 1000, pair with `CELLS/UL` |
| `hemoglobin_level` | `hemoglobin_g_dl` | `G/DL` |
| `lactate_dehydrogenase_level` | `ldh_u_l` | U/L, unchanged |
| `lactate_dehydrogenase_level_uln` | `ldh_upper_limit_normal` | U/L, unchanged; MIPI uses it, absent/non-positive falls back to 250 |
| `liver_enzyme_levels_alt` | `alt_u_l` | U/L, unchanged |
| `liver_enzyme_levels_ast` | `ast_u_l` | U/L, unchanged |
| `liver_enzyme_levels_alp` | `alkaline_phosphatase_u_l` | U/L, unchanged |
| `creatinine_clearance_rate` | `creatinine_clearance_ml_min` | mL/min, unchanged |
| `estimated_glomerular_filtration_rate` | `egfr_ml_min_173m2` | mL/min/1.73m², unchanged |
| `serum_calcium_level` | `serum_calcium_mg_dl` | `MG/DL` |
| `ionized_calcium_level` | `ionized_calcium_mg_dl` | `MG/DL` |
| `albumin_corrected_serum_calcium_level` | `albumin_corrected_serum_calcium_mg_dl` | `MG/DL` |
| `serum_creatinine_level` | `serum_creatinine_mg_dl` | `MG/DL` |
| `serum_bilirubin_level_total` | `bilirubin_total_mg_dl` | `MG/DL` |
| `pd_l1_tumor_cels` | `pd_l1_tumor_cells` | Same percentage; matcher name retains its historical typo |

For these fallbacks, reliable direct values take precedence, including zero.
When a direct value is absent/null/blank text, its canonical fallback also supplies the
corresponding unit: a stale direct unit must not reinterpret the fallback.
Malformed/non-finite canonical readings remain unknown. This assumes the
named canonical source units; it does not repair upstream ingest-unit errors.

For PROMOP-shaped inputs carrying the canonical renal-source columns (present
even when null), a valid supplied eGFR (direct
`estimated_glomerular_filtration_rate` before canonical
`egfr_ml_min_173m2`, including zero) is the **published** eGFR on both paths
(#811): `PatientRecordSurface.estimated_glomerular_filtration_rate` and the
server-side PROMOP builder / normalize-promop-row -> inline federation DTO
boundary. A stored direct eGFR is preserved even when the canonical renal
columns are null or omitted, and normalize-promop-row materialises those source
columns so the federated inline payload keeps the same shape. A malformed
stored value falls through to the next stored source and then to the
creatinine pair, so the #810 malformed-direct plus canonical-zero case
publishes zero on both. The creatinine pair computes the published value only
when no valid stored eGFR exists, and it still feeds the conservative renal
screen. Ordinary legacy inline payloads without those canonical renal-source
columns retain their existing normalization behavior. On this renal path no
private/trusted marker is accepted from a client; source values remain ordinary
untrusted clinical input. (The one provenance key a payload may carry,
`_confirmed_zero_readings`, is scoped in
[`porting-from-cancerbot.md`](porting-from-cancerbot.md) and proves only which
stored zeros are answers — the same client already sends every clinical value
itself, so it grants no visibility it did not have.)

The published value is what the direct
`estimatedGlomerularFiltrationRateMin/Max` criteria read. The aggregate
`renal_adequacy_status` (and `renal_adequacy_criteria`) is a different question
and keeps its existing conservative rule: it screens on the worse of the
supplied and the pair-derived eGFR on both paths. A supplied eGFR of 90 beside
a creatinine implying ~20 therefore publishes 90 and satisfies an explicit
eGFR threshold, while the adequacy flag stays negative; a stored 0 beside a
pair implying 129.93 publishes 0 and fails the threshold, while the screen also
uses 0. That asymmetry predates this port on the CB side and is intentional;
it is not a second source of truth. Negative or otherwise out-of-band values
are passed through as readings here, as they already are on the direct path;
range guards are tracked in #632.

WBC is the exception: CB documents its populated alias as an unreliable,
unscaled copy. A non-blank canonical WBC source therefore wins over that alias,
including one that cannot be parsed — the alias may be the 1000x-low copy, so
the honest answer is unknown. A blank/whitespace canonical WBC is treated as
"no canonical reading" and leaves an existing direct value/unit intact.
Old payloads without a canonical WBC reading retain their direct value/unit.

ANC and ALC follow the same rule for the same reason (#628): CB reads ANC from
`anc_thousand_per_ul` (the direct column is a co-populated copy of the same
number, 1000x low) and ALC from `alc_thousand_per_ul` (the direct column was
filled without the ×1000). Both scale by 1000 into cells/µL; ANC also pairs the
`CELLS/UL` unit, which `get_value()` then converts to EXACT's configured basis.
ALC has no unit field on either side.
In this path a reading must also survive the matcher's own unit conversion.
EXACT compares WBC on its documented cells/L basis, so a finite cells/µL
source value can still overflow to infinity when converted. A conversion that
leaves the finite range is reported as unknown rather than published or
compared; ordinary values are unaffected. The cells/L contract itself is not
changed.

`preexisting_conditions` is a list of category **codes**, not category PKs.
The DTO boundary seeds `_pre_existing_condition_codes_cache` on the request-local
patient, as CB's surface does, for both the PROMOP builder and federation inline
path. It must not send these
codes through the inline builder's `pre_existing_condition_categories` PK
lookup. Empty lists remain unknown unless the separate asserted-none flag
settles that state. This does not change precedence for contradictory
`no_pre_existing_conditions` inputs (CB #5501).
If a caller also supplies the legacy category-PK input, that explicit native
input retains its existing precedence; an empty source list must not hide
its categories. Without PK input, non-string/blank elements are ignored
without discarding known source codes. Graph serialization uses the same
category-code reader as matching so those codes are not lost in responses.

## Ionized and albumin-corrected calcium (#6282)

The direct calcium pairs (`ionized_calcium_level` and
`albumin_corrected_serum_calcium_level` with their `_units`) win when reported;
otherwise PROMOP's canonical `*_mg_dl` read-models supply the value in mg/dL.
The reported corrected value also wins over the total-calcium-plus-albumin
formula, and `MMOL/L` converts through `SerumCalciumConvertor`. A
PROMOP-backed patient (the record surface or a PROMOP row) never fabricates
corrected calcium by pairing independently extracted total calcium and
albumin: PROMOP's same-day derivation owns that value. The normalized row
carries provenance so the federated inline path keeps the same distinction,
and Trial Details exposes the canonical read-model as non-reported (read-only)
input. Combined OR bounds are stored as JSON on the trial and matched by the
package's `or_min_max_value` handler and SQL prefilter; missing patient
measurements or malformed/out-of-range bounds remain unknown (potential), never
a false exclusion.

## Fractional stored readings and integer trial bounds (#6263)

Stored eGFR keeps its precision on the read paths: `PatientRecordSurface` and
the direct `normalize_promop_row -> _build_in_memory` path publish the stored
`Decimal` unchanged. `build_patient_info_from_promop_row` converts it to
`float`, and the normalized-row JSON transport (`JSONRenderer` -> `json.loads`
-> `_build_in_memory`) also turns it into a JSON number/`float`. The stored
precision is therefore preserved in Python on the surface/direct paths, while
the JSON/PROMOP-builder transport uses binary float precision; that transport
rounding is not a reason to truncate the reading. Trial Details and the
normalized JSON row carry the fractional value. The trial attribute metadata's
`utype` remains `"int"` because the trial bound is an `IntegerField`; that
presentation metadata does not truncate the patient value.

The trial eGFR bounds (`estimated_glomerular_filtration_rate_min/max`) are
integer columns, and their comparisons are inclusive:
`trial_min <= patient_value` and `trial_max >= patient_value`. The per-trial
matcher compares the numeric values directly. Search
(`TrialQuerySet.eligible_for_min_max_value`) applies the equivalent
directional integer lookup only when the real trial field is an
`IntegerField`: `trial_min__lte = floor(patient_value)` and
`trial_max__gte = ceil(patient_value)`. This keeps fractional and negative
readings agreeing between `attr_match_status` and `filter_by_patient_info`
while leaving blank/zero handling, `sane_range`, disease scope,
`equal_bounds_are_ceiling`, and `DecimalField`/`FloatField` trial bounds
unchanged. In particular, `60.5` against max `60` is `not_matched` and
excluded, while `60.5` against min `60` is matched and included; `59.5`
behaves in the opposite direction.

## Remaining CB surface inventory

These are explicit scope boundaries, not allowances to conceal new drift:

| CB surface entry/group | EXACT status / owner |
| --- | --- |
| `stem_cell_transplant_date <- sct_date` | Existing clinical adapter from #624; derived days are matcher-owned |
| PT/aPTT ULN and swallowing | Existing same-name source fields from #624 |
| ANC and its paired unit; ALC | Canonical thousands/µL source wins over the unscaled/unreliable alias for ANC and ALC too (#628) |
| `disease` case/whitespace adapter | CB explicitly normalizes supported titles; not changed by this lab slice |
| `gender` (`U -> UN`) | EXACT has its own gender normalization/unknown handling; not asserted equivalent here |
| `patient_age` unknown-DOB sentinel guard | CB checks Person provenance; EXACT's flat row adapter does not establish the same provenance. Remains a known audit boundary, not a guessed age correction |
| `cytogenic_markers` spelling and vocabulary | PROMOP's `cytogenetic_markers` column and canonical vocabulary are translated into CB's codes on the PROMOP path (#590/#461). Legacy titles/codes resolve against CB's `CytogenicMarker`, not the retired `Marker` table (#658) |
| Supportive therapy text -> structured rows | Intentionally unresolved; CB treats it as type-incompatible, EXACT has existing text clearing; #231/#384 |
| RBC | Not a canonical fallback in CB `_FIELD_MAPS`; existing host contract differs, outside #627 |
| Direct bilirubin | No corresponding PatientRecord canonical source in the audited contract; do not substitute total bilirubin |

Other CB `_FIELD_MAPS` entries are the paired `*_units` fields listed above.
CB's derived routes (MIPI, progression), therapy-unknown filtering,
geography and schema metadata are outside the scalar fallback table. Hepatic
and haematological adequacy are not derived since cb#5986: they are qualitative
Yes/No/Unknown answers read from the PatientRecord columns (`promop#2957`); an
absent value is Unknown. Related behavioral work: #626, #629, #630, #621 W3;
cross-host regression gate:
`cancerbot-org/cancerbot#5510`. No OMOP flag, CB dependency pin or deployment
authorization changes as part of this contract.

## Catalog/runtime repair (#658)

The PROMOP adapter loads only the reference needed by a supplied field. Therapy
resolution combines only `Therapy` and `TherapyComponent`. ER/PR/HR/HER2 reuse
the package's `receptor_status_code`: generic Positive carries no expression
level; Equivocal and Borderline do not establish low expression. Exact catalog
titles for an expression-specific result still resolve. HRD stays separate.

Marker titles/codes resolve against the separate, existing CB tables
`trials_cytogenicmarker` and `trials_molecularmarker`, on their own axes. The
standalone migration creates these current-model mirrors and copies an existing
standalone taxonomy without deleting its legacy rows. The standalone seed loader
retains its existing definitions, separated by category. Neither is a CB catalog
repair or permission to run EXACT migrations against an external trials database.
The 43 additional Trial fields belong to #659, not this repair.

PROMOP marker normalization validates every token before publishing a set:

- Blank/explicit Unknown remains unknown; standalone `none` asserts absence.
- Duplicate tokens and many-to-one known aliases are deduplicated, not mistaken
  for missing coverage. Known catalog codes preserve their canonical case and
  survive repeated normalization.
- An unsupported token, wrong-axis code, malformed assessment, or `none` mixed
  with positive/unknown tokens returns **422 `unsupported_patient_vocabulary`**.
  It never publishes a resolved subset or an empty negative assessment.
- A needed catalog that is empty or lacks its required table/columns returns
  **503 `patient_vocabulary_unavailable`**. Other database errors are not relabeled
  as missing vocabulary. Error bodies contain no patient values.

This applies to the normalizer endpoint and the server-side PROMOP builder,
including search/details using that builder. It does not reinterpret arbitrary
legacy inline `patient_info`. Resolving every token does **not** prove that every
possible marker was tested: per-marker completeness and source capability remain
the versioned contract/CB-first seam work in #660/#661. No OMOP flag is enabled.

Myeloma-related-disorder options display the existing fixed six-code boolean-source
contract, with the same labels as migration 0026. Matching still uses those six
source booleans and preserves unknown versus negative; an empty/missing myeloma
reference table no longer prevents unrelated details/options. No new disorder or
OMOP mapping is inferred from this display-only contract.
