"""Confirmed-zero readings for WBC, ALC and clonal plasma cells (cb#6045 / #509 / #786).

Samar's clinical ruling (2026-12-16): a confirmed zero is a meaningful reported
value for `white_blood_cell_count`, `absolute_lymphocyte_count` and
`clonal_plasma_cells`, compared against the existing authored trial thresholds.
An unconfirmed zero (the old CB seed or a value of uncertain origin) stays
Unknown and never excludes the patient.

EXACT holds no clinical record, so the host supplies the proof as the
`_confirmed_zero_readings` marker. On the PROMOP surface the package derives
that marker itself from a populated source column or a `user_edited_fields`
edit. The disease gate for ALC is trial-scoped (CLL-only), matching CB's
`_narrow_for_zero_readings`, and tolerant of case/whitespace in the trial
disease title.
"""
from types import SimpleNamespace

import pytest

from exact_matching.matcher import UserToTrialAttrMatcher
from exact_matching.patient_info.configs import USER_TO_TRIAL_ATTRS_MAPPING
from exact_matching.patient_info.patient_info_attributes import PatientInfoAttributes
from exact_matching.patient_record import PatientRecordSurface
from trials.models import Trial
from trials.services.patient_info.patient_info import PatientInfo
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


class _Record:
    """PROMOP-shaped record: every unset column reads as None."""

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return None


class _Surface(PatientRecordSurface):
    _meta = PatientInfo._meta


def _patient(field, disease, value=0, *, confirmed=False):
    # Always pass disease explicitly: omitting it leaves the PatientInfo model
    # default ('multiple myeloma'), which would silently make a blank-diagnosis
    # test exercise the wrong disease.
    payload = {'disease': disease, 'patient_age': 65, field: value}
    if confirmed:
        return _build_in_memory(payload, confirmed_zero_readings=[field])
    return _build_in_memory(payload)


def _search_keeps(patient, trial):
    kept, _ = Trial.objects.filter(pk=trial.pk).filter_by_patient_info(patient)
    return kept.exists()


def _attr_status(trial, patient, field):
    return UserToTrialAttrMatcher(trial, patient).attr_match_status(field)


