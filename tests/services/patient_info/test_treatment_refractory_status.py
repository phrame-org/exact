"""cancerbot#5650: MRD negativity is not a refractory outcome.

The invariants iterate over every outcome combination inside a few tests (not
as parametrized items, which would add thousands of CI items without timings).
"""
import itertools

import pytest

from trials.services.patient_info.treatment_refractory_status import (
    REFRACTORY_STATUS_LEVELS,
    compute_treatment_refractory_status,
)
from trials.services.value_options import ValueOptions

OUTCOMES = [None, '', *ValueOptions().therapy_outcomes.keys()]
PRIOR_THERAPIES = [None, 'None', 'One line', 'Two lines', 'More than two lines of therapy']
ALL_INPUTS = list(itertools.product(PRIOR_THERAPIES, itertools.product(OUTCOMES, repeat=3)))


def _old_formula(prior_therapy, outcomes):
    # The pre-#5650 formula, kept here so this test does not depend on a
    # migration module.
    if prior_therapy == 'None':
        return 'notRefractory'
    if all(o is None for o in outcomes):
        return None
    return REFRACTORY_STATUS_LEVELS[sum(1 for o in outcomes if o in ('MRD', 'SD', 'PD'))]


def _status(prior_therapy, outcomes):
    return compute_treatment_refractory_status(prior_therapy, *outcomes)


def test_outcome_vocabulary_still_contains_mrd():
    # Guards the enumerations below: if MRD left the vocabulary, the MRD
    # invariants would pass vacuously.
    assert 'MRD' in OUTCOMES


def test_any_mrd_line_makes_the_status_unknown():
    failures = [
        (prior, outcomes) for prior, outcomes in ALL_INPUTS
        if prior != 'None' and 'MRD' in outcomes and _status(prior, outcomes) is not None
    ]
    assert failures == []


def test_unknown_exactly_when_no_line_has_an_outcome_or_any_is_mrd():
    failures = []
    for prior, outcomes in ALL_INPUTS:
        status = _status(prior, outcomes)
        if prior == 'None':
            ok = status == 'notRefractory'
        elif 'MRD' in outcomes or all(o in (None, '') for o in outcomes):
            ok = status is None
        else:
            ok = status in REFRACTORY_STATUS_LEVELS
        if not ok:
            failures.append((prior, outcomes, status))
    assert failures == []


def test_without_mrd_or_blank_the_formula_is_unchanged():
    # The change is scoped to MRD and blank outcomes; every other input keeps
    # the pre-#5650 result.
    failures = [
        (prior, outcomes) for prior, outcomes in ALL_INPUTS
        if 'MRD' not in outcomes and '' not in outcomes
        and _status(prior, outcomes) != _old_formula(prior, outcomes)
    ]
    assert failures == []


@pytest.mark.parametrize('outcomes, expected', [
    (('', None, None), None),
    (('', 'SD', None), 'primaryRefractory'),
    (('MRD', None, None), None),
    (('MRD', 'MRD', 'MRD'), None),
    # SME example in #5650: 1L SD, 2L MRD needs the conventional response.
    (('SD', 'MRD', None), None),
    (('MRD', 'CR', None), None),
    (('CR', 'MRD', None), None),
    (('PD', 'MRD', 'PD'), None),
    # Unchanged rows: SD and PD still count.
    (('SD', 'PD', None), 'secondaryRefractory'),
    (('SD', 'PD', 'PD'), 'multiRefractory'),
    (('PR', None, None), 'notRefractory'),
])
def test_examples(outcomes, expected):
    assert _status('Two lines', outcomes) == expected


# EXACT has no pre_save signal; the formula reaches a patient through the
# normaliser and through PatientInfoAttributes.

@pytest.mark.django_db
@pytest.mark.parametrize('outcomes, expected', [
    (('MRD', None, None), None),
    (('SD', 'MRD', None), None),
    (('SD', 'PD', None), 'secondaryRefractory'),
])
def test_normalize_and_attributes_use_the_formula(outcomes, expected):
    from trials.services.patient_info.normalize import normalize_patient_info
    from trials.services.patient_info.patient_info import PatientInfo
    from trials.services.patient_info.patient_info_attributes import PatientInfoAttributes

    first, second, later = outcomes
    pi = PatientInfo(disease='multiple myeloma', prior_therapy='Two lines',
                     first_line_outcome=first, second_line_outcome=second, later_outcome=later,
                     treatment_refractory_status='multiRefractory')
    assert PatientInfoAttributes(pi).treatment_refractory_status == expected
    normalize_patient_info(pi)
    assert pi.treatment_refractory_status == expected


@pytest.mark.django_db
@pytest.mark.parametrize('stored_outcome, expected', [
    ('Minimal Residual Disease Negativity', None),
    ('Minimal Residual Disease (MRD) Negativity', None),
    ('Stable Disease', 'primaryRefractory'),
])
def test_promop_outcome_reaches_the_formula_as_a_code(stored_outcome, expected):
    # PROMOP stores outcome names; the adapter maps them to codes before the
    # normaliser runs. A name that did not map would read as a response.
    from trials.services.patient_info.promop_adapter import build_patient_info_from_promop_row

    pi = build_patient_info_from_promop_row({
        'disease': 'multiple myeloma',
        'prior_therapy': 'One line',
        'first_line_outcome': stored_outcome,
        'treatment_refractory_status': 'Not Refractory',
    })
    assert pi.treatment_refractory_status == expected
