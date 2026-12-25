"""The graph's status buckets, including the two that are not patient answers.

CB's federated payload carries five buckets (cb#4881, cb#5986, cb#6044) and the
federated remote now draws all of them (EXACT #794). Before this, the graph
dropped an answered qualitative adequacy No from `missing` by narrowing that
bucket to the fill-in list — so the row appeared nowhere on EXACT's own graph —
and it had no bucket at all for a threshold sane_range could not interpret.

The adequacy case takes its verdict from the matcher itself, as CB's own test
does: the bucket must split the matcher's `unknown`, not a hand-written value
that could drift from it.
"""
import pytest

from trials.api.graph_view import _bucket_by_matching_type
from trials.services.patient_info.resolve import _build_in_memory

MM = 'Multiple Myeloma'


def _patient(**answers):
    return _build_in_memory({'disease': MM, **answers})


def _details(*rows):
    return {'trialEligibilityAttributes': list(rows)}


def _bucket_names(buckets):
    return {name for name, items in buckets.items() if items}


@pytest.mark.django_db
@pytest.mark.parametrize('answer, bucket', [
    # An explicit answer, Yes (cb#6155) or No (cb#6044), keeps the trial
    # POTENTIAL but is answered: the investigator assesses it...
    (True, 'answeredReview'),
    (False, 'answeredReview'),
    # ... and only "never asked" is a missing input.
    (None, 'missing'),
])
def test_an_adequacy_answer_lands_in_the_bucket_its_verdict_implies(answer, bucket):
    from exact_matching.matcher import UserToTrialAttrMatcher
    from tests.factories import TrialFactory

    patient = _patient(hepatic_adequacy_status=answer)
    trial = TrialFactory(disease=MM, hepatic_adequacy_required=True)
    verdict = UserToTrialAttrMatcher(trial, patient).attr_match_status(
        'hepatic_adequacy_status')

    buckets = _bucket_by_matching_type(_details({
        'name': 'hepaticAdequacyRequired',
        'ufield': 'hepaticAdequacyStatus',
        'label': 'Hepatic adequacy',
        'matchingType': verdict,
    }), patient_info=patient)

    assert [row['label'] for row in buckets[bucket]] == ['Hepatic adequacy']
    # In exactly one bucket: an answer must not also read missing.
    assert sum(len(rows) for rows in buckets.values()) == 1


def test_the_predicate_calls_any_investigator_assessed_answer_answered_without_verdict():
    """cb#6155: no answer settles adequacy, so a Yes is "answered, still open"
    like a No; only "never asked" is not.

    Asserted on the predicate directly, not through the bucket: the bucket's
    branch order would hide a predicate that got one of the answers wrong.
    """
    from trials.services.patient_info.patient_info_attributes import PatientInfoAttributes

    answered_no = PatientInfoAttributes(_patient(hepatic_adequacy_status=False))
    answered_yes = PatientInfoAttributes(_patient(hepatic_adequacy_status=True))
    never_asked = PatientInfoAttributes(_patient())

    assert answered_no.is_answered_without_verdict('hepatic_adequacy_status') is True
    assert answered_yes.is_answered_without_verdict('hepatic_adequacy_status') is True
    assert never_asked.is_answered_without_verdict('hepatic_adequacy_status') is False


def test_the_predicate_does_not_call_a_plain_false_is_an_answer_yes_answered(monkeypatch):
    """cb#6044: without `investigator_assessed`, a Yes has a verdict, so only a
    No is "answered, still open". No live field is shaped like this since
    cb#6155; the branch is pinned on a copy of the mapping entry."""
    from exact_matching.patient_info.configs import USER_TO_TRIAL_ATTRS_MAPPING
    from trials.services.patient_info.patient_info_attributes import PatientInfoAttributes

    meta = dict(USER_TO_TRIAL_ATTRS_MAPPING['hepatic_adequacy_status'])
    meta.pop('investigator_assessed')
    monkeypatch.setitem(USER_TO_TRIAL_ATTRS_MAPPING, 'hepatic_adequacy_status', meta)

    answered_no = PatientInfoAttributes(_patient(hepatic_adequacy_status=False))
    answered_yes = PatientInfoAttributes(_patient(hepatic_adequacy_status=True))

    assert answered_no.is_answered_without_verdict('hepatic_adequacy_status') is True
    assert answered_yes.is_answered_without_verdict('hepatic_adequacy_status') is False


