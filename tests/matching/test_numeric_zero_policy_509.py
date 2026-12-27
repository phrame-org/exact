"""Explicit per-field numeric-zero policy for #509.

#809 already covered WBC, ALC, clonal plasma cells and the blood-count guard
(ANC, platelets, haemoglobin). The remaining #509 fields use the same
confirmed-zero contract: eGFR, creatinine clearance and total/direct bilirubin
opt in with `zero_is_a_reading`, so a host-confirmed 0 is a real reading while an
unconfirmed/legacy 0 stays Unknown. Every other numeric field keeps the legacy
"0 means not entered" rule, including fields with a ULN calculator whose zero is
not opted in. `get_uln_value` no longer drops a confirmed-zero ratio of 0.
"""
import json

import pytest
from rest_framework.renderers import JSONRenderer

from exact_matching.matcher import UserToTrialAttrMatcher
from exact_matching.patient_info.configs import USER_TO_TRIAL_ATTRS_MAPPING
from exact_matching.patient_info.patient_info_attributes import PatientInfoAttributes
from exact_matching.patient_info.zero_readings import (
    PROMOP_ZERO_SOURCES,
    zero_is_confirmed_answer,
)
from exact_matching.patient_record import PatientRecordSurface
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


EXPECTED_ZERO_READING_FIELDS = frozenset({
    # cb#5986/#6045 / EXACT #786/#809
    'absolute_neutrophile_count',
    'platelet_count',
    'hemoglobin_level',
    'white_blood_cell_count',
    'absolute_lymphocyte_count',
    'clonal_plasma_cells',
    # #3124
    'flipi_score',
    # #509
    'creatinine_clearance_rate',
    'estimated_glomerular_filtration_rate',
    'serum_bilirubin_level_total',
    'serum_bilirubin_level_direct',
})

#: field, absolute-min column, absolute-max column, normal value, PROMOP sources
NEW_FIELDS = (
    ('creatinine_clearance_rate', 'creatinine_clearance_rate_min',
     'creatinine_clearance_rate_max', 60,
     ('creatinine_clearance_ml_min', 'creatinine_clearance_rate')),
    ('estimated_glomerular_filtration_rate',
     'estimated_glomerular_filtration_rate_min',
     'estimated_glomerular_filtration_rate_max', 60,
     ('egfr_ml_min_173m2', 'estimated_glomerular_filtration_rate')),
    ('serum_bilirubin_level_total', 'serum_bilirubin_total_level_abs_min',
     'serum_bilirubin_total_level_abs_max', 0.5,
     ('bilirubin_total_mg_dl', 'serum_bilirubin_level_total')),
    ('serum_bilirubin_level_direct', 'serum_bilirubin_direct_level_abs_min',
     'serum_bilirubin_direct_level_abs_max', 0.5,
     ('serum_bilirubin_level_direct',)),
)
FIELD_IDS = [row[0] for row in NEW_FIELDS]

DISEASE = 'multiple myeloma'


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


def _row(field, value=0, **extra):
    return {'disease': DISEASE, 'patient_age': 65, field: value, **extra}


def _patient(field, value=0, *, confirmed=False, **extra):
    payload = _row(field, value, **extra)
    if confirmed:
        return _build_in_memory(payload, confirmed_zero_readings=[field])
    return _build_in_memory(payload)


def _search_keeps(patient, trial):
    kept, _ = Trial.objects.filter(pk=trial.pk).filter_by_patient_info(patient)
    return kept.exists()


def _attr_status(trial, patient, field):
    return UserToTrialAttrMatcher(trial, patient).attr_match_status(field)


def test_zero_reading_opt_in_is_explicit_and_scoped():
    configured = {
        name for name, meta in USER_TO_TRIAL_ATTRS_MAPPING.items()
        if meta.get('zero_is_a_reading') is True
    }
    assert configured == EXPECTED_ZERO_READING_FIELDS
    # Every opt-in field has a named PROMOP proof source, and nothing else does.
    assert set(PROMOP_ZERO_SOURCES) == EXPECTED_ZERO_READING_FIELDS


@pytest.mark.parametrize('field, min_col, max_col, normal, sources',
                         NEW_FIELDS, ids=FIELD_IDS)
