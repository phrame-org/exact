"""cb#5540: three negated MM eligibility attributes.

The patient answers "free of <condition>?" (Yes by default); a trial that
excludes the condition sets the matching `_required` flag. Unlike the six
current-diagnosis questions from cb#5521 these are plain booleans, so matching
goes through the shared `bool_restriction` branch.
"""
import pytest

from trials.models import Trial
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
from tests.factories import TrialFactory

NEGATED_ATTRS = (
    ('no_stevens_johnson_status', 'no_stevens_johnson_required'),
    ('no_cns_involvement_status', 'no_cns_involvement_required'),
    ('no_untreated_spinal_cord_compression_status',
     'no_untreated_spinal_cord_compression_required'),
)


def _patient(**fields):
    return PatientInfo(disease='multiple myeloma', patient_age=60, **fields)


@pytest.mark.parametrize('patient_field,trial_field', NEGATED_ATTRS)
def test_patient_defaults_to_yes(patient_field, trial_field):
    assert getattr(_patient(), patient_field) is True


@pytest.mark.django_db
@pytest.mark.parametrize('patient_field,trial_field', NEGATED_ATTRS)
def test_trial_requires_absence(patient_field, trial_field):
    trial = TrialFactory(**{trial_field: True})

    assert UserToTrialAttrMatcher(
        trial, _patient()).attr_match_status(patient_field) == 'matched'
    assert UserToTrialAttrMatcher(
        trial, _patient(**{patient_field: False})).attr_match_status(patient_field) == 'not_matched'


@pytest.mark.django_db
@pytest.mark.parametrize('patient_field,trial_field', NEGATED_ATTRS)
def test_trial_without_the_requirement_does_not_gate(patient_field, trial_field):
    patient = _patient(**{patient_field: False})
    trial = TrialFactory(**{trial_field: None})

    assert UserToTrialAttrMatcher(
        trial, patient).attr_match_status(patient_field) == 'matched'


@pytest.mark.django_db
@pytest.mark.parametrize('patient_field,trial_field', NEGATED_ATTRS)
def test_eligible_search_enforces_the_new_exclusions(patient_field, trial_field):
    trial = TrialFactory(**{trial_field: True})

    excluded, _ = Trial.objects.filter_by_patient_info(
        _patient(**{patient_field: False}))
    assert trial not in excluded

    included, _ = Trial.objects.filter_by_patient_info(
        _patient(**{patient_field: True}))
    assert trial in included


@pytest.mark.django_db
def test_a_trial_that_asks_nothing_renders_no_criterion_row():
    """False on the trial flag means "no such restriction" in Trial Details."""
    from trials.services.trial_details.configs import (
        ATTR_FALSE_VALUE_IS_BLANK, ATTR_GROUP_MAPPING, ATTR_LABEL_MAPPING,
    )
    from trials.services.trial_details.trial_attributes import TrialAttributes

    assert 'noStevensJohnsonRequired' in ATTR_FALSE_VALUE_IS_BLANK
    assert 'noCnsInvolvementRequired' in ATTR_FALSE_VALUE_IS_BLANK
    assert 'noUntreatedSpinalCordCompressionRequired' in ATTR_FALSE_VALUE_IS_BLANK
    assert ATTR_GROUP_MAPPING['noStevensJohnsonRequired'] == 'disease'
    assert ATTR_LABEL_MAPPING['noStevensJohnsonRequired'] == (
        'No prior Stevens–Johnson syndrome')

    attributes = TrialAttributes(TrialFactory(), _patient())
    for field in (
        'noStevensJohnsonRequired', 'noCnsInvolvementRequired',
        'noUntreatedSpinalCordCompressionRequired',
    ):
        assert attributes.is_blank(field, False, None) is True
