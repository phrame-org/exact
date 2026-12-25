"""Tri-state presentation of the qualitative adequacy answers (#788).

cb#5986 made hepatic and haematological adequacy Yes/No/Unknown patient
answers; the trial-details row still presented them as plain booleans, so a
consumer drawing a control from `utype` had no way to show Unknown as anything
but "not supplied". Both row builders now carry CB's `tri_boolean` type and its
Yes/No/Unknown options, while `uvalue` stays the nullable boolean the matcher
reads. Matching is untouched by #788; since cb#6155 every answer leaves a trial
requiring adequacy potential, and none is a fill-in.
"""
import pytest

from exact_matching.request_evaluation import RequestEvaluation, TrialPredicates
from trials.models import Trial
from trials.services.matching.typed_runtime import details as typed_details
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.trial_details.trial_attributes import TrialAttributes
from tests.contracts.fixtures import context
from tests.contracts.test_request_evaluation import predicates
from tests.factories import TrialFactory

pytestmark = pytest.mark.django_db

MM = 'multiple myeloma'

ROWS = (
    ('hepatic_adequacy_status', 'hepatic_adequacy_required'),
    ('haematological_adequacy_status', 'haematological_adequacy_required'),
)
STATES = (True, False, None)
LABELS = ['Yes', 'No', 'Unknown']


def _row_name(attr):
    return ('hepaticAdequacyRequired' if 'hepatic' in attr
            else 'haematologicalAdequacyRequired')


def _ufield(attr):
    return ('hepaticAdequacyStatus' if 'hepatic' in attr
            else 'haematologicalAdequacyStatus')


def _legacy_row(attr, answer):
    patient = PatientInfo(disease=MM, **{attr: answer})
    trial = TrialFactory(disease='Multiple Myeloma')
    row = TrialAttributes(trial, patient).details().get(_row_name(attr))
    assert row is not None, 'the adequacy row must stay in the details payload'
    return row


@pytest.mark.parametrize('attr, required_field', ROWS)
@pytest.mark.parametrize('answer', STATES)
def test_the_legacy_row_names_the_three_answers(attr, required_field, answer):
    row = _legacy_row(attr, answer)

    assert row['ufield'] == _ufield(attr)
    assert row['utype'] == 'tri_boolean'
    assert [option['label'] for option in row['uoptions']] == LABELS
    assert [option['value'] for option in row['uoptions']] == ['true', 'false', '']
    # The value stays the nullable boolean the matcher reads, so a consumer can
    # render it directly and a writer round-trips a bool, not a label.
    assert row['uvalue'] is answer
    # Only the PATIENT side is tri-state; the trial column is a requirement.
    assert row['type'] == 'boolean'


@pytest.mark.parametrize('attr, required_field', ROWS)
def test_the_legacy_row_does_not_repeat_the_trial_side_as_tri_state(attr, required_field):
    """The trial's `...Required` flag is two-state and stays that way."""
    row = _legacy_row(attr, True)

    assert row['name'].endswith('Required')
    assert row['type'] == 'boolean'
    assert row['options'] is None


def _typed_payload(patient):
    trial = TrialFactory(disease='Multiple Myeloma')

    def load(identities):
        return {item.trial_id: TrialPredicates(item.row_sha256, predicates())
                for item in identities}

    evaluation = RequestEvaluation(context(), [], patient, load)
    evaluation.evaluate([trial])
    return typed_details(evaluation, trial)['details']['trialEligibilityAttributes']


def _typed_rows(patient):
    return {row['ufield']: row for row in _typed_payload(patient)}


@pytest.mark.parametrize('attr, required_field', ROWS)
@pytest.mark.parametrize('answer', STATES)
def test_the_typed_row_names_the_three_answers(attr, required_field, answer):
    rows = _typed_rows(PatientInfo(disease=MM, **{attr: answer}))
    row = rows[_ufield(attr)]

    assert row['utype'] == 'tri_boolean'
    assert [option['label'] for option in row['uoptions']] == LABELS
    assert row['uvalue'] is answer
    # Exactly the two qualitative answers, not every row: the type is a
    # vocabulary for three ANSWERS, and no other row has a third one.
    assert {item['ufield'] for item in _typed_payload(PatientInfo(disease=MM))
            if item['utype'] == 'tri_boolean'} == {
        'hepaticAdequacyStatus', 'haematologicalAdequacyStatus'}


@pytest.mark.parametrize('answer', STATES)
def test_the_typed_row_takes_the_value_from_the_patient_snapshot(answer):
    """Not re-derived: the row reports the answer the evaluation was bound to."""
    rows = _typed_rows(PatientInfo(
        disease=MM,
        hepatic_adequacy_status=answer,
        haematological_adequacy_status=answer,
    ))

    for attr, _ in ROWS:
        field = rows[_ufield(attr)]
        assert field['uvalue'] is answer


@pytest.mark.parametrize('attr, required_field', ROWS)
@pytest.mark.parametrize('answer, verdict', [
    (True, 'unknown'),  # cb#6155: the investigator assesses it
    (False, 'unknown'),
    (None, 'unknown'),
])
def test_the_three_answers_keep_cb6155_matching(attr, required_field, answer, verdict):
    """Presentation only: the verdict matrix and the candidate set are untouched."""
    trial = TrialFactory(disease='Multiple Myeloma', **{required_field: True})
    patient = PatientInfo(disease=MM, **{attr: answer})

    from exact_matching.matcher import UserToTrialAttrMatcher

    assert UserToTrialAttrMatcher(trial, patient).attr_match_status(attr) == verdict
    assert trial.matching_type(patient) == 'potential'
    kept, _ = Trial.objects.filter_by_patient_info(patient)
    assert trial.id in set(kept.values_list('id', flat=True))
