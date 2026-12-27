"""Ionized / albumin-corrected / combined OR calcium matching (#6282).

Ported from CancerBot #6282.  Covers the per-trial verdict, the queryset
prefilter, potential/eligible counts and fill-in lists, plus both EXACT patient
input paths: the PROMOP row adapter/normalizer and the PatientRecordSurface
wrapper.
"""
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest
from django.db.models.expressions import RawSQL
from rest_framework.renderers import JSONRenderer

from exact_matching.matcher import UserToTrialAttrMatcher
from exact_matching.patient_info.calcium import (
    combined_or_status,
    corrected_calcium_mg_dl,
    format_combined_calcium_bounds,
    format_combined_calcium_values,
    normalize_combined_bounds,
)
from exact_matching.patient_info.patient_info_attributes import PatientInfoAttributes
from exact_matching.patient_record import PatientRecordSurface
from exact_matching.user_to_trial_attrs_mapper import UserToTrialAttrsMapper
from trials.models import Trial
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.patient_info.promop_adapter import (
    build_patient_info_from_promop_row,
    normalize_promop_row,
)
from trials.services.patient_info.resolve import _build_in_memory
from trials.services.trial_details.trial_attributes import TrialAttributes
from tests.factories import TrialFactory

pytestmark = pytest.mark.django_db

DISEASE = 'multiple myeloma'
COMBINED = 'albumin_corrected_or_ionized_calcium'
IONIZED = 'ionized_calcium_level'
CORRECTED = 'albumin_corrected_serum_calcium_level'


class _Record:
    """PROMOP-shaped record: unset columns read as None."""

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return None


class _Surface(PatientRecordSurface):
    _meta = PatientInfo._meta


def _surface(row):
    return _Surface(_Record(**dict(row, person=SimpleNamespace(year_of_birth=2006))))


def _federated(row):
    normalized = normalize_promop_row(dict(row))
    return _build_in_memory(json.loads(JSONRenderer().render(normalized)), strict=True)


def _direct_normalized(row):
    return _build_in_memory(normalize_promop_row(dict(row)))


def _promop_builder(row):
    return build_patient_info_from_promop_row(dict(row))


PROMOP_BUILDERS = (
    ('surface', _surface),
    ('promop_builder', _promop_builder),
    ('normalized_json_inline', _federated),
    ('normalized_direct_inline', _direct_normalized),
)
PROMOP_IDS = [name for name, _ in PROMOP_BUILDERS]


def _row(**fields):
    return {'disease': DISEASE, **fields}


def _search(patient, **trial_fields):
    trial = TrialFactory(disease=DISEASE, **trial_fields)
    kept, _ = Trial.objects.filter(pk=trial.pk).filter_by_patient_info(patient)
    return kept.exists(), trial


def _status(patient, attr, **trial_fields):
    trial = TrialFactory(disease=DISEASE, **trial_fields)
    return UserToTrialAttrMatcher(trial, patient).attr_match_status(attr), trial


# ---------------------------------------------------------------------------
# Patient-side values
# ---------------------------------------------------------------------------

def test_corrected_formula_uses_albumin_and_never_falls_back_to_total():
    assert corrected_calcium_mg_dl(9.0, 'MG/DL', 3.0, 'G/DL') == Decimal('9.80')
    assert corrected_calcium_mg_dl(9.0, 'MG/DL', 30, 'G/L') == Decimal('9.80')
    # 2.5 mmol/L = 10.02 mg/dL; 3.0 g/dL albumin -> 10.82
    assert corrected_calcium_mg_dl(2.5, 'MMOL/L', 3.0, 'G/DL') == Decimal('10.82')
    assert corrected_calcium_mg_dl(9.0, 'MG/DL', None, 'G/DL') is None


def test_reported_corrected_value_wins_over_total_and_albumin():
    patient = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=9.0, serum_calcium_level_units='MG/DL',
        albumin_level=3.0, albumin_level_units='G/DL',
        albumin_corrected_serum_calcium_level=12.0,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    )
    attrs = PatientInfoAttributes(patient)
    assert attrs.get_value(CORRECTED) == Decimal('12.0')


def test_reported_corrected_in_mmol_converts_to_mg_dl():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=2.5,
        albumin_corrected_serum_calcium_level_units='MMOL/L',
    )
    assert PatientInfoAttributes(patient).get_value(CORRECTED) == pytest.approx(
        Decimal('10.02'), abs=Decimal('0.02'))


def test_missing_reported_corrected_and_albumin_stays_unknown():
    patient = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=9.0, serum_calcium_level_units='MG/DL',
    )
    attrs = PatientInfoAttributes(patient)
    assert attrs.get_value(CORRECTED) is None
    assert attrs.is_attr_blank(CORRECTED) is True


def test_legacy_inline_patient_calculates_corrected_from_total_and_albumin():
    patient = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=9.0, serum_calcium_level_units='MG/DL',
        albumin_level=3.0, albumin_level_units='G/DL',
    )
    assert PatientInfoAttributes(patient).get_value(CORRECTED) == Decimal('9.80')


