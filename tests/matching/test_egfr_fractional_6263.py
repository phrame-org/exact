"""Fractional stored eGFR agrees between the verdict and the search (#6263).

PROMOP stores eGFR as a decimal while the trial bounds are integer columns.
The per-trial matcher compares the published reading directly, so search must
apply the same inclusive bound comparison: for an IntegerField bound,
`trial_min <= value` needs floor(value) and `trial_max >= value` needs
ceil(value). Every read path must publish the same fractional answer.
"""
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest
from rest_framework.renderers import JSONRenderer

from exact_matching.matcher import UserToTrialAttrMatcher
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

DISEASE = 'multiple myeloma'
FIELD = 'estimated_glomerular_filtration_rate'
MIN_FIELD = 'estimated_glomerular_filtration_rate_min'
MAX_FIELD = 'estimated_glomerular_filtration_rate_max'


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


def _row(stored=None, **extra):
    row = {
        'disease': DISEASE,
        'gender': 'M',
        'patient_age': 20,
        'estimated_glomerular_filtration_rate': None,
        'egfr_ml_min_173m2': None,
        # A usable creatinine pair (CKD-EPI ~129.93 for age 20, male): the
        # fallback is deliberately far from the stored fractions below.
        'serum_creatinine_level': 0.8,
        'serum_creatinine_level_units': 'MG/DL',
        'serum_creatinine_mg_dl': 0.8,
    }
    if stored:
        row.update(stored)
    row.update(extra)
    return row


def _surface(row):
    return _Surface(_Record(**dict(row, person=SimpleNamespace(year_of_birth=2006))))


def _federated(row):
    normalized = normalize_promop_row(dict(row))
    return _build_in_memory(json.loads(JSONRenderer().render(normalized)), strict=True)


def _direct_normalized(row):
    return _build_in_memory(normalize_promop_row(dict(row)))


PATH_BUILDERS = (
    ('surface', _surface),
    ('promop_builder', lambda row: build_patient_info_from_promop_row(dict(row))),
    ('normalized_json_inline', _federated),
    ('normalized_direct_inline', _direct_normalized),
)
PATH_IDS = [name for name, _ in PATH_BUILDERS]


def _search_keeps(patient, trial):
    kept, _ = Trial.objects.filter(pk=trial.pk).filter_by_patient_info(patient)
    return kept.exists()


def _trial(bound_kind, bound):
    if bound_kind == 'min':
        return TrialFactory(disease=DISEASE, **{MIN_FIELD: bound})
    return TrialFactory(disease=DISEASE, **{MAX_FIELD: bound})


@pytest.mark.parametrize('path_name,builder', PATH_BUILDERS, ids=PATH_IDS)
@pytest.mark.parametrize('stored,bound_kind,bound,expected,status,kept', [
    # Regression matrix from #6263.
    ({'egfr_ml_min_173m2': Decimal('60.5')}, 'max', 60, Decimal('60.5'), 'not_matched', False),
    ({'egfr_ml_min_173m2': Decimal('60.5')}, 'min', 60, Decimal('60.5'), 'matched', True),
    ({'egfr_ml_min_173m2': Decimal('59.5')}, 'min', 60, Decimal('59.5'), 'not_matched', False),
    ({'egfr_ml_min_173m2': Decimal('59.5')}, 'max', 60, Decimal('59.5'), 'matched', True),
    # Exact integer equality stays inclusive on both sides.
    ({'egfr_ml_min_173m2': Decimal('60')}, 'min', 60, Decimal('60'), 'matched', True),
    ({'egfr_ml_min_173m2': Decimal('60')}, 'max', 60, Decimal('60'), 'matched', True),
    # A ceiling below the fractional reading still excludes it.
    ({'egfr_ml_min_173m2': Decimal('59.5')}, 'max', 59, Decimal('59.5'), 'not_matched', False),
    # A populated canonical zero is a confirmed reading (#509) and stays 0.
    ({'egfr_ml_min_173m2': 0}, 'min', 60, 0, 'not_matched', False),
    ({'egfr_ml_min_173m2': 0}, 'max', 60, 0, 'matched', True),
])
def test_fractional_egfr_matrix_agrees_across_paths_and_search(
        path_name, builder, stored, bound_kind, bound, expected, status, kept):
    row = _row(stored)
    patient = builder(row)
    assert patient.estimated_glomerular_filtration_rate == expected

    trial = _trial(bound_kind, bound)
    assert UserToTrialAttrMatcher(
        trial, patient,
    ).attr_match_status(FIELD) == status
    assert _search_keeps(patient, trial) is kept


