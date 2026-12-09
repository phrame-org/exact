"""Qualitative hepatic/haematological adequacy (cb#5986): both matching paths.

The answers are patient facts (Yes/No/Unknown), never lab-derived. Every state
is driven through the per-trial verdict (`attr_match_status`) and through the
search filter (`filter_by_patient_info`), for each patient/trial field pair.

Expected matrix for a trial that requires adequacy (cb#6155: the trial
investigator assesses adequacy, so no answer settles it, Yes included):

| answer  | verdict   | search |
|---------|-----------|--------|
| Yes     | unknown   | keeps  |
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
    (True, True, 'unknown'),  # cb#6155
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
    # cb#6155: the lab passes, and the adequacy requirement keeps it POTENTIAL.
    (1000, 'matched', 'potential', True),
    (1200, 'matched', 'potential', True),
])
def test_an_explicit_lab_minimum_decides_independently_of_a_yes(
    patient_attr, trial_attr, anc, lab_verdict, matching_type, kept,
):
    patient = _patient(patient_attr, True, absolute_neutrophile_count=anc)
    trial = _trial(
        trial_attr, True, absolute_neutrophile_count_min=1000)

    matcher = UserToTrialAttrMatcher(trial, patient)
    assert matcher.attr_match_status(patient_attr) == 'unknown'
    assert matcher.attr_match_status('absolute_neutrophile_count') == lab_verdict
    assert matcher.trial_match_status() == matching_type
    assert (trial.id in _search_ids(patient)) is kept


@pytest.mark.django_db
def test_no_adequacy_answer_is_offered_as_a_fill_in():
    """cb#6155: answering cannot change the match, so neither No nor Unknown is
    offered (cb#5986 dropped only No)."""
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
    assert 'haematologicalAdequacyStatus' not in names
    # Matching still reads No as blank, so the trial stays POTENTIAL.
    assert PatientInfoAttributes(patient).is_attr_blank('hepatic_adequacy_status') is True


@pytest.mark.django_db
@pytest.mark.parametrize('answer, missing', [(True, False), (False, False), (None, True)])
def test_an_adequacy_answer_is_missing_only_when_absent(answer, missing):
    """`is_answer_missing` treats a Yes like a No (cb#6155); `is_attr_blank`
    reads every answer blank, because none resolves the match. Completeness is
    pinned in `test_adequacy_investigator_assessed_6155.py`."""
    patient = _build_in_memory({
        'disease': MM,
        'hepatic_adequacy_status': answer,
        'haematological_adequacy_status': answer,
    })
    attributes = PatientInfoAttributes(patient)
    for name in ('hepatic_adequacy_status', 'haematological_adequacy_status'):
        assert attributes.is_answer_missing(name) is missing
        assert attributes.is_answered_without_verdict(name) is not missing
        assert attributes.is_attr_blank(name) is True


def test_the_typed_missing_attribute_list_drops_every_adequacy_answer():
    """The typed runtime builds its list from verdicts, not from the mapper.

    cb#6155: an Unknown is dropped too, and so is either with no patient.
    """
    from exact_matching.request_evaluation import AttributeResult, TrialResult
    from trials.services.matching.typed_runtime import missing_attributes

    patient = _build_in_memory({
        'disease': MM,
        'hepatic_adequacy_status': False,
        'haematological_adequacy_status': None,
    })
    result = TrialResult(
        trial_id=1, context_id='ctx', status='potential', score=None,
        attributes=(
            AttributeResult('hepatic_adequacy_status', 'patient_unknown'),
            AttributeResult('haematological_adequacy_status', 'patient_unknown'),
        ),
        criteria=(),
    )

    for patient_info in (patient, None):
        names = {item['userAttributeName']
                 for item in missing_attributes(result, {}, patient_info)}

        assert 'hepaticAdequacyStatus' not in names
        assert 'haematologicalAdequacyStatus' not in names


def test_the_legacy_backend_passes_the_patient_to_the_fill_in_filter():
    """The published backend must not re-ask an answered No (#605, cb#6025)."""
    from exact_matching.backend import ExactMatcher

    patient_info = _build_in_memory({'disease': MM, 'hepatic_adequacy_status': False})
    seen = {}

    class _Patient:
        def as_patient_info(self):
            return patient_info

    class _Trial:
        def attrs_to_fill_in(self, counts, patient_info=None):
            seen['patient'] = patient_info
            return []

    assert ExactMatcher().attrs_to_fill_in(_Trial(), _Patient(), {}) == []
    assert seen['patient'] is patient_info


def test_the_legacy_backend_drops_adequacy_before_a_patient_aware_host():
    """cb#6155: a host older than cb#6155 would still offer an adequacy answer,
    so the backend removes the keys before handing the counts over."""
    from exact_matching.backend import ExactMatcher

    seen = {}
    patient = _build_in_memory({'disease': MM, 'hepatic_adequacy_status': True})

    class _Patient:
        def as_patient_info(self):
            return patient

    class _Trial:
        def attrs_to_fill_in(self, counts, patient_info=None):
            seen['counts'] = counts
            return []

    counts = {
        'hepatic_adequacy_status': 1,
        'haematological_adequacy_status': 1,
        'patient_age': 2,
    }
    assert ExactMatcher().attrs_to_fill_in(_Trial(), _Patient(), counts) == []
    assert seen['counts'] == {'patient_age': 2}


def test_the_legacy_backend_tolerates_a_counts_only_host():
    """CB `promop` still defines `attrs_to_fill_in(self, counts)`.

    Without the patient argument the host cannot filter, so the backend drops
    the adequacy keys from the counts it hands over: an answered No (cb#5986)
    and, since cb#6155, an Unknown too.
    """
    from exact_matching.backend import ExactMatcher

    seen = {}
    patient = _build_in_memory({
        'disease': MM,
        'hepatic_adequacy_status': False,
        'haematological_adequacy_status': None,
    })

    class _Patient:
        def as_patient_info(self):
            return patient

    class _Trial:
        def attrs_to_fill_in(self, counts):
            seen['counts'] = counts
            return []

    counts = {
        'hepatic_adequacy_status': 1,
        'haematological_adequacy_status': 1,
        'patient_age': 2,
    }
    assert ExactMatcher().attrs_to_fill_in(_Trial(), _Patient(), counts) == []
    assert seen['counts'] == {'patient_age': 2}


def test_the_typed_backend_filters_against_the_evaluation_snapshot():
    """An answer cleared after evaluation must not re-open its fill-in."""
    from types import SimpleNamespace

    from exact_matching.backend import ExactMatcher

    snapshot = _build_in_memory({'disease': MM, 'hepatic_adequacy_status': False})
    live = _build_in_memory({'disease': MM, 'hepatic_adequacy_status': None})

    class _Patient:
        def as_patient_info(self):
            return live

    class _Evaluation:
        patient_info = snapshot

        def is_bound_to(self, patient_info):
            return patient_info is live

        def evaluate(self, trials):
            # RequestEvaluation records the actionable set against the snapshot.
            return [SimpleNamespace(missing_attributes=())]

    assert ExactMatcher(evaluation=_Evaluation()).attrs_to_fill_in(
        object(), _Patient(), {}) == []