@pytest.mark.parametrize('path_name,builder', PROMOP_BUILDERS, ids=PROMOP_IDS)
def test_promop_paths_read_reported_and_canonical_calcium_values(path_name, builder):
    reported = builder(_row(
        ionized_calcium_level=1.25,
        ionized_calcium_level_units='MMOL/L',
        albumin_corrected_serum_calcium_level=12.5,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    ))
    attrs = PatientInfoAttributes(reported)
    assert attrs.get_value(IONIZED) == pytest.approx(Decimal('5.01'), abs=Decimal('0.02'))
    assert attrs.get_value(CORRECTED) == Decimal('12.5')

    canonical = builder(_row(
        ionized_calcium_mg_dl=5.0,
        albumin_corrected_serum_calcium_mg_dl=9.8,
    ))
    attrs = PatientInfoAttributes(canonical)
    assert attrs.get_value(IONIZED) == Decimal('5.0')
    assert attrs.get_value(CORRECTED) == Decimal('9.8')


@pytest.mark.parametrize('path_name,builder', PROMOP_BUILDERS, ids=PROMOP_IDS)
def test_promop_paths_do_not_fabricate_corrected_from_unpaired_labs(path_name, builder):
    patient = builder(_row(
        serum_calcium_level=9.0,
        serum_calcium_level_units='MG/DL',
        serum_calcium_mg_dl=9.0,
        albumin_level=3.0,
        albumin_level_units='G/DL',
        albumin_g_dl=3.0,
    ))
    attrs = PatientInfoAttributes(patient)
    assert attrs.get_value(CORRECTED) is None
    assert attrs.is_attr_blank(CORRECTED) is True


@pytest.mark.parametrize('path_name,builder', PROMOP_BUILDERS, ids=PROMOP_IDS)
def test_promop_direct_calcium_pair_wins_over_canonical_fallback(path_name, builder):
    patient = builder(_row(
        ionized_calcium_level=5.5,
        ionized_calcium_level_units='MG/DL',
        ionized_calcium_mg_dl=4.0,
        albumin_corrected_serum_calcium_level=11.0,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        albumin_corrected_serum_calcium_mg_dl=9.0,
    ))
    attrs = PatientInfoAttributes(patient)
    assert attrs.get_value(IONIZED) == Decimal('5.5')
    assert attrs.get_value(CORRECTED) == Decimal('11.0')


@pytest.mark.parametrize('path_name,builder', PROMOP_BUILDERS, ids=PROMOP_IDS)
@pytest.mark.parametrize('unit', ['MG/L', 'mmol', 'g/dL'])
def test_unsupported_calcium_unit_is_unknown(path_name, builder, unit):
    patient = builder(_row(
        ionized_calcium_level=10,
        ionized_calcium_level_units=unit,
    ))
    attrs = PatientInfoAttributes(patient)
    assert attrs.get_value(IONIZED) is None
    assert attrs.is_attr_blank(IONIZED) is True


# ---------------------------------------------------------------------------
# Combined OR verdict and search
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('corrected,ionized,expected', [
    (12, None, 'matched'),      # corrected 12 / ionized Unknown
    (None, 5, 'matched'),       # Unknown / 5
    (14, 5, 'matched'),         # 14 / 5 (ionized still passes)
    (14, 7, 'not_matched'),     # 14 / 7 (both fail)
    (14, None, 'unknown'),      # 14 / Unknown (missing is not exclusion)
])
@pytest.mark.parametrize('path_name,builder', PROMOP_BUILDERS, ids=PROMOP_IDS)
def test_combined_or_example_table(path_name, builder, corrected, ionized, expected):
    patient = builder(_row(
        albumin_corrected_serum_calcium_level=corrected,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=ionized,
        ionized_calcium_level_units='MG/DL',
    ))
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_max': {
            'corrected': 13.5, 'ionized': 6.5,
        },
    }
    status, trial = _status(patient, COMBINED, **trial_fields)
    assert status == expected
    kept, _ = _search(patient, **trial_fields)
    assert kept == (expected != 'not_matched')


def test_combined_or_does_not_mix_into_and():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=14,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=5,
        ionized_calcium_level_units='MG/DL',
    )
    status, _ = _status(
        patient, COMBINED,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5, 'ionized': 6.5},
    )
    assert status == 'matched'


def test_combined_min_and_max_for_one_type_must_both_hold_on_same_type():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=12,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=7,
        ionized_calcium_level_units='MG/DL',
    )
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_min': {'corrected': 10, 'ionized': 4},
        'albumin_corrected_or_ionized_calcium_max': {'corrected': 13.5, 'ionized': 6.5},
    }
    status, trial = _status(patient, COMBINED, **trial_fields)
    assert status == 'matched'
    patient.albumin_corrected_serum_calcium_level = 9
    status, trial = _status(patient, COMBINED, **trial_fields)
    assert status == 'not_matched'
    kept, _ = _search(patient, **trial_fields)
    assert kept is False


def test_combined_min_only_and_bounds_of_same_type_are_same_type():
    patient = PatientInfo(
        disease=DISEASE,
        ionized_calcium_level=5,
        ionized_calcium_level_units='MG/DL',
        albumin_corrected_serum_calcium_level=14,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    )
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_min': {'corrected': 8, 'ionized': 4},
        'albumin_corrected_or_ionized_calcium_max': {'corrected': 13.5},
    }
    status, _ = _status(patient, COMBINED, **trial_fields)
    assert status == 'matched'
    kept, _ = _search(patient, **trial_fields)
    assert kept is True


def test_combined_threshold_shapes_are_validated():
    assert normalize_combined_bounds(None) is None
    assert normalize_combined_bounds({'corrected': 12, 'ionized': None}) == {'corrected': 12.0}
    for payload in (
        {'corrected': ''},
        {'corrected': 'unknown'},
        {'ionized': '13,5'},
        {'albumin_corrected': 12},
        'not-an-object',
        {'corrected': 25},
        {'ionized': 0},
    ):
        with pytest.raises(ValueError):
            normalize_combined_bounds(payload)


