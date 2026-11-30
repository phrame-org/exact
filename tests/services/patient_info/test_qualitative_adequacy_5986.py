"""Qualitative hepatic/haematological adequacy (cb#5986): both matching paths.

The answers are patient facts (Yes/No/Unknown), never lab-derived. Every state
is driven through the per-trial verdict (`attr_match_status`) and through the
search filter (`filter_by_patient_info`), for each patient/trial field pair.

Expected matrix for a trial that requires adequacy:

| answer  | verdict   | search |
|---------|-----------|--------|
| Yes     | matched   | keeps  |
| No      | unknown   | keeps  |
| Unknown | unknown   | keeps  |

A trial whose requirement is `False` or `NULL` is unconstrained for every
answer. `not_matched` must never come from these two attributes; an explicit
lab minimum is the only lab gate that can exclude.
"""
import pytest
from django.test import override_settings

from exact_matching.matcher import UserToTrialAttrMatcher
from exact_matching.patient_info.patient_info_attributes import PatientInfoAttributes
from trials.models import Trial
from trials.services.patient_info.resolve import _build_in_memory
from tests.factories import TrialFactory

MM = 'Multiple Myeloma'
FIELDS = (
    ('hepatic_adequacy_status', 'hepatic_adequacy_required'),
    ('haematological_adequacy_status', 'haematological_adequacy_required'),
)

STATES = (
    # answer, trial requirement, expected verdict
    (True, True, 'matched'),
    (False, True, 'unknown'),
    (None, True, 'unknown'),
    (True, False, 'matched'),
    (False, False, 'matched'),
    (None, False, 'matched'),
    (True, None, 'matched'),
    (False, None, 'matched'),
    (None, None, 'matched'),
)


def _patient(patient_attr, answer, **kwargs):
    return _build_in_memory(dict({'disease': MM, patient_attr: answer}, **kwargs))


def _trial(trial_attr, required, **kwargs):
    return TrialFactory(disease=MM, **{trial_attr: required}, **kwargs)


def _search_ids(patient_info):
    scope, _traces = Trial.objects.filter_by_patient_info(patient_info)
    return set(scope.values_list('id', flat=True))


@pytest.mark.django_db
@override_settings(EXACT_OMOP_THERAPY=False, EXACT_OMOP_LANGUAGES=False)
@pytest.mark.parametrize('patient_attr,trial_attr', FIELDS)
@pytest.mark.parametrize('answer,required,expected', STATES)
def test_adequacy_verdict_and_search_agree(
    patient_attr, trial_attr, answer, required, expected,
):
    patient = _patient(patient_attr, answer)
    trial = _trial(trial_attr, required)

    verdict = UserToTrialAttrMatcher(trial, patient).attr_match_status(patient_attr)

    assert verdict == expected
    assert trial.id in _search_ids(patient), (
        'No/Unknown must stay in the candidate set; only a lab limit excludes')


@pytest.mark.django_db
@override_settings(EXACT_OMOP_THERAPY=False, EXACT_OMOP_LANGUAGES=False)
@pytest.mark.parametrize('patient_attr,trial_attr', FIELDS)
@pytest.mark.parametrize('anc,lab_verdict,matching_type,kept', [
    (800, 'not_matched', 'not_eligible', False),
    (1000, 'matched', 'eligible', True),
    (1200, 'matched', 'eligible', True),
])
def test_an_explicit_lab_minimum_decides_independently_of_a_yes(
    patient_attr, trial_attr, anc, lab_verdict, matching_type, kept,
):
    patient = _patient(patient_attr, True, absolute_neutrophile_count=anc)
    trial = _trial(
        trial_attr, True, absolute_neutrophile_count_min=1000)

    matcher = UserToTrialAttrMatcher(trial, patient)
    assert matcher.attr_match_status(patient_attr) == 'matched'
    assert matcher.attr_match_status('absolute_neutrophile_count') == lab_verdict
    assert matcher.trial_match_status() == matching_type
    assert (trial.id in _search_ids(patient)) is kept


@pytest.mark.django_db
def test_an_answered_no_is_not_offered_as_a_fill_in():
    """cb#5986: No is a complete answer; only Unknown is still a missing input."""
    patient = _build_in_memory({
        'disease': MM,
        'hepatic_adequacy_status': False,
        'haematological_adequacy_status': None,
    })
    trial = TrialFactory(
        disease=MM,
        hepatic_adequacy_required=True,
        haematological_adequacy_required=True,
    )
    counts = {'hepatic_adequacy_status': 1, 'haematological_adequacy_status': 1}

    names = {item['userAttributeName'] for item in trial.attrs_to_fill_in(counts, patient)}

    assert 'hepaticAdequacyStatus' not in names
    assert 'haematologicalAdequacyStatus' in names
    # Matching still reads No as blank, so the trial stays POTENTIAL.
    assert PatientInfoAttributes(patient).is_attr_blank('hepatic_adequacy_status') is True


@pytest.mark.django_db
def test_an_answered_no_does_not_raise_the_profile_completeness_twice():
    """A stored No counts as answered for completeness, not as blank (#5986)."""
    patient = _build_in_memory({
        'disease': MM,
        'hepatic_adequacy_status': False,
        'haematological_adequacy_status': False,
    })
    attributes = PatientInfoAttributes(patient)
    assert attributes.is_answer_missing('hepatic_adequacy_status') is False
    assert attributes.is_answer_missing('haematological_adequacy_status') is False
    assert attributes.is_attr_blank('hepatic_adequacy_status') is True