@pytest.mark.parametrize('path_name,builder', PATH_BUILDERS, ids=PATH_IDS)
@pytest.mark.parametrize('bound_kind,bound,status,kept', [
    ('max', 60, 'matched', True),
    ('min', 60, 'not_matched', False),
])
def test_fractional_direct_answer_wins_over_canonical(
        path_name, builder, bound_kind, bound, status, kept):
    row = _row({
        'estimated_glomerular_filtration_rate': Decimal('50.5'),
        'egfr_ml_min_173m2': Decimal('70.5'),
    })
    patient = builder(row)
    assert patient.estimated_glomerular_filtration_rate == Decimal('50.5')

    trial = _trial(bound_kind, bound)
    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(FIELD) == status
    assert _search_keeps(patient, trial) is kept


@pytest.mark.parametrize('path_name,builder', PATH_BUILDERS, ids=PATH_IDS)
@pytest.mark.parametrize('bound_kind,bound,status,kept', [
    ('max', 60, 'not_matched', False),
    ('min', 60, 'matched', True),
])
def test_malformed_direct_falls_back_to_fractional_canonical(
        path_name, builder, bound_kind, bound, status, kept):
    row = _row({
        'estimated_glomerular_filtration_rate': 'not-a-number',
        'egfr_ml_min_173m2': Decimal('60.5'),
    })
    patient = builder(row)
    assert patient.estimated_glomerular_filtration_rate == Decimal('60.5')

    trial = _trial(bound_kind, bound)
    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(FIELD) == status
    assert _search_keeps(patient, trial) is kept


@pytest.mark.parametrize('path_name,builder', PATH_BUILDERS, ids=PATH_IDS)
@pytest.mark.parametrize('bound_kind,bound,status,kept', [
    ('min', 60, 'matched', True),
    ('max', 60, 'not_matched', False),
])
def test_conflicting_creatinine_pair_does_not_override_stored_fraction(
        path_name, builder, bound_kind, bound, status, kept):
    # Creatinine 3.0 implies an eGFR well below 60; the stored 60.5 is still
    # the published value on both the threshold and the conservative screen.
    row = _row({'egfr_ml_min_173m2': Decimal('60.5')}, **{
        'serum_creatinine_level': 3.0,
        'serum_creatinine_mg_dl': 3.0,
    })
    patient = builder(row)
    assert patient.estimated_glomerular_filtration_rate == Decimal('60.5')

    trial = _trial(bound_kind, bound)
    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(FIELD) == status
    assert _search_keeps(patient, trial) is kept


def test_malformed_stored_egfr_falls_back_to_fractional_creatinine_pair():
    row = _row({
        'estimated_glomerular_filtration_rate': 'bad',
        'egfr_ml_min_173m2': 'also-bad',
    })
    patient = _federated(row)
    assert patient.estimated_glomerular_filtration_rate > 120
    trial = _trial('min', 60)
    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(FIELD) == 'matched'
    assert _search_keeps(patient, trial)


@pytest.mark.parametrize('builder', [_surface, _federated], ids=['surface', 'normalized_json_inline'])
def test_fractional_egfr_json_and_trial_details_keep_precision(builder):
    row = _row({'egfr_ml_min_173m2': Decimal('60.5')})
    normalized = normalize_promop_row(dict(row))
    assert normalized['estimated_glomerular_filtration_rate'] == Decimal('60.5')
    wire = json.loads(JSONRenderer().render(normalized))
    assert wire['estimated_glomerular_filtration_rate'] == 60.5

    patient = builder(row)
    trial = _trial('min', 60)

    details = TrialAttributes(trial, patient_info=patient).get_user_details(subform_attrs={})
    assert details[MIN_FIELD]['uvalue'] == 60.5
    assert details[MIN_FIELD]['ufield'] == FIELD
    JSONRenderer().render(details)

    payload = TrialAttributes(trial, patient_info=patient).details()
    row_payload = payload['estimatedGlomerularFiltrationRateMin']
    assert row_payload['uvalue'] == 60.5
    # The trial-bound metadata remains integer-typed; only the lookup carries
    # the directional rounding, not the published patient reading.
    assert row_payload['utype'] == 'int'
    JSONRenderer().render(payload)
