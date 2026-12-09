"""Pre-existing condition codes a surface hands over are not discarded (#5497).

CB's PROMOP surface has no `PatientInfo` row, so it seeds the matcher's
`_pre_existing_condition_codes_cache` from `PatientRecord.preexisting_conditions`.
The reader used to consult that memo only inside the related-manager branch, so a
surface that provided codes was answered `[]`: a populated exclusion read as
`unknown` and the trial was never excluded.
"""
import types

import pytest

pytestmark = pytest.mark.django_db

from trials.models import Trial
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.patient_info.patient_info_attributes import PatientInfoAttributes
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
from tests.factories import TrialFactory


def _surface(**fields):
    """A PROMOP-shaped patient: CB's schema, values handed over, no related managers."""
    base = {
        '_meta': PatientInfo._meta,
        'disease': 'multiple myeloma',
        'prior_therapy': None,
        'no_pre_existing_conditions': None,
        '_pre_existing_condition_codes_cache': [],
    }
    base.update(fields)
    return types.SimpleNamespace(**base)


def test_codes_seeded_by_a_surface_are_read_back():
    attrs = PatientInfoAttributes(_surface(_pre_existing_condition_codes_cache=['infections']))

    assert attrs.get_value('pre_existing_condition_categories') == ['infections']


def test_an_empty_seed_stays_blank():
    attrs = PatientInfoAttributes(_surface())

    assert attrs.get_value('pre_existing_condition_categories') == []
    assert attrs.is_attr_blank('pre_existing_condition_categories') is True


def test_an_explicit_negative_answer_wins_over_the_seed():
    attrs = PatientInfoAttributes(_surface(no_pre_existing_conditions=True))

    assert attrs.get_value('pre_existing_condition_categories') == ['none']


def test_cb_native_patient_still_reads_its_related_manager():
    patient = PatientInfo(disease='multiple myeloma')
    attrs = PatientInfoAttributes(patient)

    assert attrs.get_value('pre_existing_condition_categories') == []


def test_a_populated_exclusion_is_enforced_not_unknown():
    trial = TrialFactory(disease='multiple myeloma',
                         pre_existing_conditions_excluded=['infections'])

    populated = UserToTrialAttrMatcher(
        trial, _surface(_pre_existing_condition_codes_cache=['infections']))
    empty = UserToTrialAttrMatcher(trial, _surface())

    assert populated.attr_match_status('pre_existing_condition_categories') == 'not_matched'
    assert empty.attr_match_status('pre_existing_condition_categories') == 'unknown'


def test_an_explicit_negative_answer_clears_the_exclusion():
    trial = TrialFactory(disease='multiple myeloma',
                         pre_existing_conditions_excluded=['infections'])
    matcher = UserToTrialAttrMatcher(trial, _surface(no_pre_existing_conditions=True))

    assert matcher.attr_match_status('pre_existing_condition_categories') == 'matched'


def _record_surface(**fields):
    """A record-backed surface with the package's condition/pregnancy semantics."""
    from types import SimpleNamespace

    from exact_matching.patient_record import PatientRecordSurface

    class _Surface(PatientRecordSurface):
        _meta = PatientInfo._meta
        DERIVED_FIELDS_IN_SAVE = ()

        def __getattr__(self, name):
            # A stub record only carries the fields a case names; the matcher
            # and the pool builder read the rest of the schema as absent.
            try:
                return super().__getattr__(name)
            except AttributeError:
                return None

    record = SimpleNamespace(
        disease='multiple myeloma',
        prior_therapy=None,
        no_pre_existing_conditions=None,
        no_pregnancy_or_lactation_status=None,
        gender=None,
        preexisting_conditions=[],
    )
    for name, value in fields.items():
        setattr(record, name, value)
    return _Surface(record)


@pytest.mark.parametrize('value, expected', [
    ([' infections ', 'diabetes'], ['infections', 'diabetes']),
    ('infections', []),
    ({'infections': True}, []),
    (5, []),
    (True, []),
])
def test_a_non_list_condition_column_seeds_no_codes(value, expected):
    """JSONB can hold a scalar/object; the seed must not iterate it."""
    surface = _record_surface(preexisting_conditions=value)

    assert PatientInfoAttributes(surface).get_value(
        'pre_existing_condition_categories') == expected