def test_three_attributes_opt_in_without_changing_bounds():
    for field, min_col, max_col, normal, disease, sources in FIELDS:
        meta = USER_TO_TRIAL_ATTRS_MAPPING[field]
        assert meta['zero_is_a_reading'] is True
        assert meta['type'] == 'min_max_value'
        assert meta['attr'] == field
        # No new sane_range band was added; the clinical thresholds are untouched.
        assert 'sane_range' not in meta

    assert USER_TO_TRIAL_ATTRS_MAPPING['absolute_lymphocyte_count']['disease'] == 'CLL'
    assert 'disease' not in USER_TO_TRIAL_ATTRS_MAPPING['white_blood_cell_count']
    assert 'disease' not in USER_TO_TRIAL_ATTRS_MAPPING['clonal_plasma_cells']
    # Existing bands keep their values.
    assert USER_TO_TRIAL_ATTRS_MAPPING['absolute_neutrophile_count']['sane_range'] == (10, 200000)
    assert USER_TO_TRIAL_ATTRS_MAPPING['platelet_count']['sane_range'] == (10000, 2000000)
    assert USER_TO_TRIAL_ATTRS_MAPPING['hemoglobin_level']['sane_range'] == (2, 25)


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_confirmed_user_marker_zero_is_a_reading(
        field, min_col, max_col, normal, disease, sources):
    """The host marker carries CB's value-bound `user_confirmed_fields` proof."""
    patient = _patient(field, disease, confirmed=True)
    assert PatientInfoAttributes(patient).is_attr_blank(field) is False

    failing = TrialFactory(disease=disease, **{min_col: normal})
    passing = TrialFactory(disease=disease, **{min_col: 0})
    assert _attr_status(failing, patient, field) == 'not_matched'
    assert _attr_status(passing, patient, field) == 'matched'
    assert not _search_keeps(patient, failing)
    assert _search_keeps(patient, passing)


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_unconfirmed_zero_stays_unknown_and_never_excludes(
        field, min_col, max_col, normal, disease, sources):
    patient = _patient(field, disease)
    assert PatientInfoAttributes(patient).is_attr_blank(field) is True

    trial = TrialFactory(disease=disease, **{min_col: normal})
    assert _attr_status(trial, patient, field) == 'unknown'
    assert trial.matching_type(patient) == 'potential'
    assert _search_keeps(patient, trial)


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_inline_payload_marker_confirms_zero(
        field, min_col, max_col, normal, disease, sources):
    """The host marker survives camelCase on the inline payload builder."""
    patient = _build_in_memory({
        'disease': disease,
        'patient_age': 65,
        field: 0,
        '_confirmedZeroReadings': [field],
    })
    assert PatientInfoAttributes(patient).is_attr_blank(field) is False
    trial = TrialFactory(disease=disease, **{min_col: normal})
    assert _attr_status(trial, patient, field) == 'not_matched'
    assert not _search_keeps(patient, trial)


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_confirmed_zero_is_compared_against_min_max_and_no_bound(
        field, min_col, max_col, normal, disease, sources):
    patient = _patient(field, disease, confirmed=True)
    min_trial = TrialFactory(disease=disease, **{min_col: normal})
    max_zero = TrialFactory(disease=disease, **{max_col: 0})
    max_normal = TrialFactory(disease=disease, **{max_col: normal})
    unconstrained = TrialFactory(disease=disease)

    assert _attr_status(min_trial, patient, field) == 'not_matched'
    assert _attr_status(max_zero, patient, field) == 'matched'
    assert _attr_status(max_normal, patient, field) == 'matched'
    assert _attr_status(unconstrained, patient, field) == 'matched'

    assert not _search_keeps(patient, min_trial)
    assert _search_keeps(patient, max_zero)
    assert _search_keeps(patient, max_normal)
    assert _search_keeps(patient, unconstrained)


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_normal_values_keep_existing_bounds(
        field, min_col, max_col, normal, disease, sources):
    patient = _patient(field, disease, value=normal)
    below = TrialFactory(disease=disease, **{min_col: normal + 1})
    above = TrialFactory(disease=disease, **{max_col: normal - 1})
    in_band = TrialFactory(disease=disease, **{min_col: normal, max_col: normal})

    assert _attr_status(below, patient, field) == 'not_matched'
    assert _attr_status(above, patient, field) == 'not_matched'
    assert _attr_status(in_band, patient, field) == 'matched'
    assert not _search_keeps(patient, below)
    assert not _search_keeps(patient, above)
    assert _search_keeps(patient, in_band)


def test_confirmed_wbc_zero_still_honours_an_injected_sane_range(monkeypatch):
    """The orchestrator forwards sane_range unchanged for a confirmed zero."""
    monkeypatch.setitem(
        USER_TO_TRIAL_ATTRS_MAPPING['white_blood_cell_count'],
        'sane_range', (0, 1_000_000_000),
    )
    patient = _patient('white_blood_cell_count', 'multiple myeloma', confirmed=True)
    out_of_band = TrialFactory(
        disease='multiple myeloma', white_blood_cell_count_min=2_000_000_000)
    in_band = TrialFactory(
        disease='multiple myeloma', white_blood_cell_count_min=1_000_000_000)

    assert _attr_status(out_of_band, patient, 'white_blood_cell_count') == 'matched'
    assert _attr_status(in_band, patient, 'white_blood_cell_count') == 'not_matched'
    assert _search_keeps(patient, out_of_band)
    assert not _search_keeps(patient, in_band)


def test_confirmed_alc_zero_does_not_narrow_a_non_cll_trial():
    """A non-CLL trial is outside ALC's CLL-only disease gate."""
    patient = _patient(
        'absolute_lymphocyte_count', 'mantle cell lymphoma', confirmed=True)
    trial = TrialFactory(
        disease='mantle cell lymphoma', absolute_lymphocyte_count_min=5000)

    assert UserToTrialAttrMatcher(trial, patient).trial_match_status() != 'not_eligible'
    assert _search_keeps(patient, trial)