def test_combined_bounds_normalize_persisted_form_round_trips():
    normalized = normalize_combined_bounds({'corrected': '135.00000000001e-1'})
    assert normalized == {'corrected': 13.500000000001}
    persisted = json.loads(JSONRenderer().render(normalized))
    assert persisted == {'corrected': 13.500000000001}
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=14,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    )
    trial_fields = {'albumin_corrected_or_ionized_calcium_max': persisted}
    status, _ = _status(patient, COMBINED, **trial_fields)
    assert status == 'not_matched'
    kept, _ = _search(patient, **trial_fields)
    assert kept is False


def test_combined_bounds_normalization_rejects_unpersistable_precision():
    assert normalize_combined_bounds({'ionized': '0.5e0'}) == {'ionized': 0.5}
    assert normalize_combined_bounds(
        {'ionized': '5.000000000000e-1'}) == {'ionized': 0.5}
    with pytest.raises(ValueError):
        normalize_combined_bounds({'ionized': '5.123456789012e-1'})


def test_format_combined_values_and_bounds():
    assert format_combined_calcium_values(
        {'corrected': Decimal('12.0'), 'ionized': Decimal('5.00')},
    ) == 'Corrected: 12 mg/dL OR Ionized: 5 mg/dL'
    assert format_combined_calcium_bounds(
        {'corrected': 8, 'ionized': 4}, 'min',
    ) == 'Corrected: >=8 mg/dL OR Ionized: >=4 mg/dL'
    assert format_combined_calcium_bounds(
        {'corrected': 13.5}, 'max',
    ) == 'Corrected: <=13.5 mg/dL'


def test_overflowing_scientific_threshold_does_not_break_the_search_query():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=12,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=5,
        ionized_calcium_level_units='MG/DL',
    )
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_max': {
            'corrected': '1e1000003', 'ionized': 6.5,
        },
    }
    status, _ = _status(patient, COMBINED, **trial_fields)
    assert status == 'matched'
    kept, trial = _search(patient, **trial_fields)
    assert kept is True
    # The out-of-range corrected bound is ignored; the valid ionized arm
    # passes (5 <= 6.5), so the trial is eligible rather than breaking search.
    assert Trial.objects.filter(pk=trial.pk).with_potential_attrs_count(
        patient, search_type='eligible').exists()


def test_malformed_arm_is_not_eligible_even_when_its_other_bound_passes():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=12,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    )
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_min': {'corrected': 8},
        'albumin_corrected_or_ionized_calcium_max': {'corrected': ''},
    }
    status, trial = _status(patient, COMBINED, **trial_fields)
    assert status == 'unknown'
    kept, _ = _search(patient, **trial_fields)
    assert kept is True
    queryset = Trial.objects.filter(pk=trial.pk)
    assert not queryset.with_potential_attrs_count(
        patient, search_type='eligible').exists()
    assert queryset.with_potential_attrs_count(
        patient, search_type='potential').exists()


def test_legacy_alias_bound_keys_still_constrain_verdict_and_search():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=14,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    )
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_max': {'albumin_corrected': 13.5},
    }
    status, trial = _status(patient, COMBINED, **trial_fields)
    assert status == 'not_matched'
    kept, _ = _search(patient, **trial_fields)
    assert kept is False


def test_combined_or_status_helper_edge_cases():
    assert combined_or_status(None, None, {}, {}) == 'matched'
    assert combined_or_status(None, None, {'corrected': 8}, {}) == 'unknown'
    assert combined_or_status(12, None, {'corrected': 8}, {'corrected': 13}) == 'matched'
    assert combined_or_status(14, None, {'corrected': 8}, {'corrected': 13}) == 'not_matched'
    assert combined_or_status(14, 7, {'corrected': 8}, {'corrected': 13, 'ionized': 6}) == 'not_matched'
    # An out-of-range bound is unusable, not silently unconstrained.
    assert combined_or_status(14, None, {'corrected': 8}, {'corrected': 30}) == 'unknown'


# ---------------------------------------------------------------------------
# Standalone attributes: verdict and search
# ---------------------------------------------------------------------------

def test_standalone_attributes_compare_only_their_own_measurement():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=14,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=5,
        ionized_calcium_level_units='MG/DL',
    )
    trial_fields = {
        'ionized_calcium_min': 4, 'ionized_calcium_max': 6,
        'albumin_corrected_serum_calcium_min': 8,
        'albumin_corrected_serum_calcium_max': 13.5,
    }
    status, _ = _status(patient, IONIZED, **trial_fields)
    assert status == 'matched'
    status, _ = _status(patient, CORRECTED, **trial_fields)
    assert status == 'not_matched'
    kept, _ = _search(patient, ionized_calcium_min=4, ionized_calcium_max=6)
    assert kept is True


def test_standalone_units_and_missing_values_do_not_false_exclude():
    patient = PatientInfo(
        disease=DISEASE,
        ionized_calcium_level=1.25,
        ionized_calcium_level_units='MMOL/L',
    )
    status, trial = _status(patient, IONIZED, ionized_calcium_min=4, ionized_calcium_max=6)
    assert status == 'matched'
    patient.ionized_calcium_level = None
    status, trial = _status(patient, IONIZED, ionized_calcium_min=4, ionized_calcium_max=6)
    assert status == 'unknown'
    kept, _ = _search(patient, ionized_calcium_min=4, ionized_calcium_max=6)
    assert kept is True