@pytest.mark.parametrize('record_fields, trial_codes, expected', [
    # promop#3055: the codes left the conditions list but the trial vocabulary
    # still names them. A definite pregnancy answer decides the exclusion.
    ({'no_pregnancy_or_lactation_status': False}, ['pregnancyOrBreastfeeding'],
     'not_matched'),
    ({'no_pregnancy_or_lactation_status': True}, ['pregnancyOrBreastfeeding'],
     'matched'),
    ({}, ['pregnancyOrBreastfeeding'], 'unknown'),
    ({'gender': 'M'}, ['pregnancyOrBreastfeeding'], 'matched'),
    ({}, ['performanceStatus'], 'unknown'),
    ({'no_pre_existing_conditions': True}, ['performanceStatus'], 'unknown'),
    # A confirmed condition still wins over an unresolved sibling.
    ({'preexisting_conditions': ['infections']},
     ['infections', 'performanceStatus'], 'not_matched'),
    ({'preexisting_conditions': ['infections']}, ['infections'],
     'not_matched'),
    ({}, ['infections'], 'unknown'),
    ({'preexisting_conditions': ['diabetes']}, ['infections'], 'matched'),
    ({'no_pregnancy_or_lactation_status': False},
     ['pregnancyOrBreastfeeding', 'infections'], 'not_matched'),
])
def test_the_retired_category_rule_matches_cb(record_fields, trial_codes, expected):
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=trial_codes,
    )
    matcher = UserToTrialAttrMatcher(
        trial, _record_surface(**record_fields))

    assert matcher.attr_match_status('pre_existing_condition_categories') == expected


def test_a_legacy_patient_keeps_the_generic_overlap():
    """A CB PatientInfo has no `pregnancy_answer`; the retired-category rule
    must not change its list-driven answer."""
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['infections'],
    )
    matcher = UserToTrialAttrMatcher(
        trial, _surface(_pre_existing_condition_codes_cache=['infections']))

    assert matcher.attr_match_status('pre_existing_condition_categories') == 'not_matched'


def _pool(surface, trial_ids):
    rows, _ = Trial.objects.filter(id__in=trial_ids).filtered_trials(
        search_options={}, study_info=None, patient_info=surface)
    return set(rows.values_list('id', flat=True))


def test_the_pregnancy_answer_excludes_in_search_like_the_matcher():
    """promop#3055: the conditions list no longer carries the code, so the SQL
    pool must apply the dedicated answer the matcher already applies."""
    flagged = TrialFactory(
        disease='multiple myeloma', no_pregnancy_or_lactation_required=True)
    coded = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['pregnancyOrBreastfeeding'])
    other = TrialFactory(disease='multiple myeloma')
    ids = [flagged.id, coded.id, other.id]

    pregnant = _record_surface(no_pregnancy_or_lactation_status=False)
    not_pregnant = _record_surface(no_pregnancy_or_lactation_status=True)

    assert _pool(pregnant, ids) == {other.id}
    assert _pool(not_pregnant, ids) == set(ids)


def test_a_stored_pregnancy_code_beats_a_not_pregnant_answer():
    """Pre-0388 evidence: a code the list still records is definite, even beside
    a 'not pregnant' answer."""
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['pregnancyOrBreastfeeding'])
    surface = _record_surface(
        preexisting_conditions=['pregnancyOrBreastfeeding'],
        no_pregnancy_or_lactation_status=True)

    assert UserToTrialAttrMatcher(
        trial, surface).attr_match_status('pre_existing_condition_categories') == 'not_matched'


@pytest.mark.parametrize('record_fields, trial_codes, expected', [
    ({'no_pregnancy_or_lactation_status': True},
     ['pregnancyOrBreastfeeding'], 'eligible'),
    ({'preexisting_conditions': ['infections']},
     ['performanceStatus'], 'potential'),
    ({'no_pre_existing_conditions': True},
     ['performanceStatus'], 'potential'),
    ({'preexisting_conditions': ['infections']},
     ['infections', 'performanceStatus'], 'not_eligible'),
])
def test_the_pool_count_and_matcher_agree_for_retired_codes(
        record_fields, trial_codes, expected):
    """The count SQL and the matcher must return the same status for every pair
    (`status_equivalence`'s contract)."""
    from trials.services.matching.status_equivalence import (
        matcher_status, sql_status_map)

    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=trial_codes,
    )
    surface = _record_surface(**record_fields)

    sql = sql_status_map(Trial.objects.filter(id=trial.id), surface)[trial.id]
    verdict, _, _ = matcher_status(trial, surface)

    assert sql == verdict == expected


def test_the_pregnancy_drop_is_traced():
    kept = TrialFactory(disease='multiple myeloma')
    dropped = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['pregnancyOrBreastfeeding'])
    surface = _record_surface(no_pregnancy_or_lactation_status=False)

    rows, traces = Trial.objects.filter(id__in=[kept.id, dropped.id]).filter_by_patient_info(
        surface, add_traces=True)

    assert set(rows.values_list('id', flat=True)) == {kept.id}
    assert traces[0]['attr'] == 'patient_info.no_pregnancy_or_lactation_status'
    assert traces[0]['dropped'] == 1


def test_the_pregnancy_narrowing_ignores_a_malformed_trial_column():
    """Non-regression shape guard, paired with the positive narrowing tests: an
    object column is not an array, so `@>` cannot match it (the old code also
    kept the row — this pins the shape, not before/after)."""
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded={'pregnancyOrBreastfeeding': True})
    surface = _record_surface(no_pregnancy_or_lactation_status=False)

    rows, _ = Trial.objects.filter(id=trial.id).filter_by_patient_info(surface)

    assert rows.count() == 1