def test_confirmed_marker_zero_is_a_reading_on_matcher_and_queryset(
        field, min_col, max_col, normal, sources):
    patient = _patient(field, confirmed=True)
    assert PatientInfoAttributes(patient).is_attr_blank(field) is False

    failing = TrialFactory(disease=DISEASE, **{min_col: normal})
    passing = TrialFactory(disease=DISEASE, **{max_col: normal})
    assert _attr_status(failing, patient, field) == 'not_matched'
    assert _attr_status(passing, patient, field) == 'matched'
    assert not _search_keeps(patient, failing)
    assert _search_keeps(patient, passing)


@pytest.mark.parametrize('field, min_col, max_col, normal, sources',
                         NEW_FIELDS, ids=FIELD_IDS)
def test_unconfirmed_zero_stays_unknown_and_never_excludes(
        field, min_col, max_col, normal, sources):
    patient = _patient(field)
    assert PatientInfoAttributes(patient).is_attr_blank(field) is True

    trial = TrialFactory(disease=DISEASE, **{min_col: normal})
    assert _attr_status(trial, patient, field) == 'unknown'
    assert trial.matching_type(patient) == 'potential'
    assert _search_keeps(patient, trial)


@pytest.mark.parametrize('field, min_col, max_col, normal, sources',
                         NEW_FIELDS, ids=FIELD_IDS)
def test_promop_row_source_zero_confirms_the_reading(
        field, min_col, max_col, normal, sources):
    for source in sources:
        for value in (0, '0.0'):
            row = normalize_promop_row(_row(source, value))
            assert row['_confirmed_zero_readings'] == [field]

            patient = build_patient_info_from_promop_row(_row(source, value))
            assert zero_is_confirmed_answer(patient, field) is True
            assert PatientInfoAttributes(patient).is_attr_blank(field) is False
            trial = TrialFactory(disease=DISEASE, **{min_col: normal})
            assert _attr_status(trial, patient, field) == 'not_matched'
            assert not _search_keeps(patient, trial)


@pytest.mark.parametrize('field, min_col, max_col, normal, sources',
                         NEW_FIELDS, ids=FIELD_IDS)
def test_promop_surface_source_zero_and_string_zero_are_readings(
        field, min_col, max_col, normal, sources):
    for source in sources:
        for value in (0, '0.0'):
            surface = _Surface(_Record(disease=DISEASE, **{source: value}))
            assert field in surface._confirmed_zero_readings
            assert getattr(surface, field) == 0
            assert PatientInfoAttributes(surface).is_attr_blank(field) is False
            trial = TrialFactory(disease=DISEASE, **{min_col: normal})
            assert _attr_status(trial, surface, field) == 'not_matched'
            assert not _search_keeps(surface, trial)


@pytest.mark.parametrize('field, uln_min_col, uln_max_col', [
    ('serum_bilirubin_level_total',
     'serum_bilirubin_total_level_uln_min',
     'serum_bilirubin_total_level_uln_max'),
    ('serum_bilirubin_level_direct',
     'serum_bilirubin_direct_level_uln_min',
     'serum_bilirubin_direct_level_uln_max'),
])
def test_bilirubin_zero_uln_ratio_is_zero_not_dropped(
        field, uln_min_col, uln_max_col):
    extra = {'ethnicity': 'caucasian_or_european', 'gender': 'M'}
    confirmed = _patient(field, confirmed=True, **extra)
    unconfirmed = _patient(field, **extra)

    confirmed_attrs = PatientInfoAttributes(confirmed)
    assert confirmed_attrs.get_uln_value(field) == pytest.approx(0.0)
    assert PatientInfoAttributes(unconfirmed).get_uln_value(field) is None

    failing_min = TrialFactory(disease=DISEASE, **{uln_min_col: 1.0})
    passing_max = TrialFactory(disease=DISEASE, **{uln_max_col: 2.0})

    assert _attr_status(failing_min, confirmed, field) == 'not_matched'
    assert _attr_status(passing_max, confirmed, field) == 'matched'
    assert not _search_keeps(confirmed, failing_min)
    assert _search_keeps(confirmed, passing_max)

    # Legacy/unconfirmed zero remains Unknown in both paths.
    assert _attr_status(failing_min, unconfirmed, field) == 'unknown'
    assert _search_keeps(unconfirmed, failing_min)


@pytest.mark.parametrize('field', [
    'serum_creatinine_level',
    'liver_enzyme_levels_ast',
])
def test_uln_fields_not_opted_in_keep_zero_blank_even_with_marker(field):
    patient = _build_in_memory(
        {'disease': DISEASE, 'patient_age': 65, 'gender': 'M',
         'ethnicity': 'caucasian_or_european', field: 0},
        confirmed_zero_readings=[field],
    )
    attrs = PatientInfoAttributes(patient)
    assert attrs.is_attr_blank(field) is True
    assert attrs.get_uln_value(field) is None


