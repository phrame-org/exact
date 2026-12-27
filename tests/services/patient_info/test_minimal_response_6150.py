"""cancerbot#6150: Minimal Response (MR) is a conventional, non-refractory response.

The closed-domain outcome reaches both eligibility paths (matcher verdict and
search), and an MR line — in any line slot, after responsive earlier lines —
must neither satisfy `refractory_required` nor exclude `not_refractory_required`.
"""
import pytest

from trials.models import Trial
from trials.services.patient_info.normalize import normalize_patient_info
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
from tests.factories import TrialFactory


MR_CASES = [
    (
        'first_line',
        {
            'prior_therapy': 'One line',
            'first_line_outcome': 'MR',
        },
    ),
    (
        'second_line',
        {
            'prior_therapy': 'Two lines',
            'first_line_outcome': 'CR',
            'second_line_outcome': 'MR',
        },
    ),
    (
        'later_line',
        {
            'prior_therapy': 'More than two lines of therapy',
            'first_line_outcome': 'CR',
            'second_line_outcome': 'PR',
            'later_outcome': 'MR',
        },
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize('label, answers', MR_CASES, ids=[case[0] for case in MR_CASES])
def test_mr_outcome_matches_refractory_paths(label, answers):
    patient = PatientInfo(disease='multiple myeloma', **answers)
    normalize_patient_info(patient)
    assert patient.treatment_refractory_status == 'notRefractory'

    refractory_trial = TrialFactory(
        disease='multiple myeloma', refractory_required=True,
    )
    not_refractory_trial = TrialFactory(
        disease='multiple myeloma', not_refractory_required=True,
    )

    assert UserToTrialAttrMatcher(
        refractory_trial, patient,
    ).attr_match_status('treatment_refractory_status') == 'not_matched'
    assert UserToTrialAttrMatcher(
        not_refractory_trial, patient,
    ).attr_match_status('treatment_refractory_status') == 'matched'

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    kept_ids = set(kept.values_list('id', flat=True))
    assert refractory_trial.id not in kept_ids
    assert not_refractory_trial.id in kept_ids
