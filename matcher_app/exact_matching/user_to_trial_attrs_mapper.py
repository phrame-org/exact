import datetime as dt
import re

import inflection
from django.db import models
from django.db.models import Q

from exact_matching.attribute_names import AttributeNames
from exact_matching import stage_hierarchy
from exact_matching.omop.languages_match_profile import (
    LANGUAGES_MATCH_PROFILE, LEGACY_LANGUAGES_MATCH_PROFILE, omop_languages_enabled,
)
from exact_matching.patient_info import language_capability as legacy_languages
from exact_matching.patient_info.language_capability import (
    asked_languages as legacy_asked_languages,
    held_codes as legacy_held_codes,
    verdict as legacy_language_verdict,
)
from exact_matching.omop.genomic_findings import MUTATION_COLUMNS
from exact_matching.omop.genomics import omop_genomics_enabled
from exact_matching.omop.languages_verdict import language_verdict, language_verdict_sql
from exact_matching.patient_info.configs import (
    THERAPY_LINES_ATTRS_UNDERSCORED,
    TRIAL_ATTRS_EMPTY_LIST_MEANS_UNCONSTRAINED,
    TRIAL_ATTRS_JSON_AS_A_LIST,
    USER_TO_TRIAL_ATTRS_MAPPING,
)
from exact_matching.patient_info.last_treatment import parse_date
from exact_matching.patient_info.patient_info_attributes import PatientInfoAttributes
from exact_matching.utils import disease_attr_applies


# The therapy criteria split by which matcher leg decides them. The regimen leg
# reads the patient's raw values, so it stays decidable even when the graph
# cannot expand them; the component and type legs do not (#5013).
_REGIMEN_ATTRS = ('therapies_required', 'therapies_excluded', 'therapies_required_all')
_COMPONENT_AND_TYPE_ATTRS = (
    'therapy_types_required', 'therapy_types_excluded',
    'therapy_components_required', 'therapy_components_excluded',
    # cb#6084: the all-of legs are decided by the same expansion as their any-of
    # siblings, so they belong to the same split.
    'therapy_types_required_all', 'therapy_components_required_all',
)


def _trial_column(user_attr, trial_attr_name):
    """The trial column the count SQL reads for ``user_attr``.

    Every attr reads its config ``attr``, except ``languages_skills``, whose column
    comes from LANGUAGES_MATCH_PROFILE so the count flips with EXACT_OMOP_LANGUAGES
    together with the queryset and the matcher.
    """
    if user_attr == 'languages_skills':
        return LANGUAGES_MATCH_PROFILE.languages_skills_required
    return trial_attr_name


def _languages_open(trial, patient_info):
    """Whether "languages" is still an open question for this trial and patient.

    With a known patient whose state is known, the language requirement is open
    exactly when that trial's verdict is unknown (state-model cases 2 and 4): the
    OMOP verdict on the OMOP path, the legacy one when PROMOP's asked set is known
    (#605). Otherwise every trial with a language requirement may ask, as before.
    """
    if patient_info is None:
        return True
    if not omop_languages_enabled():
        asked = legacy_asked_languages(patient_info)
        if not asked:
            return True
        required = getattr(trial, LEGACY_LANGUAGES_MATCH_PROFILE.languages_skills_required)
        return legacy_language_verdict(required, legacy_held_codes(patient_info), asked) == 'unknown'

    service = PatientInfoAttributes(patient_info)
    held, asked = service.get_language_held_ids(), service.get_language_asked_ids()
    if not held and not asked:
        return True
    required = getattr(trial, LANGUAGES_MATCH_PROFILE.languages_skills_required) or []
    return language_verdict(required, held, asked) == 'unknown'


def _not_a_fill_in(service, name):
    """Whether `name` must not be offered as a fill-in although its verdict is `unknown`.

    - `investigator_assessed` (cb#6155): no answer changes the verdict, so it
      is never asked, whatever the patient answered and with no patient at all.
    - `false_is_an_answer` (cb#5986): an explicit No is a complete answer.
    """
    meta = USER_TO_TRIAL_ATTRS_MAPPING.get(name, {})
    if meta.get('investigator_assessed'):
        return True
    if (name == 'last_treatment' and service is not None
            and service.last_treatment_is_known()):
        return True
    return (service is not None and bool(meta.get('false_is_an_answer'))
            and not service.is_answer_missing(name))


def answered_false_is_not_missing(names, patient_info):
    """Drop the attributes a verdict of `unknown` must not turn into a fill-in.

    cb#5986: the verdict for a required qualitative adequacy stays `unknown`
    (POTENTIAL) when the answer is No, but No is a complete answer — it must
    not be offered as a fill-in. cb#6155: an `investigator_assessed` attribute
    is never offered, answered or not. Shared with the typed runtime and the
    backend, which build their lists from verdicts rather than from this mapper.
    """
    service = PatientInfoAttributes(patient_info) if patient_info is not None else None
    return [name for name in names if not _not_a_fill_in(service, name)]