def test_search_keeps_missing_values_and_excludes_only_definite_standalone_failures():
    patient = PatientInfo(
        disease=DISEASE,
        ionized_calcium_level=7,
        ionized_calcium_level_units='MG/DL',
        albumin_corrected_serum_calcium_level=None,
    )
    status, _ = _status(patient, IONIZED, ionized_calcium_min=4, ionized_calcium_max=6)
    assert status == 'not_matched'
    kept, _ = _search(patient, ionized_calcium_min=4, ionized_calcium_max=6)
    assert kept is False
    patient.ionized_calcium_level = None
    kept, _ = _search(patient, ionized_calcium_min=4, ionized_calcium_max=6)
    assert kept is True


def test_standalone_corrected_calcium_search_reports_calculated_and_unknown():
    reported = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=13,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    )
    kept, _ = _search(reported, albumin_corrected_serum_calcium_min=10,
                      albumin_corrected_serum_calcium_max=12)
    assert kept is False
    kept, _ = _search(reported, albumin_corrected_serum_calcium_min=12)
    assert kept is True

    calculated = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=9,
        serum_calcium_level_units='MG/DL',
        albumin_level=3,
        albumin_level_units='G/DL',
    )
    kept, _ = _search(calculated, albumin_corrected_serum_calcium_min=10.5)
    assert kept is False
    # 9.0 + 0.8*(4-3.0) = 9.8, which passes a maximum of 10.
    kept, _ = _search(calculated, albumin_corrected_serum_calcium_max=10)
    assert kept is True

    unknown = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=9,
        serum_calcium_level_units='MG/DL',
    )
    kept, _ = _search(unknown, albumin_corrected_serum_calcium_max=10)
    assert kept is True


def test_standalone_ionized_with_unsupported_unit_is_unknown_not_mis_scaled():
    patient = PatientInfo(
        disease=DISEASE,
        ionized_calcium_level=10,
        ionized_calcium_level_units='MG/L',
    )
    status, _ = _status(patient, IONIZED, ionized_calcium_min=4, ionized_calcium_max=6)
    assert status == 'unknown'
    kept, _ = _search(patient, ionized_calcium_min=4, ionized_calcium_max=6)
    assert kept is True


# ---------------------------------------------------------------------------
# Counts and fill-in
# ---------------------------------------------------------------------------

def test_combined_unknown_is_potential_not_eligible_and_prompts_missing_measurement():
    patient = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=15,
        serum_calcium_level_units='MG/DL',
        albumin_level=3,
        albumin_level_units='G/DL',
        ionized_calcium_level=None,
    )
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_max': {
            'corrected': 13.5, 'ionized': 6.5,
        },
    }
    # 15 + 0.8*(4-3) = 15.8, over corrected max 13.5; ionized missing -> unknown.
    trial = TrialFactory(disease=DISEASE, **trial_fields)
    queryset = Trial.objects.filter(pk=trial.pk)
    assert queryset.with_potential_attrs_count(
        patient, search_type='potential').exists()
    assert not queryset.with_potential_attrs_count(
        patient, search_type='eligible').exists()
    rows = trial.attrs_to_fill_in({'albumin_corrected_or_ionized_calcium': 1}, patient)
    keys = [(row['trialAttributeName'], row['userAttributeName']) for row in rows]
    assert len(keys) == len(set(keys))
    assert 'ionizedCalciumLevel' in {row['userAttributeName'] for row in rows}


def test_combined_matched_counts_as_eligible_not_potential():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=12,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=7,
        ionized_calcium_level_units='MG/DL',
    )
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5, 'ionized': 6.5},
    )
    queryset = Trial.objects.filter(pk=trial.pk)
    assert queryset.with_potential_attrs_count(
        patient, search_type='eligible').exists()
    assert not queryset.with_potential_attrs_count(
        patient, search_type='potential').exists()


def test_fill_in_prompts_skip_a_combined_trial_that_already_passes():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=12,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=7,
        ionized_calcium_level_units='MG/DL',
    )
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5, 'ionized': 6.5},
    )
    rows = trial.attrs_to_fill_in(
        {'albumin_corrected_or_ionized_calcium': 1}, patient)
    assert 'albuminCorrectedOrIonizedCalciumMax' not in {
        row['trialAttributeName'] for row in rows
    }


def test_exact_mapper_fill_in_handles_combined_calcium_without_duplicates():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=14,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    )
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5, 'ionized': 6.5},
    )
    rows = UserToTrialAttrsMapper().potential_attrs_for_trial(
        trial, {'albumin_corrected_or_ionized_calcium': 1}, patient_info=patient)
    assert rows
    keys = [(row['trialAttributeName'], row['userAttributeName']) for row in rows]
    assert len(keys) == len(set(keys))
    assert {row['userAttributeName'] for row in rows} == {'ionizedCalciumLevel'}


def test_exact_mapper_fill_in_does_not_re_prompt_high_precision_converted_reading():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=Decimal('3.50'),
        albumin_corrected_serum_calcium_level_units='MMOL/L',
        ionized_calcium_level=None,
    )
    converted = PatientInfoAttributes(patient).get_value(CORRECTED)
    assert converted is not None and len(str(converted).split('.')[-1]) > 12
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5, 'ionized': 6.5},
    )
    rows = UserToTrialAttrsMapper().potential_attrs_for_trial(
        trial, {'albumin_corrected_or_ionized_calcium': 1}, patient_info=patient)
    assert rows
    assert {row['userAttributeName'] for row in rows} == {'ionizedCalciumLevel'}


