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


@pytest.mark.django_db
def test_a_not_assessed_record_with_a_named_requirement_and_an_exclusion_is_potential():
    # The requirement names the code (decided), the exclusion does not
    # (undecided) — the SQL count must not call the trial eligible (#6026 review).
    patient = _patient(tumor_stage='tx')
    trial = TrialFactory(disease='Breast Cancer',
                         tumor_stages_required=['tx'], tumor_stages_excluded=['t4'])

    assert _sql(patient, trial) == 'potential'
    assert se.matcher_status(trial, patient)[0] == 'potential'
    assert se.compare(Trial.objects.filter(id=trial.id), patient) == []


@pytest.mark.django_db
def test_a_pair_stored_record_is_read_as_its_most_specific_code():
    # A row normalized by the previous release stores `parent,child`; the record
    # names one finding, so the parent must not widen it to its siblings.
    patient = _patient(tumor_stage='t4,t4a')

    sibling = TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4b'])
    category = TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4'])

    assert _sql(patient, sibling) == 'not_eligible'
    assert se.matcher_status(sibling, patient)[0] == 'not_eligible'
    assert _sql(patient, category) == 'eligible'
    assert se.matcher_status(category, patient)[0] == 'eligible'


@pytest.mark.django_db
def test_a_possibly_hit_exclusion_is_potential_not_half_answered():
    # The score denominator counts potential and filled fragments together, so a
    # single attribute in both would halve the score (#6026 review).
    patient = _patient(tumor_stage='t4')
    trial = TrialFactory(disease='Breast Cancer', tumor_stages_excluded=['t4a'])
    baseline = TrialFactory(disease='Breast Cancer')

    def score(candidate):
        return Trial.objects.filter(id=candidate.id).with_potential_attrs_count(
            patient).values('potential_attrs_count', 'match_score').get()

    row, base = score(trial), score(baseline)

    # One more potential criterion and nothing added to the numerator. An
    # attribute counted in both lists would credit the criterion and leave the
    # score at (or above) the baseline instead of below it.
    assert row['potential_attrs_count'] == base['potential_attrs_count'] + 1
    assert row['match_score'] < base['match_score']


def test_an_unhashable_criterion_is_not_a_match():
    # A malformed trial value used to degrade to "no match"; it must not raise.
    assert stage_hierarchy.verdict(['t4'], [{'x': 1}], is_exclude=False) == 'not_matched'
    assert stage_hierarchy.verdict(['t4'], [{'x': 1}], is_exclude=True) == 'matched'


@pytest.mark.django_db
def test_a_list_valued_stage_answer_is_not_nested():
    # A host may hand the field a list; the hierarchy must read its codes, not
    # "[\\'t4a\\']" as one (review of #785).
    patient = _patient(tumor_stage=['t4a'])

    category = TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4'])
    subcategory = TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4a'])

    for trial in (category, subcategory):
        assert _sql(patient, trial) == 'eligible'
        assert se.matcher_status(trial, patient)[0] == 'eligible'


@pytest.mark.django_db
def test_a_stage_value_without_codes_is_unanswered():
    patient = _patient(tumor_stage='   ')
    trial = TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4'])

    assert _sql(patient, trial) == 'potential'
    assert se.matcher_status(trial, patient)[0] == 'potential'
    assert se.compare(Trial.objects.filter(id=trial.id), patient) == []


@pytest.mark.django_db
def test_the_fill_in_row_is_offered_only_for_the_undecided_criterion():
    from exact_matching.user_to_trial_attrs_mapper import UserToTrialAttrsMapper

    patient = _patient(tumor_stage='t4')
    settled = TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4'])
    open_trial = TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4a'])
    counts = {'tumor_stage': 1}

    def rows(trial):
        return [row for row in UserToTrialAttrsMapper().potential_attrs_for_trial(
            trial, counts, patient) if row['userAttributeName'] == 'tumorStage']

    assert rows(settled) == []
    assert len(rows(open_trial)) == 1


@pytest.mark.django_db
def test_the_stage_fragments_are_mutually_exclusive():
    # The score denominator counts both lists; a row in both would credit an
    # undecided criterion (a precedence bug did exactly that: `gating AND NOT
    # (a) OR (b)`). Evaluate the fragments themselves.
    from django.db import connection
    from exact_matching.user_to_trial_attrs_mapper import UserToTrialAttrsMapper

    patient = _patient(tumor_stage='t4')
    cases = (
        (TrialFactory(disease='Breast Cancer', tumor_stages_excluded=['t4a']), (1, None)),
        (TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4']), (None, 1)),
        (TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4a']), (1, None)),
    )
    attrs, filled = UserToTrialAttrsMapper().potential_attrs_to_check(
        patient, with_eligible=True)
    with connection.cursor() as cursor:
        for trial, expected in cases:
            cursor.execute(
                f'SELECT {attrs["tumor_stage"]}, {filled["tumor_stage"]} '
                f'FROM trials_trial WHERE id = %s', [trial.id])
            assert cursor.fetchone() == expected


@pytest.mark.django_db
def test_only_the_undecided_direction_is_offered():
    # A satisfied requirement is not a fill-in just because the trial's
    # exclusion is open (cb#6026).
    from exact_matching.user_to_trial_attrs_mapper import UserToTrialAttrsMapper

    patient = _patient(tumor_stage='t4')
    trial = TrialFactory(disease='Breast Cancer', tumor_stages_required=['t4'],
                         tumor_stages_excluded=['t4a'])

    rows = UserToTrialAttrsMapper().potential_attrs_for_trial(
        trial, {'tumor_stage': 1}, patient)

    assert [row['trialAttributeName'] for row in rows] == ['tumorStagesExcluded']


def test_a_malformed_trial_stage_value_does_not_raise():
    # A scalar JSONB value is corrupt data, not a crash: a string would be
    # compared character by character, a bool would be unhashable (cb#6026).
    assert stage_hierarchy.verdict(['t4'], 't4', is_exclude=False) == 'matched'
    assert stage_hierarchy.verdict(['t4'], True, is_exclude=True) == 'matched'
    assert stage_hierarchy.verdict(['t4'], 7, is_exclude=False) == 'not_matched'
