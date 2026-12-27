"""cb#6155: hepatic/haematological adequacy is assessed by the trial investigator.

The verdict matrix and the fill-in lists are pinned in
`test_qualitative_adequacy_5986.py`, the HTTP list row in
`tests/views/test_list_verdict_counts.py` and the graph buckets in
`tests/views/test_graph_buckets.py`. This file pins the two primitives the
counts and the profile report read.
"""
import pytest

from exact_matching.patient_info.patient_info_attributes import PatientInfoAttributes
from trials.services.patient_info.resolve import _build_in_memory

MM = 'Multiple Myeloma'
ADEQUACY = ('hepatic_adequacy_status', 'haematological_adequacy_status')


def _attributes(answer):
    return PatientInfoAttributes(_build_in_memory(
        {'disease': MM, **{name: answer for name in ADEQUACY}}))


@pytest.mark.parametrize('answer', [True, False, None])
def test_every_answer_reads_blank_for_matching_and_counts(answer):
    attributes = _attributes(answer)
    for name in ADEQUACY:
        assert attributes.is_attr_blank(name) is True, name


def test_no_answer_moves_profile_completeness():
    """Not asked on Your Info and never matched, so an Unknown must not hold
    completeness down and a Yes must not raise it."""
    unknown = _attributes(None).profile_completeness()

    assert _attributes(True).profile_completeness() == unknown
    assert _attributes(False).profile_completeness() == unknown


@pytest.mark.django_db
@pytest.mark.parametrize('answer', [True, False, None])
def test_the_request_evaluation_never_lists_adequacy_as_missing(answer):
    """The typed runtime builds its fill-in list from verdicts: an `unknown`
    adequacy verdict must not become an actionable missing attribute."""
    from tests.contracts.test_request_evaluation import session
    from tests.factories import TrialFactory
    from trials.services.patient_info.patient_info import PatientInfo

    row = TrialFactory(
        disease=MM, hepatic_adequacy_required=True, haematological_adequacy_required=True)
    patient = PatientInfo(disease='multiple myeloma', **{name: answer for name in ADEQUACY})
    evaluation, _ = session(patient=patient)

    result, = evaluation.evaluate([row])

    statuses = {item.attribute: item.status for item in result.attributes}
    assert result.status == 'potential'
    for name in ADEQUACY:
        assert statuses[name] == 'patient_unknown', name
        assert name not in result.missing_attributes, name
