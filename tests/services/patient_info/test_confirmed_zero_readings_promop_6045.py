"""PROMOP row-adapter half of confirmed-zero readings (#6045).

Exact's service resolves PROMOP rows through `normalize_promop_row` /
`build_patient_info_from_promop_row`. A populated source column holding 0 or a
`user_edited_fields` edit naming the source proves the stored zero is an answer;
an inline payload without the host marker keeps its legacy Unknown reading.
"""
import pytest

from exact_matching.matcher import UserToTrialAttrMatcher
from exact_matching.patient_info.patient_info_attributes import PatientInfoAttributes
from exact_matching.patient_info.zero_readings import zero_is_confirmed_answer
from trials.models import Trial
from trials.services.patient_info.promop_adapter import (
    build_patient_info_from_promop_row, normalize_promop_row,
)
from trials.services.patient_info.resolve import _build_in_memory
from tests.factories import TrialFactory

pytestmark = pytest.mark.django_db


#: field, min column, max column, ordinary value, disease, PROMOP source columns
FIELDS = (
    ('white_blood_cell_count', 'white_blood_cell_count_min',
     'white_blood_cell_count_max', 7000, 'multiple myeloma',
     ('wbc_count_thousand_per_ul', 'white_blood_cell_count')),
    ('absolute_lymphocyte_count', 'absolute_lymphocyte_count_min',
     'absolute_lymphocyte_count_max', 5000, 'chronic lymphocytic leukemia',
     ('alc_thousand_per_ul', 'absolute_lymphocyte_count')),
    ('clonal_plasma_cells', 'clonal_plasma_cells_min',
     'clonal_plasma_cells_max', 40, 'multiple myeloma',
     ('clonal_plasma_cells',)),
)
FIELD_IDS = [row[0] for row in FIELDS]


def _row(disease, **fields):
    return {'disease': disease, 'patient_age': 65, **fields}


def _search_keeps(patient, trial):
    kept, _ = Trial.objects.filter(pk=trial.pk).filter_by_patient_info(patient)
    return kept.exists()


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_populated_source_zero_is_a_recorded_reading(
        field, min_col, max_col, normal, disease, sources):
    for source in sources:
        for value in (0, '0.0'):
            row = normalize_promop_row(_row(disease, **{source: value}))
            assert row['_confirmed_zero_readings'] == [field]


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_non_zero_source_proves_nothing_about_zero(
        field, min_col, max_col, normal, disease, sources):
    for source in sources:
        row = normalize_promop_row(_row(disease, **{source: 3}))
        assert '_confirmed_zero_readings' not in row


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_boolean_false_source_is_not_a_zero_reading(
        field, min_col, max_col, normal, disease, sources):
    for source in sources:
        for edited in (False, True):
            row = dict(_row(disease, **{source: False}))
            if edited:
                row['user_edited_fields'] = [source]
            normalized = normalize_promop_row(dict(row))
            assert '_confirmed_zero_readings' not in normalized

            patient = build_patient_info_from_promop_row(dict(row))
            assert zero_is_confirmed_answer(patient, field) is False
            assert PatientInfoAttributes(patient).is_attr_blank(field) is True
            trial = TrialFactory(disease=disease, **{min_col: normal})
            assert UserToTrialAttrMatcher(
                trial, patient).attr_match_status(field) == 'unknown'
            assert _search_keeps(patient, trial)


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_user_edited_field_names_prove_zero(
        field, min_col, max_col, normal, disease, sources):
    for source in sources:
        row = normalize_promop_row(_row(disease, user_edited_fields=[source]))
        assert row['_confirmed_zero_readings'] == [field]
        patient = build_patient_info_from_promop_row(dict(row))
        assert zero_is_confirmed_answer(patient, field) is True


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_promop_source_zero_fails_minimum_end_to_end(
        field, min_col, max_col, normal, disease, sources):
    """Row -> PatientInfo -> matcher and queryset agree on the failure."""
    patient = build_patient_info_from_promop_row(
        _row(disease, **{sources[0]: 0}))
    assert zero_is_confirmed_answer(patient, field) is True
    assert PatientInfoAttributes(patient).is_attr_blank(field) is False

    failing = TrialFactory(disease=disease, **{min_col: normal})
    passing = TrialFactory(disease=disease, **{max_col: normal})
    assert UserToTrialAttrMatcher(failing, patient).attr_match_status(field) == 'not_matched'
    assert UserToTrialAttrMatcher(passing, patient).attr_match_status(field) == 'matched'
    assert not _search_keeps(patient, failing)
    assert _search_keeps(patient, passing)


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_promop_edit_confirms_the_zero_end_to_end(
        field, min_col, max_col, normal, disease, sources):
    patient = build_patient_info_from_promop_row(_row(
        disease,
        user_edited_fields=[sources[0]],
        **{sources[0]: 0},
    ))
    assert zero_is_confirmed_answer(patient, field) is True
    assert PatientInfoAttributes(patient).is_attr_blank(field) is False

    trial = TrialFactory(disease=disease, **{min_col: normal})
    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(field) == 'not_matched'
    assert not _search_keeps(patient, trial)


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_confirmed_zero_marker_survives_a_second_normalisation_pass(
        field, min_col, max_col, normal, disease, sources):
    source = sources[0]
    once = normalize_promop_row(_row(disease, **{source: 0}))
    twice = normalize_promop_row(dict(once, **{source: None}))
    assert twice['_confirmed_zero_readings'] == [field]


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_an_inline_payload_without_marker_keeps_zero_unknown(
        field, min_col, max_col, normal, disease, sources):
    patient = build_patient_info_from_promop_row(_row(disease, **{field: 0}))
    # The direct field is itself a PROMOP source column, so the row proves it.
    assert zero_is_confirmed_answer(patient, field) is True

    inline = _build_in_memory(_row(disease, **{field: 0}))
    assert zero_is_confirmed_answer(inline, field) is False
    assert PatientInfoAttributes(inline).is_attr_blank(field) is True
    trial = TrialFactory(disease=disease, **{min_col: normal})
    assert UserToTrialAttrMatcher(trial, inline).attr_match_status(field) == 'unknown'
    assert _search_keeps(inline, trial)