def test_the_promop_row_lane_carries_the_pregnancy_answer():
    from trials.services.patient_info.promop_adapter import (
        build_patient_info_from_promop_row)

    patient = build_patient_info_from_promop_row({
        'disease': 'multiple myeloma',
        'gender': 'F',
        'no_pregnancy_or_lactation_status': False,
        'preexisting_conditions': [],
    })
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['pregnancyOrBreastfeeding'])

    assert patient.pregnancy_answer is False
    assert UserToTrialAttrMatcher(
        trial, patient).attr_match_status('pre_existing_condition_categories') == 'not_matched'


def test_the_pregnancy_trace_reports_its_own_drop():
    """The first row reports the count right after the pregnancy exclusion, not
    the final count of a later criterion's drop."""
    kept = TrialFactory(disease='multiple myeloma')
    pregnancy = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['pregnancyOrBreastfeeding'])
    later = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['infections'])
    surface = _record_surface(
        preexisting_conditions=['infections'],
        no_pregnancy_or_lactation_status=False)

    rows, traces = Trial.objects.filter(
        id__in=[kept.id, pregnancy.id, later.id]).filter_by_patient_info(
            surface, add_traces=True)

    assert set(rows.values_list('id', flat=True)) == {kept.id}
    assert traces[0]['records'] == 2
    assert traces[0]['dropped'] == 1
    assert sum(trace['dropped'] for trace in traces) == 2


def test_the_pregnancy_trace_counts_the_dedicated_flag_drop():
    """A `no_pregnancy_or_lactation_required=True` trial is dropped by the same
    pre-step; the trace must attribute it, or the chain is short by one."""
    kept = TrialFactory(disease='multiple myeloma')
    flagged = TrialFactory(
        disease='multiple myeloma', no_pregnancy_or_lactation_required=True)
    surface = _record_surface(no_pregnancy_or_lactation_status=False)

    rows, traces = Trial.objects.filter(
        id__in=[kept.id, flagged.id]).filter_by_patient_info(
            surface, add_traces=True)

    assert set(rows.values_list('id', flat=True)) == {kept.id}
    assert traces[0]['records'] == 1
    assert traces[0]['dropped'] == 1
    assert sum(trace['dropped'] for trace in traces) == 1


def test_the_inline_lane_carries_the_pregnancy_answer():
    from trials.services.patient_info.resolve import _build_in_memory

    patient = _build_in_memory({
        'disease': 'multiple myeloma',
        'gender': 'F',
        'preexisting_conditions': [],
        'no_pregnancy_or_lactation_status': False,
    })
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['pregnancyOrBreastfeeding'])

    assert patient.pregnancy_answer is False
    assert UserToTrialAttrMatcher(
        trial, patient).attr_match_status('pre_existing_condition_categories') == 'not_matched'


def test_the_inline_lane_answers_when_the_conditions_column_is_null():
    """PROMOP sends a null conditions column; the key still marks a record-shaped
    payload, and a pregnant patient must not fall back to the legacy overlap."""
    from trials.services.patient_info.resolve import _build_in_memory

    patient = _build_in_memory({
        'disease': 'multiple myeloma',
        'gender': 'F',
        'preexisting_conditions': None,
        'no_pre_existing_conditions': True,
        'no_pregnancy_or_lactation_status': False,
    })
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['pregnancyOrBreastfeeding'])

    assert patient.pregnancy_answer is False
    assert UserToTrialAttrMatcher(
        trial, patient).attr_match_status('pre_existing_condition_categories') == 'not_matched'


def test_a_pregnant_patient_does_not_match_an_ordinary_exclusion():
    surface = _record_surface(
        no_pregnancy_or_lactation_status=False,
        preexisting_conditions=['diabetes'])
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['infections'])

    assert UserToTrialAttrMatcher(
        trial, surface).attr_match_status('pre_existing_condition_categories') == 'matched'


def test_a_legacy_patient_with_a_filled_list_keeps_the_generic_overlap():
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded=['performanceStatus'])
    matcher = UserToTrialAttrMatcher(
        trial, _surface(_pre_existing_condition_codes_cache=['diabetes']))

    assert matcher.attr_match_status('pre_existing_condition_categories') == 'matched'


def test_a_non_array_trial_exclusion_is_not_a_criterion():
    """A malformed object must not become a Details mismatch search ignores."""
    trial = TrialFactory(
        disease='multiple myeloma',
        pre_existing_conditions_excluded={'infections': True})
    matcher = UserToTrialAttrMatcher(
        trial, _surface(_pre_existing_condition_codes_cache=['infections']))

    assert matcher.attr_match_status('pre_existing_condition_categories') == 'matched'