def test_combined_counts_sql_marks_unknown_potential_and_matched_eligible():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=14,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=None,
    )
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5, 'ionized': 6.5},
    )
    attrs, eligible = UserToTrialAttrsMapper().potential_attrs_to_check(
        patient, with_eligible=True)
    assert COMBINED in attrs
    values = Trial.objects.filter(pk=trial.pk).annotate(
        potential=RawSQL(attrs[COMBINED], []),
        eligible=RawSQL(eligible[COMBINED], []),
    ).values('potential', 'eligible').get()
    assert values == {'potential': 1, 'eligible': None}

    matched = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=12,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=5,
        ionized_calcium_level_units='MG/DL',
    )
    attrs, eligible = UserToTrialAttrsMapper().potential_attrs_to_check(
        matched, with_eligible=True)
    values = Trial.objects.filter(pk=trial.pk).annotate(
        eligible=RawSQL(eligible[COMBINED], []),
    ).values_list('eligible', flat=True).get()
    assert values == 1


def test_combined_bounds_absent_patient_count_path():
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5},
    )
    sql = UserToTrialAttrsMapper().potential_attrs_to_check(
        patient_info=None, counts={COMBINED: 7})[COMBINED]
    value = Trial.objects.filter(pk=trial.pk).annotate(v=RawSQL(sql, [])).values_list('v', flat=True).get()
    assert value == 7

    malformed = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': ''},
    )
    value = Trial.objects.filter(pk=malformed.pk).annotate(
        v=RawSQL(sql, [])).values_list('v', flat=True).get()
    assert value == 7


# ---------------------------------------------------------------------------
# Trial details
# ---------------------------------------------------------------------------

def test_trial_details_combined_and_corrected_sources():
    patient = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=9,
        serum_calcium_level_units='MG/DL',
        albumin_level=3,
        albumin_level_units='G/DL',
    )
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_serum_calcium_min=8,
        albumin_corrected_serum_calcium_max=13.5,
        albumin_corrected_or_ionized_calcium_min={'corrected': 8},
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5, 'ionized': 6.5},
    )
    details = TrialAttributes(trial, patient_info=patient).details()
    corrected = details['albuminCorrectedSerumCalciumMax']
    assert corrected['ureadonly'] is True
    sources = {item['name'] for item in corrected['subform_details']}
    assert sources == {
        'albuminCorrectedSerumCalciumLevel', 'serumCalciumLevel', 'albuminLevel',
    }
    combined_max = details['albuminCorrectedOrIonizedCalciumMax']
    assert combined_max['type'] == 'string'
    assert isinstance(combined_max['value'], str)
    assert 'Corrected:' in combined_max['value']
    assert 'Ionized:' in combined_max['value']
    assert isinstance(combined_max['uvalue'], str)
    assert 'Corrected:' in combined_max['uvalue']

    patient.albumin_corrected_serum_calcium_level = 12
    patient.albumin_corrected_serum_calcium_level_units = 'MG/DL'
    details = TrialAttributes(trial, patient_info=patient).details()
    corrected = details['albuminCorrectedSerumCalciumMax']
    assert corrected['ureadonly'] is False


def test_calcium_subforms_prefill_raw_values_and_preserve_unsupported_units():
    from exact_matching.trial_details.configs import patient_info_attr_units_for

    patient = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=2.5,
        serum_calcium_level_units='MMOL/L',
        albumin_level=35,
        albumin_level_units='G/L',
        ionized_calcium_level=10,
        ionized_calcium_level_units='MG/L',
    )
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_serum_calcium_max=13.5,
    )
    details = TrialAttributes(trial, patient_info=patient).details()
    subform = {
        item['name']: item
        for item in details['albuminCorrectedSerumCalciumMax']['subform_details']
    }
    assert subform['serumCalciumLevel']['value'] == Decimal('2.50')
    assert subform['albuminLevel']['value'] == Decimal('35.00')
    units = patient_info_attr_units_for(IONIZED, patient)
    assert units['uvalue'] == 'MG/L'

    combined_trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'ionized': 6.5},
    )
    combined_attrs = TrialAttributes(
        combined_trial, patient_info=patient).get_user_subform_attrs()
    entries = {
        item['name']: item
        for group in combined_attrs.values()
        for item in group
    }
    assert entries['ionizedCalciumLevel']['value'] == Decimal('10')
    assert entries['ionizedCalciumLevel']['uunits'] == 'MG/L'


@pytest.mark.parametrize('path_name,builder', PROMOP_BUILDERS, ids=PROMOP_IDS)
def test_promop_calculated_corrected_is_not_an_editable_reported_input(path_name, builder):
    row = _row(
        serum_calcium_level=9.0,
        serum_calcium_level_units='MG/DL',
        serum_calcium_mg_dl=9.0,
        albumin_level=3.0,
        albumin_level_units='G/DL',
        albumin_g_dl=3.0,
        albumin_corrected_serum_calcium_level=None,
        albumin_corrected_serum_calcium_level_units=None,
        albumin_corrected_serum_calcium_mg_dl=9.8,
    )
    patient = builder(row)
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_serum_calcium_max=13.5,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5, 'ionized': 6.5},
    )
    attrs = TrialAttributes(trial, patient_info=patient)
    details = attrs.details()
    corrected_sources = {
        item['name']: item
        for item in details['albuminCorrectedSerumCalciumMax']['subform_details']
    }
    assert corrected_sources['albuminCorrectedSerumCalciumLevel']['value'] is None
    assert {'serumCalciumLevel', 'albuminLevel'} <= set(corrected_sources)
    subform_fields = {
        item['name']: item
        for group in attrs.get_user_subform_attrs().values()
        for item in group
    }
    assert subform_fields['albuminCorrectedSerumCalciumLevel']['value'] is None