def test_promop_surface_alc_zero_does_not_narrow_a_non_cll_trial():
    surface = _Surface(_Record(
        disease='mantle cell lymphoma',
        alc_thousand_per_ul=0,
    ))
    trial = TrialFactory(
        disease='mantle cell lymphoma', absolute_lymphocyte_count_min=5000)

    assert UserToTrialAttrMatcher(trial, surface).trial_match_status() != 'not_eligible'
    assert _search_keeps(surface, trial)


@pytest.mark.parametrize('trial_disease', [
    'chronic lymphocytic leukemia',
    '  Chronic Lymphocytic Leukemia  ',
])
def test_confirmed_alc_zero_narrows_a_cll_trial_for_a_blank_diagnosis_patient(
        trial_disease):
    """The ALC zero gate is trial-scoped, even when the patient's diagnosis is blank."""
    patient = _patient('absolute_lymphocyte_count', None, confirmed=True)
    assert patient.disease is None
    failing = TrialFactory(
        disease=trial_disease, absolute_lymphocyte_count_min=5000)
    passing = TrialFactory(
        disease=trial_disease, absolute_lymphocyte_count_min=0)

    assert UserToTrialAttrMatcher(
        failing, patient).trial_match_status() == 'not_eligible'
    assert not _search_keeps(patient, failing)
    # Control: the trial is only excluded because the confirmed zero fails the
    # ALC floor, not because of a patient disease filter.
    assert UserToTrialAttrMatcher(
        passing, patient).trial_match_status() != 'not_eligible'
    assert _search_keeps(patient, passing)


def test_edited_nonzero_alc_keeps_the_existing_blank_diagnosis_behaviour():
    """The trial-scoped zero branch must not fire for an edited nonzero reading."""
    unedited = _patient(
        'absolute_lymphocyte_count', None, value=1000, confirmed=False)
    edited = _patient(
        'absolute_lymphocyte_count', None, value=1000, confirmed=True)
    trial = TrialFactory(
        disease='chronic lymphocytic leukemia',
        absolute_lymphocyte_count_min=5000)

    assert _search_keeps(unedited, trial)
    assert _search_keeps(edited, trial)
    assert _attr_status(trial, edited, 'absolute_lymphocyte_count') == (
        _attr_status(trial, unedited, 'absolute_lymphocyte_count'))


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_promop_surface_populated_source_zero_is_a_reading(
        field, min_col, max_col, normal, disease, sources):
    """Every mapped source column, including a direct WBC/ALC zero, is a reading."""
    failing = TrialFactory(disease=disease, **{min_col: normal})
    max_zero = TrialFactory(disease=disease, **{max_col: 0})
    for source in sources:
        surface = _Surface(_Record(disease=disease, **{source: 0}))
        assert field in surface._confirmed_zero_readings
        assert PatientInfoAttributes(surface).is_attr_blank(field) is False
        assert UserToTrialAttrMatcher(
            failing, surface).attr_match_status(field) == 'not_matched'
        assert UserToTrialAttrMatcher(
            max_zero, surface).attr_match_status(field) == 'matched'
        assert not _search_keeps(surface, failing)
        assert _search_keeps(surface, max_zero)


def test_canonical_nonzero_still_wins_over_a_direct_zero():
    surface = _Surface(_Record(
        disease='multiple myeloma',
        wbc_count_thousand_per_ul=7.5,
        white_blood_cell_count=0,
        alc_thousand_per_ul=5,
        absolute_lymphocyte_count=0,
    ))
    assert surface.white_blood_cell_count == 7500
    assert surface.absolute_lymphocyte_count == 5000


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_every_promop_source_name_proves_zero_on_edit_and_source(
        field, min_col, max_col, normal, disease, sources):
    for source in sources:
        edit_surface = _Surface(_Record(user_edited_fields=[source]))
        assert field in edit_surface._confirmed_zero_readings
        column_surface = _Surface(_Record(**{source: 0}))
        assert field in column_surface._confirmed_zero_readings


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_promop_surface_user_edited_field_confirms_zero(
        field, min_col, max_col, normal, disease, sources):
    surface = _Surface(_Record(
        disease=disease,
        user_edited_fields=[sources[0]],
        **{sources[0]: 0},
    ))
    assert field in surface._confirmed_zero_readings
    assert PatientInfoAttributes(surface).is_attr_blank(field) is False

    trial = TrialFactory(disease=disease, **{min_col: normal})
    assert UserToTrialAttrMatcher(trial, surface).attr_match_status(field) == 'not_matched'
    assert not _search_keeps(surface, trial)


