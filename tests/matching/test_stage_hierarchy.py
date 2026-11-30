"""A stage criterion on a subcategory must not be a definite non-match (#6026).

The flat overlap calls a trial authored on `T4a` a definite miss for a record
that only establishes `T4`, although the record does not settle it. The port of
CancerBot's `stage_hierarchy` drives the hard filter (keep the trial so it can be
potential), the potential count (Potential bucket) and the per-trial verdict
(details badge), so the SQL and matcher paths must agree.

`status_equivalence` is the cross-check: it measures the two paths for the same
patient/trial pair, and the contract is equality.
"""
import pytest

from exact_matching import stage_hierarchy
from tests.factories import TrialFactory
from trials.models import Trial
from trials.services.matching import status_equivalence as se
from trials.services.patient_info.patient_info import PatientInfo

#: field, parent code, child code, sibling code, trial required/excluded columns
STAGES = (
    ('tumor_stage', 't4', 't4a', 't4b',
     'tumor_stages_required', 'tumor_stages_excluded'),
    ('nodes_stage', 'n1', 'n1a', 'n1b',
     'nodes_stages_required', 'nodes_stages_excluded'),
    ('distant_metastasis_stage', 'm0', 'm0(i_plus)', 'm1',
     'distant_metastasis_stages_required', 'distant_metastasis_stages_excluded'),
)

#: Authoritative "not assessed" codes; the loader has Tx and Nx, no Mx.
NOT_ASSESSED = (
    ('tumor_stage', 'tx', 'tumor_stages_required', 'tumor_stages_excluded', 't4'),
    ('nodes_stage', 'nx', 'nodes_stages_required', 'nodes_stages_excluded', 'n2'),
)


def _patient(**fields):
    return PatientInfo(disease='Breast Cancer', patient_age=55, **fields)


def _sql(patient, trial):
    return se.sql_status_map(Trial.objects.filter(id=trial.id), patient)[trial.id]


@pytest.mark.parametrize('field, parent, child, sibling, _required, _excluded', STAGES)
def test_the_relation_knows_both_directions(field, parent, child, sibling, _required, _excluded):
    assert stage_hierarchy.ancestors([child]) == [child, parent]
    assert child in stage_hierarchy.descendants([parent])
    if stage_hierarchy.PARENTS.get(sibling) == parent:
        assert sibling in stage_hierarchy.descendants([parent])

    assert stage_hierarchy.verdict([parent], [parent], is_exclude=False) == 'matched'
    assert stage_hierarchy.verdict([child], [parent], is_exclude=False) == 'matched'
    assert stage_hierarchy.verdict([parent], [child], is_exclude=False) == 'unknown'
    assert stage_hierarchy.verdict([child], [sibling], is_exclude=False) == 'not_matched'
    assert stage_hierarchy.verdict([], [parent], is_exclude=False) == 'unknown'

    assert stage_hierarchy.verdict([child], [parent], is_exclude=True) == 'not_matched'
    assert stage_hierarchy.verdict([parent], [child], is_exclude=True) == 'unknown'
    assert stage_hierarchy.verdict([child], [sibling], is_exclude=True) == 'matched'


@pytest.mark.django_db
@pytest.mark.parametrize('field, parent, child, _sibling, required, _excluded', STAGES)
def test_a_parent_criterion_is_satisfied_by_the_parent_and_by_its_child(
        field, parent, child, _sibling, required, _excluded):
    trial = TrialFactory(disease='Breast Cancer', **{required: [parent]})

    for code in (parent, child):
        patient = _patient(**{field: code})
        assert _sql(patient, trial) == 'eligible'
        assert se.matcher_status(trial, patient)[0] == 'eligible'
        assert se.compare(Trial.objects.filter(id=trial.id), patient) == []