def test_surface_canonical_calcium_values_are_read_models_not_reported_inputs():
    record = _Record(
        serum_calcium_level=Decimal('9.0'),
        serum_calcium_level_units='MG/DL',
        serum_calcium_mg_dl=Decimal('9.0'),
        albumin_level=Decimal('3.0'),
        albumin_level_units='G/DL',
        albumin_g_dl=Decimal('3.0'),
        albumin_corrected_serum_calcium_level=None,
        albumin_corrected_serum_calcium_level_units=None,
        albumin_corrected_serum_calcium_mg_dl=Decimal('9.8'),
        ionized_calcium_level=None,
        ionized_calcium_level_units=None,
        ionized_calcium_mg_dl=Decimal('5.0'),
    )
    surface = _Surface(record)
    attrs = PatientInfoAttributes(surface)
    assert attrs.get_value(CORRECTED) == Decimal('9.8')
    assert attrs.get_value(IONIZED) == Decimal('5.0')
    assert surface.albumin_corrected_serum_calcium_level == Decimal('9.8')
    assert surface.albumin_corrected_serum_calcium_level_units == 'mg/dL'
    assert surface.ionized_calcium_level == Decimal('5.0')
    assert surface.ionized_calcium_level_units == 'mg/dL'


def test_inline_camel_case_calcium_payload_reaches_matching():
    patient = _build_in_memory({
        'disease': DISEASE,
        'ionizedCalciumLevel': '1.25',
        'ionizedCalciumLevelUnits': 'MMOL/L',
        'albuminCorrectedSerumCalciumLevel': '12.5',
        'albuminCorrectedSerumCalciumLevelUnits': 'MG/DL',
    }, strict=True)
    attrs = PatientInfoAttributes(patient)
    assert attrs.get_value(IONIZED) == pytest.approx(Decimal('5.01'), abs=Decimal('0.02'))
    assert attrs.get_value(CORRECTED) == Decimal('12.5')
    trial = TrialFactory(
        disease=DISEASE,
        ionized_calcium_min=4,
        ionized_calcium_max=6,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5, 'ionized': 6.5},
    )
    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(IONIZED) == 'matched'
    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(COMBINED) == 'matched'


# ---------------------------------------------------------------------------
# Review regressions
# ---------------------------------------------------------------------------

def test_match_score_sql_stays_within_postgres_argument_limit():
    patient = build_patient_info_from_promop_row({
        'disease': 'breast cancer',
        'english_speak': True,
        'tumor_stage': 'T1',
        'nodes_stage': 'N1',
        'distant_metastasis_stage': 'M1',
    })
    TrialFactory(disease='breast cancer')
    row = Trial.objects.with_potential_attrs_count(
        patient, search_type='all',
    ).values('potential_attrs_count', 'match_score', 'potential_profit_avg').first()
    assert row is not None


def test_out_of_range_alternative_stays_unknown_and_not_excluded():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=14,
        albumin_corrected_serum_calcium_level_units='MG/DL',
        ionized_calcium_level=None,
    )
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_max': {
            'corrected': 13.5, 'ionized': 55,
        },
    }
    status, trial = _status(patient, COMBINED, **trial_fields)
    assert status == 'unknown'
    kept, _ = _search(patient, **trial_fields)
    assert kept is True
    assert Trial.objects.filter(pk=trial.pk).with_potential_attrs_count(
        patient, search_type='potential').exists()


def test_formatting_overflowing_bounds_does_not_raise():
    assert format_combined_calcium_bounds(
        {'corrected': '1e1000003'}, 'max') == 'Corrected: invalid threshold'
    assert format_combined_calcium_values(
        {'corrected': Decimal('1e1000003')}) is None
    # A huge inline reading is unknown, not a 500 in matching/counts/details.
    patient = _build_in_memory({
        'disease': DISEASE,
        'serum_calcium_level': '1e40',
        'serum_calcium_level_units': 'MG/DL',
        'albumin_level': '3',
        'albumin_level_units': 'G/DL',
        'ionized_calcium_level': '1e40',
        'ionized_calcium_level_units': 'MG/DL',
    }, strict=True)
    assert PatientInfoAttributes(patient).get_value(CORRECTED) is None
    assert PatientInfoAttributes(patient).get_value(IONIZED) is None
    trial = TrialFactory(
        disease=DISEASE,
        ionized_calcium_min=4,
        albumin_corrected_serum_calcium_max=13.5,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5},
    )
    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(IONIZED) == 'unknown'
    assert Trial.objects.filter(pk=trial.pk).with_potential_attrs_count(
        patient).exists()


def test_numeric_bound_syntax_agrees_between_matcher_and_search():
    patient = PatientInfo(
        disease=DISEASE,
        ionized_calcium_level=7,
        ionized_calcium_level_units='MG/DL',
    )
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_max': {'ionized': ' 6.5 '},
    }
    status, trial = _status(patient, COMBINED, **trial_fields)
    assert status == 'unknown'
    kept, _ = _search(patient, **trial_fields)
    assert kept is True