@pytest.mark.parametrize('source, field', [
    ('wbc_count_thousand_per_ul', 'white_blood_cell_count'),
    ('white_blood_cell_count', 'white_blood_cell_count'),
    ('alc_thousand_per_ul', 'absolute_lymphocyte_count'),
    ('absolute_lymphocyte_count', 'absolute_lymphocyte_count'),
    ('clonal_plasma_cells', 'clonal_plasma_cells'),
])
def test_promop_surface_accepts_untyped_zero_spelling_but_not_bool(source, field):
    assert field in _Surface(_Record(**{source: '0.0'}))._confirmed_zero_readings
    assert field not in _Surface(_Record(**{source: False}))._confirmed_zero_readings


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_edited_boolean_source_is_not_a_zero_reading(
        field, min_col, max_col, normal, disease, sources):
    """Malformed boolean values never become numeric zeros, edit or not."""
    trial = TrialFactory(disease=disease, **{min_col: normal})
    for source in sources:
        for edited in (False, True):
            record = _Record(disease=disease, **{source: False})
            if edited:
                record.user_edited_fields = [source]
            surface = _Surface(record)
            assert field not in surface._confirmed_zero_readings
            assert PatientInfoAttributes(surface).is_attr_blank(field) is True
            assert _attr_status(trial, surface, field) == 'unknown'
            assert _search_keeps(surface, trial)



def test_a_confirmed_clonal_plasma_cell_zero_reaches_slim():
    """The derived SLiM consequence is CB parity, like haemoglobin/CRAB in #786."""
    payload = {
        'disease': 'multiple myeloma',
        'patient_age': 65,
        'clonal_plasma_cells': 0,
        'kappa_flc': 1,
        'lambda_flc': 1,
        'bone_lesions': '1',
    }
    unconfirmed = _build_in_memory(dict(payload))
    confirmed = _build_in_memory(
        dict(payload), confirmed_zero_readings=['clonal_plasma_cells'])

    assert PatientInfoAttributes(
        unconfirmed).meets_slim_s_sixty_percent is None
    assert PatientInfoAttributes(
        confirmed).meets_slim_s_sixty_percent is False
    assert unconfirmed.meets_slim is None
    assert confirmed.meets_slim is False


def test_measured_zero_survives_a_boolean_alias_with_an_edit_marker():
    surface = _Surface(_Record(
        disease='chronic lymphocytic leukemia',
        alc_thousand_per_ul=0,
        absolute_lymphocyte_count=False,
        user_edited_fields=['alc_thousand_per_ul'],
    ))
    assert 'absolute_lymphocyte_count' in surface._confirmed_zero_readings
    assert PatientInfoAttributes(
        surface).is_attr_blank('absolute_lymphocyte_count') is False
    trial = TrialFactory(
        disease='chronic lymphocytic leukemia',
        absolute_lymphocyte_count_min=5000)
    assert UserToTrialAttrMatcher(
        trial, surface).attr_match_status('absolute_lymphocyte_count') == 'not_matched'
    assert not _search_keeps(surface, trial)