@pytest.mark.parametrize('raw, expected', [
    ('80', 80 / 38),
    ('0.0', None),
    ('8__0', None),
    ('1_0', None),
])
def test_surface_numeric_string_liver_enzyme_uln(raw, expected):
    """Numeric strings keep float() syntax, but zero still follows AST's policy."""
    surface = _Surface(_Record(
        disease=DISEASE, patient_age=65, ethnicity='asian', gender='M',
        liver_enzyme_levels_ast=raw,
    ))
    uln = PatientInfoAttributes(surface).get_uln_value('liver_enzyme_levels_ast')
    if expected is None:
        assert uln is None
    else:
        assert uln == pytest.approx(expected)

    if raw == '80':
        trial = TrialFactory(disease=DISEASE, liver_enzyme_level_ast_uln_max=1.5)
        assert _attr_status(trial, surface, 'liver_enzyme_levels_ast') == 'not_matched'
        assert not _search_keeps(surface, trial)
        abs_trial = TrialFactory(
            disease=DISEASE, liver_enzyme_level_ast_abs_max=40)
        assert _attr_status(
            abs_trial, surface, 'liver_enzyme_levels_ast') == 'not_matched'
        assert not _search_keeps(surface, abs_trial)


def test_surface_string_zero_liver_enzyme_stays_blank_and_unknown():
    surface = _Surface(_Record(
        disease=DISEASE, patient_age=65, ethnicity='asian', gender='M',
        liver_enzyme_levels_ast='0.0',
    ))
    assert PatientInfoAttributes(surface).is_attr_blank(
        'liver_enzyme_levels_ast') is True
    trial = TrialFactory(disease=DISEASE, liver_enzyme_level_ast_abs_max=40)
    assert _attr_status(trial, surface, 'liver_enzyme_levels_ast') == 'unknown'
    assert _search_keeps(surface, trial)


def test_strict_inline_underscore_numeric_string_is_refused():
    from trials.services.patient_info.resolve import MalformedPatientValue
    with pytest.raises(MalformedPatientValue):
        _build_in_memory(
            _row('creatinine_clearance_rate', '8_0'), strict=True)


def test_surface_egfr_ignores_malformed_creatinine_string():
    record = _Record(
        disease=DISEASE, patient_age=65, gender='M',
        serum_creatinine_level='1_2',
        serum_creatinine_level_units='MG/DL',
    )
    surface = _Surface(record)
    assert surface.serum_creatinine_level is None
    assert surface.estimated_glomerular_filtration_rate is None


def test_surface_prefers_canonical_ldh_over_malformed_mirror():
    surface = _Surface(_Record(
        disease=DISEASE, patient_age=65,
        ldh_u_l=300, lactate_dehydrogenase_level='3_00',
    ))
    assert surface.lactate_dehydrogenase_level == 300
    assert PatientInfoAttributes(surface).get_value(
        'lactate_dehydrogenase_level') == 300


def test_blank_direct_lab_falls_back_to_canonical_on_both_paths():
    record = _Record(
        disease=DISEASE, patient_age=65,
        liver_enzyme_levels_ast='', ast_u_l=80,
    )
    surface = _Surface(record)
    assert surface.liver_enzyme_levels_ast == 80
    row = {
        'disease': DISEASE, 'patient_age': 65,
        'liver_enzyme_levels_ast': '', 'ast_u_l': 80,
    }
    patient = build_patient_info_from_promop_row(dict(row))
    assert patient.liver_enzyme_levels_ast == pytest.approx(80)


def test_malformed_direct_lab_without_canonical_stays_unknown_on_both_paths():
    record = _Record(disease=DISEASE, creatinine_clearance_rate='8_0')
    surface = _Surface(record)
    assert surface.creatinine_clearance_rate is None
    row = {'disease': DISEASE, 'patient_age': 65,
           'creatinine_clearance_rate': '8_0'}
    normalized = normalize_promop_row(dict(row))
    assert normalized['creatinine_clearance_rate'] is None
    # The normalized row must remain valid for the strict inline round trip.
    strict = _build_in_memory(json.loads(JSONRenderer().render(normalized)), strict=True)
    assert PatientInfoAttributes(strict).is_attr_blank(
        'creatinine_clearance_rate') is True
    patient = build_patient_info_from_promop_row(dict(row))
    assert PatientInfoAttributes(surface).is_attr_blank(
        'creatinine_clearance_rate') is True
    assert PatientInfoAttributes(patient).is_attr_blank(
        'creatinine_clearance_rate') is True
    trial = TrialFactory(disease=DISEASE, creatinine_clearance_rate_min=60)
    assert _attr_status(trial, surface, 'creatinine_clearance_rate') == 'unknown'
    assert _attr_status(trial, patient, 'creatinine_clearance_rate') == 'unknown'
    assert _search_keeps(surface, trial)
    assert _search_keeps(patient, trial)