def test_calculated_corrected_row_displays_value_and_keeps_reported_input_blank():
    patient = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=9,
        serum_calcium_level_units='MG/DL',
        albumin_level=3,
        albumin_level_units='G/DL',
    )
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_serum_calcium_max=13.5,
    )
    attrs = TrialAttributes(trial, patient_info=patient)
    row = attrs.details()['albuminCorrectedSerumCalciumMax']
    assert row['ureadonly'] is True
    assert row['uvalue'] == Decimal('9.80')
    assert row['uunits'] == 'mg/dL'
    subform = {
        item['name']: item
        for item in row['subform_details']
    }
    assert subform['albuminCorrectedSerumCalciumLevel']['value'] is None


@pytest.mark.parametrize('path_name,builder', PROMOP_BUILDERS, ids=PROMOP_IDS)
def test_canonical_only_ionized_row_is_readonly_in_trial_details(path_name, builder):
    patient = builder(_row(ionized_calcium_mg_dl=5.0))
    trial = TrialFactory(disease=DISEASE, ionized_calcium_max=6.5)
    row = TrialAttributes(trial, patient_info=patient).details()['ionizedCalciumMax']
    assert row['ureadonly'] is True
    assert row['uvalue'] == Decimal('5.0')
    assert row['uunits'] == 'mg/dL'


def test_fill_in_resolves_legacy_alias_and_skips_out_of_range_bounds():
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'albumin_corrected': 13.5},
    )
    rows = UserToTrialAttrsMapper().potential_attrs_for_trial(
        trial, {COMBINED: 1}, patient_info=PatientInfo(disease=DISEASE))
    assert {row['userAttributeName'] for row in rows} == {
        'albuminCorrectedSerumCalciumLevel',
    }

    out_of_range = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': 30},
    )
    rows = UserToTrialAttrsMapper().potential_attrs_for_trial(
        out_of_range, {COMBINED: 1}, patient_info=PatientInfo(disease=DISEASE))
    assert rows == []


@pytest.mark.parametrize('marker', [1, True, 'ionized_calcium_level', {'a': 1}, [1]])
def test_malformed_calcium_provenance_marker_does_not_crash_inline_build(marker):
    patient = _build_in_memory({
        'disease': DISEASE,
        'ionized_calcium_level': 5,
        'ionized_calcium_level_units': 'MG/DL',
        '_calcium_canonical_only': marker,
    }, strict=True)
    assert PatientInfoAttributes(patient).get_value(IONIZED) == Decimal('5')


def test_direct_get_user_details_formats_combined_uvalue():
    patient = PatientInfo(
        disease=DISEASE,
        albumin_corrected_serum_calcium_level=12,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    )
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5},
    )
    details = TrialAttributes(trial, patient_info=patient).get_user_details(
        subform_attrs={})
    assert details['albumin_corrected_or_ionized_calcium_max']['uvalue'] == (
        'Corrected: 12 mg/dL')


def test_legacy_micromoles_unit_alias_is_treated_as_mmol():
    patient = PatientInfo(
        disease=DISEASE,
        ionized_calcium_level=1.25,
        ionized_calcium_level_units='MICROMOLES/L',
    )
    assert PatientInfoAttributes(patient).get_value(IONIZED) == pytest.approx(
        Decimal('5.01'), abs=Decimal('0.02'))


def test_match_score_parenthesizes_chunked_filled_sum():
    trial = TrialFactory(disease=DISEASE)
    row = Trial.objects.filter(pk=trial.pk).add_potential_attrs_count(
        [],
        filled_attributes=['1'] + ['NULL'] * 90,
    ).values('match_score', 'potential_attrs_count').get()
    assert row == {'match_score': 100, 'potential_attrs_count': 0}


def test_fill_in_checks_both_bounds_before_prompting():
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_min={'corrected': 5},
        albumin_corrected_or_ionized_calcium_max={'corrected': ''},
    )
    rows = UserToTrialAttrsMapper().potential_attrs_for_trial(
        trial, {COMBINED: 1}, patient_info=PatientInfo(disease=DISEASE))
    assert rows == []


def test_malformed_calcium_provenance_marker_does_not_crash_normalize():
    for marker in (1, True, 'ionized_calcium_level', {'a': 1}, 1.5):
        row = normalize_promop_row({
            'disease': DISEASE,
            'albumin_corrected_serum_calcium_mg_dl': 9.8,
            '_calcium_canonical_only': marker,
        })
        assert row['albumin_corrected_serum_calcium_level'] == Decimal('9.8')
        assert row['_calcium_canonical_only'] == [
            'albumin_corrected_serum_calcium_level',
        ]


def test_zero_reported_calcium_does_not_suppress_fallback_or_formula():
    # Legacy inline formula still calculates when the reported field is 0.
    legacy = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=9,
        serum_calcium_level_units='MG/DL',
        albumin_level=3,
        albumin_level_units='G/DL',
        albumin_corrected_serum_calcium_level=0,
        albumin_corrected_serum_calcium_level_units='MG/DL',
    )
    assert PatientInfoAttributes(legacy).get_value(CORRECTED) == Decimal('9.80')

    # PROMOP surface/row/adapter zero direct pair falls back to canonical.
    for path_name, builder in PROMOP_BUILDERS:
        patient = builder(_row(
            albumin_corrected_serum_calcium_level=0,
            albumin_corrected_serum_calcium_level_units='MG/DL',
            albumin_corrected_serum_calcium_mg_dl=9.8,
            ionized_calcium_level=0,
            ionized_calcium_level_units='MG/DL',
            ionized_calcium_mg_dl=5.0,
        ))
        attrs = PatientInfoAttributes(patient)
        assert attrs.get_value(CORRECTED) == Decimal('9.8'), path_name
        assert attrs.get_value(IONIZED) == Decimal('5.0'), path_name