@pytest.mark.parametrize('lab, canonical, direct, unit, trial_min', [
    ('hemoglobin_level', 'hemoglobin_g_dl', 'hemoglobin_level', 'G/DL', 9),
    ('platelet_count', 'platelet_count_thousand_per_ul', 'platelet_count', 'CELLS/UL', 100000),
])
def test_boolean_direct_alias_falls_back_to_the_canonical_zero(
        lab, canonical, direct, unit, trial_min):
    surface = _Surface(_Record(
        disease='multiple myeloma',
        **{canonical: 0, direct: False, f'{direct}_units': unit},
    ))
    assert PatientInfoAttributes(surface).is_attr_blank(lab) is False
    trial = TrialFactory(disease='multiple myeloma', **{f'{lab}_min': trial_min})
    assert UserToTrialAttrMatcher(trial, surface).attr_match_status(lab) == 'not_matched'
    assert not _search_keeps(surface, trial)


def test_record_surface_does_not_require_optional_direct_alias_attributes():
    surface = _Surface(SimpleNamespace(
        wbc_count_thousand_per_ul=7.5,
        alc_thousand_per_ul=5,
    ))
    assert surface.white_blood_cell_count == 7500
    assert surface.absolute_lymphocyte_count == 5000


def test_boolean_direct_alias_uses_canonical_unit():
    surface = _Surface(_Record(
        disease='multiple myeloma',
        hemoglobin_level=False,
        hemoglobin_level_units='G/L',
        hemoglobin_g_dl=12,
    ))
    assert surface.hemoglobin_level == 12
    assert surface.hemoglobin_level_units == 'g/dL'
    trial = TrialFactory(disease='multiple myeloma', hemoglobin_level_min=9)
    assert UserToTrialAttrMatcher(trial, surface).attr_match_status('hemoglobin_level') == 'matched'
    assert _search_keeps(surface, trial)


def test_anc_surface_preserves_a_direct_zero_beside_a_boolean_canonical():
    surface = _Surface(_Record(
        disease='multiple myeloma',
        anc_thousand_per_ul=False,
        absolute_neutrophile_count=0,
    ))
    assert 'absolute_neutrophile_count' in surface._confirmed_zero_readings
    assert surface.absolute_neutrophile_count == 0
    assert PatientInfoAttributes(surface).is_attr_blank('absolute_neutrophile_count') is False
    trial = TrialFactory(
        disease='multiple myeloma', absolute_neutrophile_count_min=1000)
    assert UserToTrialAttrMatcher(
        trial, surface).attr_match_status('absolute_neutrophile_count') == 'not_matched'
    assert not _search_keeps(surface, trial)


def test_boolean_direct_alias_with_canonical_zero_matches_both_surfaces():
    from trials.services.patient_info.promop_adapter import build_patient_info_from_promop_row

    row = {
        'disease': 'multiple myeloma',
        'patient_age': 65,
        'hemoglobin_g_dl': 0,
        'hemoglobin_level': False,
        'hemoglobin_level_units': 'G/L',
        'user_edited_fields': ['hemoglobin_g_dl'],
    }
    trial = TrialFactory(disease='multiple myeloma', hemoglobin_level_min=9)
    patients = (
        _Surface(_Record(**row)),
        build_patient_info_from_promop_row(dict(row)),
    )
    for patient in patients:
        assert 'hemoglobin_level' in patient._confirmed_zero_readings
        assert PatientInfoAttributes(patient).is_attr_blank('hemoglobin_level') is False
        assert UserToTrialAttrMatcher(
            trial, patient).attr_match_status('hemoglobin_level') == 'not_matched'
        assert not _search_keeps(patient, trial)


@pytest.mark.parametrize('field, min_col, max_col, normal, disease, sources',
                         FIELDS, ids=FIELD_IDS)
def test_string_zero_sources_are_numeric_readings_on_surface(
        field, min_col, max_col, normal, disease, sources):
    failing = TrialFactory(disease=disease, **{min_col: normal})
    for source in sources:
        surface = _Surface(_Record(disease=disease, **{source: '0.0'}))
        assert surface._confirmed_zero_readings
        assert getattr(surface, field) == 0
        assert PatientInfoAttributes(surface).is_attr_blank(field) is False
        assert UserToTrialAttrMatcher(
            failing, surface).attr_match_status(field) == 'not_matched'
        assert not _search_keeps(surface, failing)