@pytest.fixture
def authed_client(db):
    from rest_framework.authtoken.models import Token
    from rest_framework.test import APIClient

    from accounts.models import Identity

    user, _ = Identity.objects.get_or_create(issuer='urn:local', sub='graph-buckets-tester')
    token, _ = Token.objects.get_or_create(user=user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')
    return client


@pytest.mark.django_db
def test_the_graph_endpoint_keeps_an_answered_adequacy_no_out_of_missing(authed_client):
    """The view's call site, its `patient_info` argument and the real producer.

    The unit tests above hand the helper its rows; this one lets the legacy
    trial templates produce them, so a call site that stopped passing the
    patient — or a producer that renamed the field — fails here.
    """
    from unittest.mock import patch

    from tests.factories import TrialFactory
    from trials.api.graph_view import TrialsGraphViewSet
    from trials.models import Trial

    patient = _patient(hepatic_adequacy_status=False)
    trial = TrialFactory(disease=MM, hepatic_adequacy_required=True)
    with patch(
        'trials.api.trials_views.resolve_patient_info', return_value=patient,
    ), patch.object(
        TrialsGraphViewSet, 'get_queryset', return_value=Trial.objects.filter(pk=trial.pk),
    ):
        resp = authed_client.get('/trials-graph/graph/')

    assert resp.status_code == 200, resp.data
    node = next(item for item in resp.data['trials'] if item['trialId'] == trial.pk)
    assert [row['patientField'] for row in node['match']['answeredReview']] == [
        'hepaticAdequacyStatus',
    ]
    assert node['match']['missing'] == []


def test_without_a_patient_an_answered_row_stays_missing():
    # The parameter is required by the caller, but a None must fall back to the
    # old bucket rather than silently dropping the row.
    row = {'name': 'hepaticAdequacyRequired', 'ufield': 'hepaticAdequacyStatus',
           'label': 'Hepatic adequacy', 'matchingType': 'unknown'}
    buckets = _bucket_by_matching_type(_details(row), patient_info=None)

    assert buckets['missing'] and buckets['answeredReview'] == []


def test_a_not_evaluated_row_has_its_own_bucket():
    """cb#4881's shape, kept for a CB-fed payload.

    EXACT's own matcher cannot produce this status yet — it treats an
    out-of-band threshold as no constraint and reports it `matched`, and CB's
    guarded reporting is a known divergence not ported (`matcher.py`). The
    branch exists so one contract covers both payloads and a future port.
    """
    row = {
        'name': 'plateletCountMin', 'ufield': 'plateletCount',
        'label': 'Platelets', 'matchingType': 'not_evaluated',
    }
    buckets = _bucket_by_matching_type(_details(row), patient_info=_patient())

    assert [r['patientField'] for r in buckets['notEvaluated']] == ['plateletCount']
    assert buckets['missing'] == []
    assert buckets['matched'] == []


def test_an_unavailable_row_keeps_exacts_system_bucket():
    # EXACT's own bucket, not CB's: the typed runtime reports a patient field
    # it cannot read, and it must not be read as a missing answer.
    row = {
        'name': 'her2StatusesRequired', 'ufield': 'her2Status',
        'label': 'HER2', 'matchingType': 'unavailable',
    }
    buckets = _bucket_by_matching_type(_details(row), patient_info=_patient())

    assert [r['patientField'] for r in buckets['systemUnavailable']] == ['her2Status']
    assert buckets['missing'] == []


def test_all_five_buckets_can_coexist_in_one_payload():
    rows = [
        {'name': 'h', 'ufield': 'hepaticAdequacyStatus', 'label': 'A',
         'matchingType': 'matched'},
        {'name': 'h', 'ufield': 'hepaticAdequacyStatus', 'label': 'B',
         'matchingType': 'not_matched'},
        {'name': 'h', 'ufield': 'hepaticAdequacyStatus', 'label': 'C',
         'matchingType': 'unknown'},
        {'name': 'p', 'ufield': 'plateletCount', 'label': 'D',
         'matchingType': 'not_evaluated'},
        {'name': 'x', 'ufield': 'someOtherField', 'label': 'E',
         'matchingType': 'unknown'},
    ]
    buckets = _bucket_by_matching_type(
        _details(*rows), patient_info=_patient(hepatic_adequacy_status=False),
    )

    # The answered No goes to answeredReview, so the plain unknown row is the
    # only one left in missing. A set, not a list: the dict's insertion order
    # is not part of the payload.
    assert _bucket_names(buckets) == {
        'matched', 'notMatched', 'missing', 'notEvaluated', 'answeredReview',
    }
    assert [r['label'] for r in buckets['missing']] == ['E']
    assert [r['label'] for r in buckets['answeredReview']] == ['C']