@pytest.mark.parametrize('field, uln_min_col, uln_max_col', [
    ('serum_bilirubin_level_total',
     'serum_bilirubin_total_level_uln_min',
     'serum_bilirubin_total_level_uln_max'),
    ('serum_bilirubin_level_direct',
     'serum_bilirubin_direct_level_uln_min',
     'serum_bilirubin_direct_level_uln_max'),
])
def test_bilirubin_confirmed_zero_without_ethnicity_has_zero_uln_ratio(
        field, uln_min_col, uln_max_col):
    """Zero over any positive ULN norm is 0 even when ethnicity is unset."""
    patient = _patient(field, confirmed=True)
    assert PatientInfoAttributes(patient).get_uln_value(field) == pytest.approx(0.0)

    failing_min = TrialFactory(disease=DISEASE, **{uln_min_col: 1.0})
    passing_max = TrialFactory(disease=DISEASE, **{uln_max_col: 2.0})
    assert _attr_status(failing_min, patient, field) == 'not_matched'
    assert _attr_status(passing_max, patient, field) == 'matched'
    assert not _search_keeps(patient, failing_min)
    assert _search_keeps(patient, passing_max)


def test_underscore_malformed_zero_source_does_not_confirm_reading():
    row = normalize_promop_row(_row('hemoglobin_g_dl', '0_0'))
    assert '_confirmed_zero_readings' not in row
    assert row.get('hemoglobin_level') is None


@pytest.mark.parametrize('bad_direct', [False, 'bad', '0__9'])
@pytest.mark.parametrize('field, min_col, direct, source, normal, extra', [
    ('creatinine_clearance_rate', 'creatinine_clearance_rate_min',
     'creatinine_clearance_rate', 'creatinine_clearance_ml_min', 60, {}),
    ('estimated_glomerular_filtration_rate',
     'estimated_glomerular_filtration_rate_min',
     'estimated_glomerular_filtration_rate', 'egfr_ml_min_173m2', 60, {}),
    ('serum_bilirubin_level_total', 'serum_bilirubin_total_level_abs_min',
     'serum_bilirubin_level_total', 'bilirubin_total_mg_dl', 0.5,
     {'serum_bilirubin_level_total_units': False}),
])
def test_canonical_zero_beside_unusable_direct_alias(
        bad_direct, field, min_col, direct, source, normal, extra):
    record_fields = {source: 0, direct: bad_direct, **extra}
    surface = _Surface(_Record(disease=DISEASE, **record_fields))
    assert field in surface._confirmed_zero_readings
    assert getattr(surface, field) == 0
    assert PatientInfoAttributes(surface).is_attr_blank(field) is False
    trial = TrialFactory(disease=DISEASE, **{min_col: normal})
    assert _attr_status(trial, surface, field) == 'not_matched'
    assert not _search_keeps(surface, trial)

    row = {**record_fields, 'disease': DISEASE, 'patient_age': 65}
    normalized = normalize_promop_row(dict(row))
    assert normalized[field] == 0
    patient = build_patient_info_from_promop_row(dict(row))
    assert zero_is_confirmed_answer(patient, field) is True
    assert PatientInfoAttributes(patient).is_attr_blank(field) is False
    assert _attr_status(trial, patient, field) == 'not_matched'
    assert not _search_keeps(patient, trial)