def test_platelet_surface_string_zero_fallback_beside_boolean_direct():
    surface = _Surface(_Record(
        disease='multiple myeloma',
        platelet_count=False,
        platelet_count_thousand_per_ul='0.0',
    ))
    assert surface.platelet_count == 0
    assert PatientInfoAttributes(surface).is_attr_blank('platelet_count') is False
    trial = TrialFactory(disease='multiple myeloma', platelet_count_min=100000)
    assert UserToTrialAttrMatcher(
        trial, surface).attr_match_status('platelet_count') == 'not_matched'
    assert not _search_keeps(surface, trial)


def test_host_boolean_numeric_value_is_unknown_before_unit_conversion():
    patient = PatientInfo(
        disease='multiple myeloma',
        patient_age=65,
        white_blood_cell_count=False,
        white_blood_cell_count_units='CELLS/UL',
    )
    patient._confirmed_zero_readings = frozenset({'white_blood_cell_count'})
    assert PatientInfoAttributes(patient).get_value('white_blood_cell_count') is None
    assert PatientInfoAttributes(patient).is_attr_blank('white_blood_cell_count') is True
    trial = TrialFactory(
        disease='multiple myeloma', white_blood_cell_count_min=7000)
    assert UserToTrialAttrMatcher(
        trial, patient).attr_match_status('white_blood_cell_count') == 'unknown'
    assert _search_keeps(patient, trial)


def test_hemoglobin_and_flipi_string_zeros_are_numeric_on_surface():
    hemoglobin = _Surface(_Record(
        disease='multiple myeloma', hemoglobin_g_dl='0.0'))
    assert 'hemoglobin_level' in hemoglobin._confirmed_zero_readings
    assert hemoglobin.hemoglobin_level == 0
    assert PatientInfoAttributes(hemoglobin).is_attr_blank('hemoglobin_level') is False
    hgb_trial = TrialFactory(disease='multiple myeloma', hemoglobin_level_min=9)
    assert UserToTrialAttrMatcher(
        hgb_trial, hemoglobin).attr_match_status('hemoglobin_level') == 'not_matched'
    assert not _search_keeps(hemoglobin, hgb_trial)

    flipi = _Surface(_Record(
        disease='follicular lymphoma', flipi_score='0.0'))
    assert 'flipi_score' in flipi._confirmed_zero_readings
    assert flipi.flipi_score == 0
    assert PatientInfoAttributes(flipi).is_attr_blank('flipi_score') is False
    flipi_trial = TrialFactory(
        disease='follicular lymphoma', flipi_score_min=2)
    assert UserToTrialAttrMatcher(
        flipi_trial, flipi).attr_match_status('flipi_score') == 'not_matched'
    assert not _search_keeps(flipi, flipi_trial)


def test_biopsy_grade_boolean_is_rejected_before_int_cast():
    patient = PatientInfo(
        disease='breast cancer', patient_age=50, biopsy_grade=True)
    assert PatientInfoAttributes(patient).get_value('biopsy_grade') is None


def test_unrepresentable_string_fallback_is_unknown_and_keeps_direct_value():
    surface = _Surface(_Record(
        disease='multiple myeloma',
        platelet_count=110000,
        platelet_count_units='CELLS/UL',
        platelet_count_thousand_per_ul='1e999999',
    ))
    assert surface.platelet_count == 110000
    trial = TrialFactory(disease='multiple myeloma', platelet_count_min=100000)
    assert UserToTrialAttrMatcher(
        trial, surface).attr_match_status('platelet_count') == 'matched'
    assert _search_keeps(surface, trial)

    malformed = _Surface(_Record(
        disease='multiple myeloma',
        wbc_count_thousand_per_ul='1e999999',
    ))
    assert malformed.white_blood_cell_count is None
    wbc_trial = TrialFactory(
        disease='multiple myeloma', white_blood_cell_count_min=7000)
    assert UserToTrialAttrMatcher(
        wbc_trial, malformed).attr_match_status('white_blood_cell_count') == 'unknown'
    assert _search_keeps(malformed, wbc_trial)