def test_measured_source_zero_survives_a_boolean_alias_with_an_edit_marker():
    row = _row(
        'chronic lymphocytic leukemia',
        alc_thousand_per_ul=0,
        absolute_lymphocyte_count=False,
        user_edited_fields=['alc_thousand_per_ul'],
    )
    patient = build_patient_info_from_promop_row(row)
    assert zero_is_confirmed_answer(patient, 'absolute_lymphocyte_count') is True
    assert PatientInfoAttributes(
        patient).is_attr_blank('absolute_lymphocyte_count') is False
    trial = TrialFactory(
        disease='chronic lymphocytic leukemia',
        absolute_lymphocyte_count_min=5000)
    assert UserToTrialAttrMatcher(
        trial, patient).attr_match_status('absolute_lymphocyte_count') == 'not_matched'
    assert not _search_keeps(patient, trial)


def test_anc_row_preserves_a_direct_zero_beside_a_boolean_canonical():
    patient = build_patient_info_from_promop_row({
        'disease': 'multiple myeloma',
        'patient_age': 65,
        'anc_thousand_per_ul': False,
        'absolute_neutrophile_count': 0,
    })
    assert zero_is_confirmed_answer(patient, 'absolute_neutrophile_count') is True
    assert PatientInfoAttributes(
        patient).is_attr_blank('absolute_neutrophile_count') is False
    trial = TrialFactory(
        disease='multiple myeloma', absolute_neutrophile_count_min=1000)
    assert UserToTrialAttrMatcher(
        trial, patient).attr_match_status('absolute_neutrophile_count') == 'not_matched'
    assert not _search_keeps(patient, trial)


def test_anc_row_with_boolean_canonical_sets_canonical_unit_on_direct_zero():
    patient = build_patient_info_from_promop_row({
        'disease': 'multiple myeloma',
        'patient_age': 65,
        'anc_thousand_per_ul': False,
        'absolute_neutrophile_count': 0,
        'absolute_neutrophile_count_units': False,
    })
    assert 'absolute_neutrophile_count' in patient._confirmed_zero_readings
    assert patient.absolute_neutrophile_count_units == 'CELLS/UL'
    assert PatientInfoAttributes(
        patient).is_attr_blank('absolute_neutrophile_count') is False
    trial = TrialFactory(
        disease='multiple myeloma', absolute_neutrophile_count_min=1000)
    assert UserToTrialAttrMatcher(
        trial, patient).attr_match_status('absolute_neutrophile_count') == 'not_matched'
    assert not _search_keeps(patient, trial)


def test_boolean_canonical_count_resets_unit_when_reading_is_discarded():
    row = normalize_promop_row({
        'disease': 'multiple myeloma',
        'anc_thousand_per_ul': False,
        'absolute_neutrophile_count_units': False,
    })
    assert row['absolute_neutrophile_count'] is None
    assert row['absolute_neutrophile_count_units'] == 'CELLS/UL'
    patient = build_patient_info_from_promop_row({
        'disease': 'multiple myeloma',
        'anc_thousand_per_ul': False,
        'absolute_neutrophile_count_units': False,
    })
    assert PatientInfoAttributes(
        patient).is_attr_blank('absolute_neutrophile_count') is True
    trial = TrialFactory(
        disease='multiple myeloma', absolute_neutrophile_count_min=1000)
    assert UserToTrialAttrMatcher(
        trial, patient).attr_match_status('absolute_neutrophile_count') == 'unknown'
    assert _search_keeps(patient, trial)