@pytest.mark.parametrize('bad_canonical', [
    float('nan'), float('inf'), '1e1000000', [], {'bad': 2},
])
def test_nonfinite_or_non_reading_canonical_does_not_break_clearance(bad_canonical):
    record_fields = {
        'creatinine_clearance_rate': False,
        'creatinine_clearance_ml_min': bad_canonical,
    }
    surface = _Surface(_Record(disease=DISEASE, **record_fields))
    assert surface.creatinine_clearance_rate is None
    assert PatientInfoAttributes(surface).is_attr_blank(
        'creatinine_clearance_rate') is True

    patient = build_patient_info_from_promop_row(
        {**record_fields, 'disease': DISEASE, 'patient_age': 65})
    assert PatientInfoAttributes(patient).is_attr_blank(
        'creatinine_clearance_rate') is True

    trial = TrialFactory(disease=DISEASE, creatinine_clearance_rate_min=60)
    assert _attr_status(trial, surface, 'creatinine_clearance_rate') == 'unknown'
    assert _search_keeps(surface, trial)
    assert _attr_status(trial, patient, 'creatinine_clearance_rate') == 'unknown'
    assert _search_keeps(patient, trial)


def test_trial_details_renders_confirmed_zero_bilirubin_uln_ratio():
    extra = {'ethnicity': 'caucasian_or_european', 'gender': 'M'}
    confirmed = _patient('serum_bilirubin_level_total', confirmed=True, **extra)
    unconfirmed = _patient('serum_bilirubin_level_total', **extra)

    confirmed_row = TrialAttributes(
        TrialFactory(disease=DISEASE), patient_info=confirmed,
    ).get_user_details(subform_attrs={})['serum_bilirubin_total_level_uln_min']
    blank_row = TrialAttributes(
        TrialFactory(disease=DISEASE), patient_info=unconfirmed,
    ).get_user_details(subform_attrs={})['serum_bilirubin_total_level_uln_min']

    assert confirmed_row['uvalue'] == 0.0
    assert blank_row['uvalue'] is None


def test_confirmed_creatinine_clearance_zero_reaches_crab_and_progression():
    payload = {'disease': DISEASE, 'patient_age': 65,
               'creatinine_clearance_rate': 0}
    unconfirmed = _build_in_memory(dict(payload))
    confirmed = _build_in_memory(
        dict(payload), confirmed_zero_readings=['creatinine_clearance_rate'])

    assert PatientInfoAttributes(
        unconfirmed).meets_crab_r_renal_insufficiency is None
    assert PatientInfoAttributes(
        confirmed).meets_crab_r_renal_insufficiency is True
    assert unconfirmed.meets_crab is None and unconfirmed.progression is None
    assert confirmed.meets_crab is True and confirmed.progression == 'active'


def test_confirmed_egfr_zero_is_an_explicit_criterion_and_known_renal_failure():
    patient = _build_in_memory(
        {'disease': DISEASE, 'patient_age': 65,
         'estimated_glomerular_filtration_rate': 0},
        confirmed_zero_readings=['estimated_glomerular_filtration_rate'],
    )
    attrs = PatientInfoAttributes(patient)
    assert attrs.is_attr_blank('estimated_glomerular_filtration_rate') is False
    assert attrs.renal_adequacy_status is False
    assert attrs.renal_adequacy_has_inputs is True
    assert 'egfr_gte_30' not in attrs.renal_adequacy_criteria_all_unknown_codes

    trial = TrialFactory(
        disease=DISEASE, estimated_glomerular_filtration_rate_min=30)
    assert _attr_status(trial, patient, 'estimated_glomerular_filtration_rate') == 'not_matched'
    assert not _search_keeps(patient, trial)


def test_bilirubin_zero_is_not_derived_into_hepatic_inadequacy():
    """cb#6155 made adequacy investigator-assessed; labs must not set it."""
    payload = {'disease': DISEASE, 'patient_age': 65,
               'ethnicity': 'caucasian_or_european', 'gender': 'M',
               'serum_bilirubin_level_total': 0}
    for patient in (
        _build_in_memory(dict(payload)),
        _build_in_memory(
            dict(payload), confirmed_zero_readings=['serum_bilirubin_level_total']),
    ):
        assert patient.hepatic_adequacy_status is None
        assert PatientInfoAttributes(
            patient).is_attr_blank('hepatic_adequacy_status') is True
        trial = TrialFactory(disease=DISEASE, hepatic_adequacy_required=True)
        assert _attr_status(
            trial, patient, 'hepatic_adequacy_status') == 'unknown'


@pytest.mark.parametrize('field', [
    'red_blood_cell_count',
    'serum_creatinine_level',
    'liver_enzyme_levels_ast',
])
def test_unflagged_numeric_zero_stays_blank_even_with_marker(field):
    patient = _build_in_memory(
        _row(field, 0), confirmed_zero_readings=[field])
    assert PatientInfoAttributes(patient).is_attr_blank(field) is True