class UserToTrialAttrsMapper:
    def potential_attrs_for_trial(self, trial, counts, patient_info=None):
        service = PatientInfoAttributes(patient_info) if patient_info is not None else None

        def item(trial_attribute_name, user_attribute_name, trial_obj, cnt):
            # Emptiness is judged on the column matching reads; the label keeps the
            # config name (only languages_skills differs, see _trial_column).
            value_attribute_name = _trial_column(user_attribute_name, trial_attribute_name)
            if getattr(trial_obj, value_attribute_name) is None:
                return
            if (trial_attr_meta.get("false_is_not_a_restriction")
                    and getattr(trial_obj, value_attribute_name) is False):
                return

            # #5986: an explicit No is an answer, not a blank to fill in; cb#6155:
            # an investigator-assessed attribute is never asked. The trial still
            # stays POTENTIAL for matching; only the UI list drops the row.
            # Matching/counts keep reading it as blank via is_attr_blank.
            # cb#5652: washout can stay Potential even with a recorded
            # last_treatment date, but that known date is not a missing-answer
            # task for the UI to fill in (shared _not_a_fill_in policy).
            if _not_a_fill_in(service, user_attribute_name):
                return

            if value_attribute_name in TRIAL_ATTRS_EMPTY_LIST_MEANS_UNCONSTRAINED:
                if getattr(trial_obj, value_attribute_name) == []:
                    return

            if user_attribute_name == 'languages_skills' and not _languages_open(trial_obj, patient_info):
                return

            # A stage row is a fill-in only when THIS column's criterion is
            # undecided for the record: a satisfied requirement is not a prompt
            # just because the trial's exclusion is open (cb#6026).
            if service is not None and user_attribute_name in stage_hierarchy.STAGE_FIELDS:
                patient_codes = stage_hierarchy.codes(service.get_value(user_attribute_name))
                is_exclude = '_excluded' in trial_attribute_name
                verdict = stage_hierarchy.verdict(
                    patient_codes, getattr(trial_obj, trial_attribute_name) or [],
                    is_exclude=is_exclude)
                if verdict != 'unknown':
                    return

            return {
                'trialAttributeName': AttributeNames.get_by_snake_case(trial_attribute_name),
                'userAttributeName': AttributeNames.get_by_snake_case(user_attribute_name),
                'userAttributeTitle': inflection.humanize(user_attribute_name).title(),
                'count': cnt
            }

        def items(trial_attribute_name, user_attribute_name, trial_obj, cnt, trial_attr_meta):
            # A qualitative-only renal requirement cannot be resolved by any lab,
            # so do not advertise the editable labs as a way to change it.
            if trial_attribute_name == 'renal_adequacy_criteria_required':
                required = getattr(trial_obj, trial_attribute_name) or []
                if required and all(code == 'yes' for code in required):
                    return []
            out = []
            if "attrs_to_compute" in trial_attr_meta:
                sources = trial_attr_meta["attrs_to_compute"]
                if callable(sources):
                    # What this trial still needs from this patient (cb#5684).
                    sources = sources(patient_info, trial_obj) if patient_info is not None else ()
                for val in sources:
                    out.append(item(trial_attribute_name, val, trial_obj, cnt))
            else:
                out.append(item(trial_attribute_name, user_attribute_name, trial_obj, cnt))

            return out

        out = []

        mapping = USER_TO_TRIAL_ATTRS_MAPPING
        for user_attr in counts.keys():

            count = counts[user_attr]
            trial_attr_meta = mapping[user_attr]

            # compare with Trial
            trial_attr_name = trial_attr_meta["attr"]

            def all_is_not_true(trial, attrs):
                for trial_name_custom_search_attr in attrs:
                    if getattr(trial, trial_name_custom_search_attr) is True:
                        return False
                return True

            is_under_user_control = 'under_user_control' in trial_attr_meta and trial_attr_meta['under_user_control'] is True
            if (trial_attr_meta["type"] == "bool_restriction" and is_under_user_control) or user_attr in ["plasma_cell_leukemia", "progression", "treatment_refractory_status", "stem_cell_transplant_history", "abnormal_kappa_lambda_ratio", "meets_slim", "meets_crab", "bone_only_metastasis_status", "measurable_disease_by_recist_status", "measurable_disease_imwg", "tnbc_status", "hepatic_adequacy_status", "haematological_adequacy_status"]:
                if isinstance(trial_attr_name, list):
                    if all_is_not_true(trial=trial, attrs=trial_attr_name):
                        continue  # skip
                elif getattr(trial, trial_attr_name) is not True:
                    continue  # skip
            elif trial_attr_meta["type"] == "str_value":
                val = getattr(trial, trial_attr_name)
                if val is None or str(val) == '':
                    continue  # skip
            elif trial_attr_meta["attr"] == "stages":
                trial_attr_name = "has_stages"
                if getattr(trial, trial_attr_name) is not True:
                    continue  # skip

            if trial_attr_meta["type"] == "min_value":
                if "attr_min" in trial_attr_meta:
                    attr_min_name = trial_attr_meta["attr_min"]
                else:
                    attr_min_name = f'{trial_attr_meta["attr"]}_min'
                out = out + items(attr_min_name, user_attr, trial, count, trial_attr_meta)

            elif trial_attr_meta["type"] == "max_value":
                if "attr_max" in trial_attr_meta:
                    attr_max_name = trial_attr_meta["attr_max"]
                else:
                    attr_max_name = f'{trial_attr_meta["attr"]}_max'
                out = out + items(attr_max_name, user_attr, trial, count, trial_attr_meta)

            elif trial_attr_meta["type"] == "min_max_value":
                if "attr_min" in trial_attr_meta:
                    attr_min_name = trial_attr_meta["attr_min"]
                else:
                    attr_min_name = f'{trial_attr_meta["attr"]}_min'
                out = out + items(attr_min_name, user_attr, trial, count, trial_attr_meta)

                if "attr_max" in trial_attr_meta:
                    attr_max_name = trial_attr_meta["attr_max"]
                else:
                    attr_max_name = f'{trial_attr_meta["attr"]}_max'
                out = out + items(attr_max_name, user_attr, trial, count, trial_attr_meta)

            elif trial_attr_meta["type"] == "or_min_max_value":
                from exact_matching.patient_info.calcium import (
                    COMBINED_BOUND_KEYS, SANE_RANGE_BY_TYPE,
                    _bound as calcium_bound, _bound_for as calcium_bound_for,
                    _decimal as calcium_decimal, _malformed_bound,
                    combined_or_status,
                )
                ranges = trial_attr_meta.get('sane_range_by_type') or SANE_RANGE_BY_TYPE
                patient_values = (
                    service.get_value(user_attr) if service is not None else None
                )
                patient_values = (
                    patient_values if isinstance(patient_values, dict) else {}
                )
                if service is not None:
                    verdict = combined_or_status(
                        patient_values.get('corrected'),
                        patient_values.get('ionized'),
                        getattr(trial, trial_attr_meta['attr_min']),
                        getattr(trial, trial_attr_meta['attr_max']),
                        sane_ranges=ranges,
                    )
                    if verdict != 'unknown':
                        continue
                bound_attrs = (
                    trial_attr_meta["attr_min"],
                    trial_attr_meta["attr_max"],
                )
                bounds = {
                    name: getattr(trial, name, None) for name in bound_attrs
                }
                for key, source_attr, _label in COMBINED_BOUND_KEYS:
                    sane_range = ranges.get(key)
                    if any(
                        isinstance(bound, dict)
                        and _malformed_bound(bound, key, sane_range)
                        for bound in bounds.values()
                    ):
                        continue
                    if (service is not None
                            and calcium_decimal(patient_values.get(key)) is not None):
                        # That alternative is already known; do not re-ask it.
                        continue
                    for bound_attr in bound_attrs:
                        bound = bounds[bound_attr]
                        if not isinstance(bound, dict):
                            continue
                        if calcium_bound(
                                calcium_bound_for(bound, key, sane_range),
                                sane_range) is None:
                            continue
                        row = item(bound_attr, source_attr, trial, count)
                        if row is not None:
                            out.append(row)

            else:
                if isinstance(trial_attr_name, list):
                    for trial_name_custom_search_attr in trial_attr_name:
                        out = out + items(trial_name_custom_search_attr, user_attr, trial, count, trial_attr_meta)
                else:
                    out = out + items(trial_attr_name, user_attr, trial, count, trial_attr_meta)

        out = [x for x in out if x is not None]
        out = sorted(out, key=lambda d: -d['count'])
        return out

    @staticmethod
    def _jsonb_length(column):
        """SQL: the number of elements in a jsonb list column, 0 for anything else.

        JSON `null`, an object and a scalar are all unequal to `[]`, and
        `jsonb_array_length` raises on them (the same guard the genomic-need
        filter uses), so the type is checked before the length.
        """
        return (
            f"(CASE WHEN jsonb_typeof({column}) = 'array' "
            f"THEN jsonb_array_length({column}) ELSE 0 END)"
        )

    @staticmethod
    def _jsonb_any_codes(expression, codes):
        """SQL for "this jsonb expression contains any of `codes`" (`?|`)."""
        safe = [c for c in codes if re.fullmatch(r'[a-zA-Z0-9_]+', c or '')]
        if not safe:
            return 'FALSE'
        values = ', '.join(f"'{c}'" for c in sorted(set(safe)))
        return f"({expression} ?| ARRAY[{values}])"

    @staticmethod
    def _jsonb_intersect_count(column, codes):
        """SQL counting how many elements of a jsonb-array column are in `codes`.

        `codes` is a fixed (patient-derived) set of controlled-vocabulary codes,
        so it is inlined safely after stripping anything outside the loader's
        code alphabet (`m0(i_plus)` is a real code, hence the parentheses).
        """
        safe = [c for c in codes if re.fullmatch(r'[a-zA-Z0-9_()+]+', c or '')]
        if not safe:
            return '0'
        in_list = ', '.join(f"'{c}'" for c in sorted(set(safe)))
        return (
            f"(SELECT COUNT(*) FROM jsonb_array_elements_text("
            f"CASE WHEN jsonb_typeof({column}) = 'array' THEN {column} ELSE '[]'::jsonb END) "
            f"AS _e(code) WHERE _e.code IN ({in_list}))"
        )

    @staticmethod
    def _jsonb_common_codes_sql(required_column, excluded_column, codes):
        """SQL: does the patient have a code present in BOTH trial lists?

        Intersecting each list with the patient separately is not enough: a
        patient with a required-only code and a different excluded-only code
        would look contradictory. This joins the two lists so only a shared
        code counts.
        """
        safe = [c for c in codes if re.fullmatch(r'[a-zA-Z0-9_]+', c or '')]
        if not safe:
            return 'FALSE'
        in_list = ', '.join(f"'{c}'" for c in sorted(set(safe)))
        return (
            f"(EXISTS (SELECT 1 FROM "
            f"jsonb_array_elements_text(COALESCE({required_column}, '[]'::jsonb)) AS _r(code) "
            f"JOIN jsonb_array_elements_text(COALESCE({excluded_column}, '[]'::jsonb)) AS _e(code) "
            f"ON _r.code = _e.code WHERE _r.code IN ({in_list})))"
        )

    def _criteria_count_match_expressions(self, trial_attr_meta, service):
        """SQL booleans ``(gating, matched)`` for a per-criterion attribute.

        ``gating`` is true when the trial actually constrains this attribute
        (any of required / sufficient_any / excluded is non-empty); ``matched``
        is true when the per-criterion matcher verdict equals `matched`.

        Replicates `UserToTrialAttrMatcher._match_criteria_count` (#4399/#4401) at
        the per-criterion granularity the aggregate `is_attr_blank` + `'[]'`
        checks lacked (#4416). The patient is fixed, so its derived (known) codes
        D and blank-source (undeterminable) codes U are constants; only the
        trial's required / excluded / sufficient_any / min_count vary per row.

        Verdict is `matched` (eligible) iff inclusion is satisfied AND no excluded
        criterion is present-or-undeterminable. Inclusion only needs the matched
        (D-intersection) counts; the unknown counts only distinguish unknown from
        not_matched, and not_matched trials are filtered out before counting.
        """
        derived_csv = trial_attr_meta['criteria_derived'](service.patient_info)
        derived = {c.strip() for c in (derived_csv or '').split(',') if c.strip()}
        unknown = set(trial_attr_meta['criteria_all_unknown_codes'](service))

        required_attr = trial_attr_meta.get('criteria_required_attr')
        sufficient_attr = trial_attr_meta.get('criteria_sufficient_any_attr')
        excluded_attr = trial_attr_meta.get('criteria_excluded_attr')
        min_count_attr = trial_attr_meta.get('criteria_min_count_attr')

        def length(attr):
            return f"jsonb_array_length(COALESCE({attr}, '[]'::jsonb))" if attr else '0'

        required_len = length(required_attr)
        sufficient_len = length(sufficient_attr)
        excluded_len = length(excluded_attr)
        required_matched = self._jsonb_intersect_count(required_attr, derived) if required_attr else '0'
        sufficient_matched = self._jsonb_intersect_count(sufficient_attr, derived) if sufficient_attr else '0'
        excluded_matched = self._jsonb_intersect_count(excluded_attr, derived) if excluded_attr else '0'
        excluded_unknown = self._jsonb_intersect_count(excluded_attr, unknown) if excluded_attr else '0'

        if trial_attr_meta.get('criteria_require_every'):
            min_count = required_len
        elif min_count_attr:
            min_count = f"(CASE WHEN {min_count_attr} IS NULL OR {min_count_attr} < 1 THEN 1 ELSE {min_count_attr} END)"
        else:
            min_count = '1'

        inclusion = (
            f"(({required_len} = 0 AND {sufficient_len} = 0)"
            f" OR ({required_len} > 0 AND {required_matched} >= {min_count})"
            f" OR ({sufficient_len} > 0 AND {sufficient_matched} >= 1))"
        )
        exclusion_clear = f"({excluded_len} = 0 OR ({excluded_matched} = 0 AND {excluded_unknown} = 0))"
        gating = f"({required_len} > 0 OR {sufficient_len} > 0 OR {excluded_len} > 0)"
        matched = f"({inclusion} AND {exclusion_clear})"
        return gating, matched

    @staticmethod
    def _all_lists_empty(columns):
        """SQL for "every one of these jsonb list columns is empty".

        NULL means "no list constraint", same as '[]' — see the #4832 note on the
        generic list branch below.
        """
        return ' AND '.join(
            f"({column} IS NULL OR {column} = '[]'::jsonb)" for column in columns
        )

    @staticmethod
    def _therapies_do_not_expand(service):
        """True when the patient's therapies yield neither components nor types.

        Mirrors the matcher's derivation (`_match_therapy_related_things`), so the
        count and the verdict agree on what an unexpandable therapy answer means.

        "Cannot expand" is narrower than it sounds: `derive_component_and_type_values`
        returns (None, None) only when NO regimen resolves. A regimen that exists but
        has no components resolves to ([], []), which the matcher then reads as a
        definite 'not_matched' while the SQL filter skips the component check —
        a separate divergence, tracked in #392.
        Both halves must be unknown: a patient whose components are unknown but
        whose types are known can still decide a type criterion, and that case is
        the OMOP-path question tracked in healthkey-ai/exact#390, not this one.
        Called at most once per `potential_attrs_to_check`, not per trial.
        """
        from exact_matching.therapy_match_profile import (
            omop_therapy_enabled, omop_therapy_types_enabled,
        )
        from trials.services.omop.therapy_graph import derive_component_and_type_values

        therapies = service.get_user_therapies()
        if not therapies:
            # No therapy values at all: `is_attr_blank` already answers this case.
            return False
        component_ids = service.get_user_therapy_component_ids() if omop_therapy_enabled() else None
        class_ids = service.get_user_therapy_type_ids() if omop_therapy_types_enabled() else None
        # Called the same way the search filter calls it (querysets/trial.py), not
        # through the matcher's injectable data port: a host that injects its own
        # port would answer the VERDICT from its derivation and this COUNT from
        # EXACT's, which is the divergence this change exists to close. Plumbing a
        # port in here is worth doing when a host actually injects one.
        component_values, type_values = derive_component_and_type_values(
            therapies, component_ids, patient_class_ids=class_ids)
        return component_values is None and type_values is None

    def potential_attrs_to_check(self, patient_info, counts=None, with_eligible=False):
        attrs2check = {}
        eligible_attrs2check = {}
        if patient_info is None and counts is None:
            if with_eligible:
                return attrs2check, eligible_attrs2check
            return attrs2check

        service = None
        has_no_prior_therapy = False

        if patient_info:
            service = PatientInfoAttributes(patient_info)
            has_no_prior_therapy = patient_info.prior_therapy == 'None'

        # Derived at most once per call (None = not computed yet). Only
        # `first_line_therapy` reaches the check today — the other therapy-line
        # attrs are `skip_in_counts` — but the memo keeps that an optimisation
        # rather than a correctness assumption.
        therapies_do_not_expand = None

        mapping = USER_TO_TRIAL_ATTRS_MAPPING
        for user_attr in mapping.keys():
            is_filled_by_user = False

            trial_attr_meta = mapping[user_attr]

            if 'skip_in_counts' in trial_attr_meta and trial_attr_meta['skip_in_counts'] is True:
                continue

            if has_no_prior_therapy and user_attr == 'last_treatment':
                continue  # skip check for potential counts

            is_under_user_control = 'under_user_control' in trial_attr_meta and trial_attr_meta['under_user_control'] is True

            if patient_info:
                if "disease" in trial_attr_meta and (
                    service.disease_code is None
                    or not disease_attr_applies(trial_attr_meta["disease"], service.disease_code)
                ):
                    continue

                is_blank = service.is_attr_blank(user_attr)

                if not is_blank:
                    # cb#5652: a legacy fallback date from an earlier line is
                    # not a confirmed latest-line duration; treat it as
                    # unknown for counts/tabs just like a blank date.
                    is_filled_by_user = not (
                        user_attr == 'last_treatment'
                        and not service.last_treatment_is_known()
                    )

                if (user_attr == 'genetic_mutations' and not is_filled_by_user
                        and omop_genomics_enabled()):
                    # The finding-level engine also honours typed-only mutation
                    # columns. A blank payload is potential for any of the eight,
                    # not just the four legacy mirrors the generic SQL reads.
                    all_empty = ' AND '.join(
                        f"({column} IS NULL OR {column} = '[]'::jsonb)"
                        for column in MUTATION_COLUMNS
                    )
                    attrs2check[user_attr] = f'(CASE WHEN {all_empty} THEN NULL ELSE 1 END)'
                    continue

                # A therapy-line answer the therapy graph cannot expand is not an
                # answer the matcher can use (#5013). `_match_therapy_lines_attr`
                # runs the patient's therapies through
                # `derive_component_and_type_values`; when they resolve to no
                # regimen the component and type legs come back 'unknown', so a
                # trial carrying a component or type criterion is Potential to the
                # matcher — while this count, seeing a non-empty string, called the
                # attr answered and left the trial Eligible.
                #
                # Scope matters: the matcher decides the REGIMEN leg on the raw
                # values (`_match_therapy_things(values, therapies_required, ...)`
                # runs before any derivation), so it is definite about a trial that
                # gates only on regimens. Emitting the attr's whole six-column
                # fragment as potential would demote those trials — 452 of them in
                # a CB catalog, mostly exclusion-only — and simply move the
                # divergence to the other direction. So: potential when the trial
                # gates on a component/type column, answered when it gates only on
                # a regimen column.
                #
                # The hard filter is untouched either way: the regimen overlap in
                # `eligible_for_therapy_related_things_from_lines` still runs on the
                # raw values, so a value that contradicts a required regimen keeps
                # excluding the trial.
                # The matcher answers `first_line_therapy` from
                # `get_user_therapies()` — the bag that folds in the other therapy
                # lines and the supportive rows — while `is_attr_blank` looks only
                # at the field. So the count has to ask the bag, not the field:
                # a value in `second_line_therapy` drives the verdict either way,
                # and reading `first_line_therapy` as unanswered because that one
                # column is empty demoted trials the matcher had already decided.
                #
                # An empty bag is left alone: that is the state `is_attr_blank`
                # owns, and both paths agree on it.
                if user_attr in THERAPY_LINES_ATTRS_UNDERSCORED \
                        and not has_no_prior_therapy and service.get_user_therapies():
                    if therapies_do_not_expand is None:
                        therapies_do_not_expand = self._therapies_do_not_expand(service)
                    # The bag expands: the matcher decides every leg from it, so
                    # the attr is answered however empty the field itself is.
                    is_filled_by_user = not therapies_do_not_expand
                    if therapies_do_not_expand:
                        unknown_legs_empty = self._all_lists_empty(_COMPONENT_AND_TYPE_ATTRS)
                        regimen_legs_empty = self._all_lists_empty(_REGIMEN_ATTRS)
                        attrs2check[user_attr] = (
                            f'(CASE WHEN {unknown_legs_empty} THEN NULL ELSE 1 END)')
                        eligible_attrs2check[user_attr] = (
                            f'(CASE WHEN ({unknown_legs_empty}) AND NOT ({regimen_legs_empty}) '
                            f'THEN 1 ELSE NULL END)')
                        continue

                # Per-criterion "named OR" attrs (high-risk MCL): replicate the
                # three-valued matcher per trial instead of the aggregate
                # is_attr_blank + '[]' checks (#4416). Patient-side only; the
                # counts-only profit path (patient_info=None) keeps the aggregate
                # SQL below.
                if trial_attr_meta.get("criteria_count_match"):
                    gating, matched_cond = self._criteria_count_match_expressions(trial_attr_meta, service)
                    # matched (incl. a non-gating trial) -> NULL (eligible / not
                    # potential); a gating trial that isn't matched -> 1 (potential).
                    # This collapses matcher `unknown` and `not_matched` to potential.
                    # Excluding `not_matched` rows from the list entirely is the job
                    # of the coarse eligible_for_high_risk_mcl_criteria filter
                    # (has_any_keys), which today keeps a min_count>=2 trial a patient
                    # overlaps but can't satisfy, and can drop unknown-only-required
                    # trials; making that filter per-criterion is follow-up work
                    # (issue #186; CB #4419). Net vs the old aggregate path: these
                    # now read potential instead of eligible.
                    attrs2check[user_attr] = f'(CASE WHEN {matched_cond} THEN NULL ELSE 1 END)'
                    # Match-score numerator: count only a gate the trial actually has
                    # and the patient definitively satisfies. A non-gating trial is
                    # neutral (NULL), matching the old aggregate SQL.
                    eligible_attrs2check[user_attr] = f'(CASE WHEN {gating} AND {matched_cond} THEN 1 ELSE NULL END)'
                    continue

                # #6026: staging criteria have a parent/child structure, so a
                # trial authored on a subcategory (`T4a`) is not a definite miss
                # for a record that only establishes the parent (`T4`). The hard
                # filter keeps it; this count puts it back in the potential
                # bucket, and the numerator only credits a criterion the record
                # definitely satisfies. TX/NX answer no ordinary criterion.
                if user_attr in stage_hierarchy.STAGE_FIELDS:
                    patient_codes = stage_hierarchy.codes(service.get_value(user_attr))
                    if not patient_codes:
                        # A stage value that parses to no code (whitespace, a
                        # malformed scalar) is unanswered, not answered: the
                        # generic branch below then counts it potential.
                        is_filled_by_user = False
                    if patient_codes:
                        required_attr, excluded_attr = stage_hierarchy.STAGE_FIELDS[user_attr]
                        required_len = self._jsonb_length(required_attr)
                        excluded_len = self._jsonb_length(excluded_attr)
                        if stage_hierarchy.not_assessed(patient_codes):
                            # The record answers only a criterion that names the
                            # code; every ordinary requirement AND exclusion is
                            # potential, so each clause asks its own column.
                            required_own = self._jsonb_intersect_count(
                                required_attr, patient_codes)
                            excluded_own = self._jsonb_intersect_count(
                                excluded_attr, patient_codes)
                            undecided = (
                                f"({required_len} > 0 AND {required_own} = 0) "
                                f"OR ({excluded_len} > 0 AND {excluded_own} = 0)"
                            )
                            attrs2check[user_attr] = f"(CASE WHEN {undecided} THEN 1 END)"
                            eligible_attrs2check[user_attr] = (
                                f"(CASE WHEN ({required_len} > 0 OR {excluded_len} > 0) "
                                f"AND NOT ({undecided}) THEN 1 END)")
                            continue
                        definite = stage_hierarchy.ancestors(patient_codes)
                        possible_children = [
                            code for code in stage_hierarchy.descendants(patient_codes)
                            if code not in definite
                        ]
                        required_definite = self._jsonb_intersect_count(
                            required_attr, definite)
                        required_possible = self._jsonb_intersect_count(
                            required_attr, possible_children)
                        excluded_definite = self._jsonb_intersect_count(
                            excluded_attr, definite)
                        excluded_possible = self._jsonb_intersect_count(
                            excluded_attr, possible_children)
                        # The two fragments must be mutually exclusive: the score
                        # denominator counts both lists, so an attribute in both
                        # would be counted twice (the sibling branches above keep
                        # them exclusive for the same reason).
                        undecided = (
                            f"({required_len} > 0 AND {required_definite} = 0 "
                            f"AND {required_possible} > 0) "
                            f"OR ({excluded_len} > 0 AND {excluded_definite} = 0 "
                            f"AND {excluded_possible} > 0)"
                        )
                        attrs2check[user_attr] = f"(CASE WHEN {undecided} THEN 1 END)"
                        eligible_attrs2check[user_attr] = (
                            f"(CASE WHEN ({required_len} > 0 OR {excluded_len} > 0) "
                            f"AND NOT ({undecided}) THEN 1 END)")
                        continue

                # OMOP language path, answered patient (some language asked): the
                # asked-state verdict per trial. Case 4 (a required language never
                # asked, no overlap) is potential and offers "languages" to fill in;
                # case 3 (overlap) counts toward the match score; case 5 is dropped
                # by the queryset. A blank patient (nothing asked) keeps the generic
                # SQL below, as before.
                if user_attr == 'languages_skills' and is_filled_by_user and omop_languages_enabled():
                    required, overlap, unasked = language_verdict_sql(
                        LANGUAGES_MATCH_PROFILE.languages_skills_required,
                        service.get_language_held_ids(), service.get_language_asked_ids())
                    attrs2check[user_attr] = (
                        f'(CASE WHEN {required} AND NOT {overlap} AND {unasked} THEN 1 ELSE NULL END)')
                    eligible_attrs2check[user_attr] = (
                        f'(CASE WHEN {required} AND {overlap} THEN 1 ELSE NULL END)')
                    continue

                # Legacy language path with PROMOP's asked set known (#605): the same
                # verdict over codes. Case 4 is potential, case 3 counts toward the
                # match score, case 5 is dropped by the queryset.
                if user_attr == 'languages_skills' and is_filled_by_user and not omop_languages_enabled() \
                        and legacy_asked_languages(patient_info):
                    column = LEGACY_LANGUAGES_MATCH_PROFILE.languages_skills_required   # unqualified
                    has_req = legacy_languages.sql_has_requirement(column)
                    holds = legacy_languages.sql_holds_any(column, legacy_held_codes(patient_info))
                    unasked = legacy_languages.sql_has_unasked_language(column, legacy_asked_languages(patient_info))
                    attrs2check[user_attr] = f'(CASE WHEN {has_req} AND NOT {holds} AND {unasked} THEN 1 ELSE NULL END)'
                    eligible_attrs2check[user_attr] = f'(CASE WHEN {has_req} AND {holds} THEN 1 ELSE NULL END)'
                    continue

            then_value = 'NULL ELSE 1'
            count_value = 0
            if counts is not None:
                count_value = counts.get(user_attr, 0)
                if count_value > 0:
                    then_value = f'0 ELSE {count_value}'
                else:
                    then_value = '0 ELSE 1'

            # Washout is a soft criterion (cb#5652): a known last_treatment
            # that does not yet clear a trial's washout threshold is Potential,
            # not a mismatch/exclusion; a satisfied one counts as filled.
            # Missing last_treatment falls through to the generic potential
            # SQL below so every trial with a washout constraint stays Potential.
            if patient_info and user_attr == 'last_treatment' and is_filled_by_user:
                last_treatment = parse_date(service.get_value('last_treatment'))
                if last_treatment is not None:
                    elapsed_days = int((dt.date.today() - last_treatment).days)
                    weight = count_value if count_value > 0 else 1
                    attrs2check[user_attr] = (
                        '(CASE WHEN washout_period_duration IS NOT NULL '
                        f'AND washout_period_duration >= {elapsed_days} THEN {weight} ELSE NULL END)'
                    )
                    eligible_attrs2check[user_attr] = (
                        '(CASE WHEN washout_period_duration IS NOT NULL '
                        f'AND washout_period_duration < {elapsed_days} THEN {weight} ELSE NULL END)'
                    )
                    continue

            # A contradictory marker code is potential, not answered: the
            # trial cannot decide whether it requires or excludes the marker
            # (cancerbot#5689). The verdict is `unknown`, so the trial belongs
            # in Potential and must not contribute to the match-score numerator.
            if (omop_genomics_enabled() and user_attr in ('molecular_markers', 'cytogenic_markers')
                    and is_filled_by_user):
                required_attr, excluded_attr = trial_attr_meta['attr']
                raw = next(iter(trial_attr_meta['uvalue_function'].values()))(patient_info)
                if isinstance(raw, (list, tuple, set, frozenset)):
                    codes = {str(code).strip() for code in raw if str(code).strip()}
                else:
                    codes = {
                        code.strip() for code in str(raw or '').split(',')
                        if code.strip()
                    }
                contradiction = self._jsonb_common_codes_sql(
                    required_attr, excluded_attr, codes)
                required_len = f"jsonb_array_length(COALESCE({required_attr}, '[]'::jsonb))"
                excluded_len = f"jsonb_array_length(COALESCE({excluded_attr}, '[]'::jsonb))"
                gating = f'({required_len} > 0 OR {excluded_len} > 0)'
                attrs2check[user_attr] = (
                    f'(CASE WHEN {contradiction} THEN 1 ELSE NULL END)')
                eligible_attrs2check[user_attr] = (
                    f'(CASE WHEN {gating} AND NOT {contradiction} THEN 1 ELSE NULL END)')
                continue

            # compare with Trial
            trial_attr_name = _trial_column(user_attr, trial_attr_meta["attr"])
            # compare with Trial
            trial_attr_name = _trial_column(user_attr, trial_attr_meta["attr"])

            if trial_attr_meta["type"] == "min_value":
                if 'attr_min' in trial_attr_meta:
                    attr_min_name = trial_attr_meta["attr_min"]
                else:
                    attr_min_name = f'{trial_attr_meta["attr"]}_min'

                sql_query = f'(CASE WHEN {attr_min_name} IS NULL THEN {then_value} END)'

            elif trial_attr_meta["type"] == "max_value":
                if 'attr_max' in trial_attr_meta:
                    attr_max_name = trial_attr_meta["attr_max"]
                else:
                    attr_max_name = f'{trial_attr_meta["attr"]}_max'

                sql_query = f'(CASE WHEN {attr_max_name} IS NULL THEN {then_value} END)'

            elif trial_attr_meta["type"] == "min_max_value":
                if 'attr_min' in trial_attr_meta:
                    attr_min_name = trial_attr_meta["attr_min"]
                else:
                    attr_min_name = f'{trial_attr_meta["attr"]}_min'
                if 'attr_max' in trial_attr_meta:
                    attr_max_name = trial_attr_meta["attr_max"]
                else:
                    attr_max_name = f'{trial_attr_meta["attr"]}_max'

                cases = f"{attr_min_name} IS NULL AND {attr_max_name} IS NULL"
                if "uln_attr_min" in trial_attr_meta and "uln_attr_max" in trial_attr_meta:
                    cases = f'{cases} AND {trial_attr_meta["uln_attr_min"]} IS NULL AND {trial_attr_meta["uln_attr_max"]} IS NULL'

                sql_query = f'(CASE WHEN {cases} THEN {then_value} END)'

            elif trial_attr_meta["type"] == "or_min_max_value":
                from exact_matching.patient_info.calcium import (
                    combined_bounds_absent_sql,
                )
                if patient_info is not None:
                    from exact_matching.patient_info.calcium import (
                        combined_count_fragments,
                    )
                    patient_values = service.get_value(user_attr)
                    potential_sql, eligible_sql = combined_count_fragments(
                        patient_values,
                        trial_attr_meta["attr_min"],
                        trial_attr_meta["attr_max"],
                        sane_ranges=trial_attr_meta.get("sane_range_by_type"),
                    )
                    attrs2check[user_attr] = potential_sql
                    if patient_values is not None:
                        eligible_attrs2check[user_attr] = eligible_sql
                    continue
                cases = combined_bounds_absent_sql(
                    trial_attr_meta["attr_min"],
                    trial_attr_meta["attr_max"],
                    sane_ranges=trial_attr_meta.get("sane_range_by_type"),
                )
                sql_query = f'(CASE WHEN {cases} THEN {then_value} END)'

            else:
                if (trial_attr_meta["type"] == "bool_restriction" and is_under_user_control) or user_attr in ["plasma_cell_leukemia", "progression", "treatment_refractory_status", "stem_cell_transplant_history", "abnormal_kappa_lambda_ratio", "meets_slim", "meets_crab", "bone_only_metastasis_status", "measurable_disease_by_recist_status", "measurable_disease_imwg", "tnbc_status", "tp53_disruption", "btk_inhibitor_refractory", "bcl2_inhibitor_refractory", "measurable_disease_iwcll", "hepatomegaly", "autoimmune_cytopenias_refractory_to_steroids", "lymphadenopathy", "splenomegaly", "bone_marrow_involvement", "hepatic_adequacy_status", "haematological_adequacy_status", "relapsed_or_refractory"]:
                    sql_check = "IS NOT TRUE"
                elif trial_attr_meta.get("false_is_not_a_restriction"):
                    sql_check = "IS NOT TRUE"
                elif trial_attr_meta["type"] == "str_value":
                    sql_check = {'cond': ['IS NULL', "= ''"], 'type': 'OR'}
                # elif trial_attr_meta["attr"] == "stages":
                #     trial_attr_name = "has_stages"
                #     sql_check = "IS FALSE"
                elif trial_attr_name in TRIAL_ATTRS_EMPTY_LIST_MEANS_UNCONSTRAINED:
                    # A NULL jsonb column means "no list constraint", same as '[]'.
                    # `NULL = '[]'::jsonb` is NULL (not TRUE), which would wrongly
                    # fire the ELSE (potential) branch, so treat NULL as empty —
                    # matching potential_attrs_for_trial (skips NULL) and the
                    # matcher (empty list = matched). (#4832 count/attribution reconcile.)
                    sql_check = {'cond': ['IS NULL', "= '[]'::jsonb"], 'type': 'OR'}
                else:
                    sql_check = "IS NULL"

                if isinstance(trial_attr_name, list):
                    columns = []
                    orig_sql_check = sql_check
                    for trial_name_custom_search_attr in trial_attr_name:
                        if trial_name_custom_search_attr in TRIAL_ATTRS_EMPTY_LIST_MEANS_UNCONSTRAINED:
                            # NULL jsonb == empty list (see the scalar branch above).
                            sql_check = {'cond': ['IS NULL', "= '[]'::jsonb"], 'type': 'OR'}
                        else:
                            sql_check = orig_sql_check
                        if isinstance(sql_check, dict):
                            column_conds = [f'{trial_name_custom_search_attr} {x}' for x in sql_check['cond']]
                            # Parenthesize: these OR conds are AND-joined with the
                            # other columns below, so without parens SQL precedence
                            # ('a OR b AND c') would regroup them wrongly.
                            columns.append('(' + ' OR '.join(column_conds) + ')')
                        else:
                            columns.append(f'{trial_name_custom_search_attr} {sql_check}')
                    sql_query = f'(CASE WHEN {" AND ".join(columns)} THEN {then_value} END)'
                    # print(">>>>>sql_query:", sql_query)
                else:
                    if isinstance(sql_check, dict):
                        column_conds = [f'{trial_attr_name} {x}' for x in sql_check['cond']]
                        sql_query = f'(CASE WHEN ({" OR ".join(column_conds)}) THEN {then_value} END)'
                    else:
                        sql_query = f'(CASE WHEN {trial_attr_name} {sql_check} THEN {then_value} END)'

            if sql_query and (patient_info or count_value > 0):
                if (patient_info is not None
                        and user_attr == 'pre_existing_condition_categories'
                        and hasattr(patient_info, 'pregnancy_answer')):
                    # promop#3055: the record no longer carries pregnancy or
                    # Performance Status. Read the trial's list minus a cleared
                    # pregnancy (the patient answered that question directly)
                    # and keep the remaining unanswerable codes POTENTIAL, never
                    # eligible — the same verdict the matcher returns. A legacy
                    # PatientInfo has no `pregnancy_answer` and keeps the
                    # existing fragment below.
                    from exact_matching.conditions import (
                        PERFORMANCE_STATUS_CONDITION, PREGNANCY_CONDITION)
                    answer = patient_info.pregnancy_answer
                    value = service.get_value(user_attr)
                    if isinstance(value, (list, tuple)):
                        patient_codes = [str(code).strip() for code in value
                                         if str(code).strip()]
                    else:
                        patient_codes = []
                    has_pregnancy_code = PREGNANCY_CONDITION in patient_codes
                    # A malformed scalar is unevaluated, not a criterion: the
                    # matcher reads it the same way.
                    original = (
                        "(CASE WHEN jsonb_typeof(pre_existing_conditions_excluded) = 'array' "
                        "THEN pre_existing_conditions_excluded ELSE '[]'::jsonb END)"
                    )
                    effective = original
                    if answer is True and not has_pregnancy_code:
                        # A scalar JSONB value is malformed but can reach the
                        # column; only an array can be subtracted from.
                        effective = (
                            f"(CASE WHEN jsonb_typeof({original}) = 'array' "
                            f"THEN {original} - ARRAY['{PREGNANCY_CONDITION}'] "
                            f"ELSE {original} END)"
                        )
                    has_original = f"({original} <> '[]'::jsonb)"
                    has_effective = f"({effective} <> '[]'::jsonb)"
                    unresolved = {PERFORMANCE_STATUS_CONDITION}
                    if answer is None:
                        unresolved.add(PREGNANCY_CONDITION)
                    unresolved -= set(patient_codes)
                    gate = self._jsonb_any_codes(effective, unresolved)
                    if is_filled_by_user:
                        if answer is False:
                            patient_codes.append(PREGNANCY_CONDITION)
                        # A confirmed condition beats an unresolved sibling, the
                        # same precedence the matcher applies: a mixed trial is a
                        # definite miss, not Potential.
                        confirmed = self._jsonb_any_codes(effective, patient_codes)
                        if unresolved:
                            attrs2check[user_attr] = (
                                f'(CASE WHEN {confirmed} THEN NULL '
                                f'WHEN {gate} THEN 1 END)'
                            )
                        # One bucket per criterion: a gated trial is potential
                        # only; a satisfied one is filled only; a trial with no
                        # condition criterion is neutral. A cleared pregnancy
                        # still counts as a satisfied criterion because the
                        # trial did author one.
                        eligible_attrs2check[user_attr] = (
                            f'(CASE WHEN {confirmed} THEN NULL '
                            f'WHEN {gate} THEN NULL '
                            f'WHEN {has_original} THEN 1 END)'
                        )
                    else:
                        if answer is False:
                            # The checklist is blank, but the patient reported
                            # pregnancy: the pregnancy exclusion is a definite
                            # mismatch, not a missing criterion, and the same
                            # precedence over an unresolved sibling applies.
                            confirmed = self._jsonb_any_codes(
                                effective, [*patient_codes, PREGNANCY_CONDITION])
                            attrs2check[user_attr] = (
                                f'(CASE WHEN {confirmed} THEN NULL '
                                f'WHEN {has_effective} THEN 1 END)'
                            )
                            eligible_attrs2check[user_attr] = (
                                f'(CASE WHEN {confirmed} THEN NULL END)'
                            )
                        else:
                            attrs2check[user_attr] = (
                                f'(CASE WHEN {has_effective} THEN 1 END)'
                            )
                        if answer is True and not has_pregnancy_code:
                            # The checklist is blank, but the patient answered
                            # the pregnancy question in the trial's favour: the
                            # authored criterion is satisfied, not absent.
                            eligible_attrs2check[user_attr] = (
                                f'(CASE WHEN {has_original} AND NOT ({has_effective}) '
                                f'THEN 1 END)'
                            )
                    continue
                if is_filled_by_user:
                    eligible_attrs2check[user_attr] = sql_query
                else:
                    attrs2check[user_attr] = sql_query

        if with_eligible:
            return attrs2check, eligible_attrs2check
        return attrs2check