def test_present_reported_corrected_with_unsupported_unit_stays_unknown():
    patient = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=9,
        serum_calcium_level_units='MG/DL',
        albumin_level=3,
        albumin_level_units='G/DL',
        albumin_corrected_serum_calcium_level=12,
        albumin_corrected_serum_calcium_level_units='MG/L',
    )
    assert PatientInfoAttributes(patient).get_value(CORRECTED) is None


def test_padded_patient_reading_is_trimmed_but_padded_bound_is_malformed():
    patient = _surface(_row(
        ionized_calcium_level=' 5.2 ',
        ionized_calcium_level_units='MG/DL',
    ))
    assert PatientInfoAttributes(patient).get_value(IONIZED) == Decimal('5.2')
    trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'ionized': ' 6.5 '},
    )
    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(
        COMBINED) == 'unknown'
    assert format_combined_calcium_bounds({'ionized': ' 6.5 '}, 'max') == (
        'Ionized: invalid threshold')


def test_format_combined_bounds_flags_malformed_alias():
    assert format_combined_calcium_bounds({'corrected': ''}, 'max') == (
        'Corrected: invalid threshold')
    assert format_combined_calcium_bounds(
        {'corrected': '', 'albumin_corrected': 12}, 'max') == (
        'Corrected: invalid threshold')


def test_normalized_row_without_calcium_keys_is_marked_promop_backed():
    normalized = normalize_promop_row({'disease': DISEASE})
    patient = _build_in_memory(
        json.loads(JSONRenderer().render(normalized)), strict=True)
    assert patient._promop_backed is True


def test_legacy_micromoles_serum_unit_keeps_display_label():
    from exact_matching.trial_details.configs import patient_info_attr_units_for

    patient = PatientInfo(
        disease=DISEASE,
        serum_calcium_level=2.5,
        serum_calcium_level_units='MICROMOLES/L',
    )
    details = patient_info_attr_units_for('serum_calcium_level', patient)
    assert details['uvalue'] == 'MMOL/L'


def test_high_precision_float_bound_is_unknown_on_both_paths():
    patient = PatientInfo(
        disease=DISEASE,
        ionized_calcium_level=6.2,
        ionized_calcium_level_units='MG/DL',
    )
    trial_fields = {
        'albumin_corrected_or_ionized_calcium_max': {
            'ionized': 6.123456789012345,
        },
    }
    status, _ = _status(patient, COMBINED, **trial_fields)
    assert status == 'unknown'
    kept, _ = _search(patient, **trial_fields)
    assert kept is True
    with pytest.raises(ValueError):
        normalize_combined_bounds({'ionized': 6.123456789012345})


def test_typed_missing_attributes_expands_combined_and_counts_per_source():
    from types import SimpleNamespace
    from exact_matching.request_evaluation import TrialResult
    from trials.services.matching.typed_runtime import (
        attribute_counts, missing_attributes,
    )

    patient = PatientInfo(disease=DISEASE)
    corrected_trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'corrected': 13.5},
    )
    ionized_trial = TrialFactory(
        disease=DISEASE,
        albumin_corrected_or_ionized_calcium_max={'ionized': 6.5},
    )
    result = TrialResult(1, '', 'potential', 0, (), (), (COMBINED,))
    rows = missing_attributes(result, {COMBINED: 9}, patient, trial=corrected_trial)
    assert {row['userAttributeName'] for row in rows} == {
        'albuminCorrectedSerumCalciumLevel',
    }
    assert rows[0]['trialAttributeName'] == 'albuminCorrectedOrIonizedCalciumMax'
    assert rows[0]['count'] == 9
    assert missing_attributes(result, {COMBINED: 9}, patient) == []

    results = {
        corrected_trial.pk: result,
        ionized_trial.pk: result,
    }
    evaluation = SimpleNamespace(
        patient_info=patient,
        result_for=lambda pk: results[pk],
    )
    counts = attribute_counts([corrected_trial, ionized_trial], evaluation)
    assert counts[f'{COMBINED}:albumin_corrected_serum_calcium_level'] == 1
    assert counts[f'{COMBINED}:ionized_calcium_level'] == 1


def test_row_preserves_unsupported_calcium_unit_and_value():
    patient = PatientInfo(
        disease=DISEASE,
        ionized_calcium_level=10,
        ionized_calcium_level_units='MG/L',
    )
    trial = TrialFactory(disease=DISEASE, ionized_calcium_max=6.5)
    row = TrialAttributes(trial, patient_info=patient).details()['ionizedCalciumMax']
    assert row['uvalue'] == 10
    assert row['uunits'] == 'MG/L'


def test_hand_built_malformed_canonical_only_marker_does_not_crash():
    from exact_matching.trial_details.configs import calcium_reported_value

    patient = PatientInfo(
        disease=DISEASE,
        ionized_calcium_level=5,
        ionized_calcium_level_units='MG/DL',
    )
    patient._calcium_canonical_only = 1
    assert calcium_reported_value(patient, IONIZED) == 5
