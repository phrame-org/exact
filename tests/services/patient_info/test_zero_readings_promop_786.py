"""The host half of the confirmed-zero guard: PROMOP rows and inline payloads.

`exact_matching` cannot know which stored zero is a reading (#786), so EXACT
derives the marker from the PROMOP row — a populated source column, or a
`user_edited_fields` edit, is a measurement; CB's retired seed has neither — and
carries it to the package on the patient. An inline payload can name it too,
but its own lab value cannot prove itself: CB's seed wrote the same 0.
"""
import pytest

from exact_matching.patient_info.zero_readings import zero_is_confirmed_answer
from trials.models import Trial
from trials.services.patient_info.promop_adapter import (
    build_patient_info_from_promop_row, normalize_promop_row,
)
from trials.services.patient_info.resolve import _build_in_memory
from tests.factories import TrialFactory

pytestmark = pytest.mark.django_db


ROW = {'disease': 'Multiple Myeloma', 'patient_age': 65}


@pytest.mark.parametrize('source, lab', [
    ('anc_thousand_per_ul', 'absolute_neutrophile_count'),
    ('platelet_count_thousand_per_ul', 'platelet_count'),
    ('hemoglobin_g_dl', 'hemoglobin_level'),
])
def test_a_populated_source_zero_is_a_reading(source, lab):
    row = normalize_promop_row(dict(ROW, **{source: 0}))

    assert row['_confirmed_zero_readings'] == [lab]


@pytest.mark.parametrize('source, lab', [
    ('anc_thousand_per_ul', 'absolute_neutrophile_count'),
    ('platelet_count_thousand_per_ul', 'platelet_count'),
    ('hemoglobin_g_dl', 'hemoglobin_level'),
])
def test_a_non_zero_reading_proves_nothing_about_zero(source, lab):
    """Only a 0 needs the proof; a real value is a value under either rule."""
    row = normalize_promop_row(dict(ROW, **{source: 3}))
    assert '_confirmed_zero_readings' not in row

    patient = build_patient_info_from_promop_row(dict(ROW, **{source: 3}))
    assert zero_is_confirmed_answer(patient, lab) is False


def test_a_record_column_is_evidence_but_an_inline_field_is_not():
    """`hemoglobin_level` names both a PROMOP record column and EXACT's field.

    On a PROMOP row it is a source, so CB's rule applies. On an inline payload
    the same name is the matcher field CB's retired seed wrote, where a 0 proves
    nothing — and that payload never passes through `normalize_promop_row`.
    """
    row = normalize_promop_row(dict(ROW, hemoglobin_level=0))
    assert row['_confirmed_zero_readings'] == ['hemoglobin_level']

    inline = _build_in_memory(dict(ROW, hemoglobin_level=0))
    assert zero_is_confirmed_answer(inline, 'hemoglobin_level') is False


def test_a_promop_edit_proves_the_zero_before_the_projection_catches_up():
    row = normalize_promop_row(dict(ROW, user_edited_fields=['anc_thousand_per_ul']))

    assert row['_confirmed_zero_readings'] == ['absolute_neutrophile_count']


def test_the_marker_survives_a_second_normalisation_pass():
    """`/normalize-promop-row/` may be replayed; the proof must not be lost.

    On the second pass the canonical key is still there but the row may already
    carry the internal alias instead, so recapturing would answer differently.
    """
    once = normalize_promop_row(dict(ROW, hemoglobin_g_dl=0))
    twice = normalize_promop_row(dict(once, hemoglobin_g_dl=None))

    assert twice['_confirmed_zero_readings'] == ['hemoglobin_level']


def test_an_inline_payload_honours_the_marker_it_was_given():
    patient = _build_in_memory(dict(ROW, hemoglobin_level=0,
                                    _confirmed_zero_readings=['hemoglobin_level']))

    assert zero_is_confirmed_answer(patient, 'hemoglobin_level') is True


@pytest.mark.parametrize('source, trial_min, minimum', [
    ('anc_thousand_per_ul', 'absolute_neutrophile_count_min', 1000),
    ('platelet_count_thousand_per_ul', 'platelet_count_min', 100000),
    ('hemoglobin_g_dl', 'hemoglobin_level_min', 9),
])
def test_a_promop_measurement_zero_fails_the_minimum_end_to_end(
        source, trial_min, minimum):
    """The path EXACT's service actually takes: row -> PatientInfo -> queryset."""
    trial = TrialFactory(disease='Multiple Myeloma', **{trial_min: minimum})
    patient = build_patient_info_from_promop_row(dict(ROW, **{source: 0}))

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    assert trial.id not in set(kept.values_list('id', flat=True))
    assert trial.matching_type(patient) == 'not_eligible'


def test_an_inline_payload_without_the_marker_keeps_the_legacy_reading():
    trial = TrialFactory(disease='Multiple Myeloma', hemoglobin_level_min=9)
    patient = _build_in_memory(dict(ROW, hemoglobin_level=0))

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    assert trial.id in set(kept.values_list('id', flat=True))


@pytest.mark.parametrize('source, lab', [
    ('anc_thousand_per_ul', 'absolute_neutrophile_count'),
    ('platelet_count_thousand_per_ul', 'platelet_count'),
    ('hemoglobin_g_dl', 'hemoglobin_level'),
])
@pytest.mark.parametrize('value', ['0.0', '0', '0.00', '-0'])
def test_a_decimal_string_zero_is_the_same_reading(source, lab, value):
    """The row is untyped JSON: PROMOP sends decimals as strings too.

    The adapter parses those strings a few lines later, so the proof must not
    depend on which spelling the wire used.
    """
    row = normalize_promop_row(dict(ROW, **{source: value}))

    assert row['_confirmed_zero_readings'] == [lab]


@pytest.mark.parametrize('value', ['', '  ', 'abc', 'nan', 'inf', True, []])
def test_a_value_that_is_not_a_reading_proves_nothing(value):
    row = normalize_promop_row(dict(ROW, hemoglobin_g_dl=value))

    assert '_confirmed_zero_readings' not in row


@pytest.mark.parametrize('edited', [[{}], 'anc_thousand_per_ul', {'a': 1}, 42])
def test_malformed_edit_metadata_does_not_break_normalisation(edited):
    """`user_edited_fields` is untyped JSON; a bad shape must not 500 the row.

    The source column still decides on its own, so the malformed half cannot
    suppress usable evidence either.
    """
    row = normalize_promop_row(dict(ROW, user_edited_fields=edited,
                                    hemoglobin_g_dl=0))

    assert row['_confirmed_zero_readings'] == ['hemoglobin_level']