@pytest.mark.django_db
@pytest.mark.parametrize('field, parent, child, _sibling, required, _excluded', STAGES)
def test_a_child_criterion_is_potential_for_a_parent_record(
        field, parent, child, _sibling, required, _excluded):
    patient = _patient(**{field: parent})
    trial = TrialFactory(disease='Breast Cancer', **{required: [child]})

    assert _sql(patient, trial) == 'potential'
    assert se.matcher_status(trial, patient)[0] == 'potential'
    assert se.compare(Trial.objects.filter(id=trial.id), patient) == []


@pytest.mark.django_db
@pytest.mark.parametrize('field, parent, child, sibling, required, _excluded', STAGES)
def test_an_unrelated_subcategory_is_a_definite_non_match(
        field, parent, child, sibling, required, _excluded):
    patient = _patient(**{field: child})
    trial = TrialFactory(disease='Breast Cancer', **{required: [sibling]})

    assert _sql(patient, trial) == 'not_eligible'
    assert se.matcher_status(trial, patient)[0] == 'not_eligible'


@pytest.mark.django_db
@pytest.mark.parametrize('field, _parent, child, _sibling, _required, excluded', STAGES)
def test_excluding_the_parent_still_excludes_its_child(
        field, _parent, child, _sibling, _required, excluded):
    patient = _patient(**{field: child})
    trial = TrialFactory(disease='Breast Cancer', **{excluded: [_parent]})

    assert _sql(patient, trial) == 'not_eligible'
    assert se.matcher_status(trial, patient)[0] == 'not_eligible'


@pytest.mark.django_db
@pytest.mark.parametrize('field, parent, child, _sibling, _required, excluded', STAGES)
def test_excluding_a_child_is_potential_for_a_parent_record(
        field, parent, child, _sibling, _required, excluded):
    patient = _patient(**{field: parent})
    trial = TrialFactory(disease='Breast Cancer', **{excluded: [child]})

    assert _sql(patient, trial) == 'potential'
    assert se.matcher_status(trial, patient)[0] == 'potential'
    assert se.compare(Trial.objects.filter(id=trial.id), patient) == []


def test_not_assessed_settles_only_its_own_code():
    assert stage_hierarchy.not_assessed(['nx'])
    assert not stage_hierarchy.not_assessed(['nx', 'n2'])
    assert not stage_hierarchy.not_assessed(['n2'])

    assert stage_hierarchy.verdict(['nx'], ['n2'], is_exclude=False) == 'unknown'
    assert stage_hierarchy.verdict(['nx'], ['nx'], is_exclude=False) == 'matched'
    assert stage_hierarchy.verdict(['nx'], ['n2'], is_exclude=True) == 'unknown'
    assert stage_hierarchy.verdict(['nx'], ['nx'], is_exclude=True) == 'not_matched'


@pytest.mark.django_db
@pytest.mark.parametrize('field, code, required, excluded, ordinary', NOT_ASSESSED)
def test_a_not_assessed_record_leaves_ordinary_criteria_potential(
        field, code, required, excluded, ordinary):
    patient = _patient(**{field: code})

    for trial in (
        TrialFactory(disease='Breast Cancer', **{required: [ordinary]}),
        TrialFactory(disease='Breast Cancer', **{excluded: [ordinary]}),
    ):
        assert _sql(patient, trial) == 'potential'
        assert se.matcher_status(trial, patient)[0] == 'potential'
        assert se.compare(Trial.objects.filter(id=trial.id), patient) == []


@pytest.mark.django_db
@pytest.mark.parametrize('field, code, required, excluded, ordinary', NOT_ASSESSED)
def test_a_criterion_that_names_the_not_assessed_code_is_decided(
        field, code, required, excluded, ordinary):
    patient = _patient(**{field: code})

    required_trial = TrialFactory(disease='Breast Cancer', **{required: [code]})
    excluded_trial = TrialFactory(disease='Breast Cancer', **{excluded: [code]})

    assert _sql(patient, required_trial) == 'eligible'
    assert se.matcher_status(required_trial, patient)[0] == 'eligible'
    assert _sql(patient, excluded_trial) == 'not_eligible'
    assert se.matcher_status(excluded_trial, patient)[0] == 'not_eligible'
