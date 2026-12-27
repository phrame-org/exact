"""cancerbot#5650: the overall refractory status from the three line slots (ported from CB).

2026-11-05: MRD negativity is not a refractory outcome.
2026-12-08: a received line whose outcome is not entered makes the status unknown.

The invariants iterate over every input combination inside a few tests (not
as parametrized items, which would add thousands of CI items without timings).
"""
import itertools
from types import SimpleNamespace

import pytest

from trials.services.patient_info.treatment_refractory_status import (
    DECLARED_LINE_COUNTS,
    LEGACY_MRD_OUTCOMES,
    NO_RESPONSE_OUTCOMES,
    REFRACTORY_OUTCOMES,
    REFRACTORY_STATUS_LEVELS,
    compute_treatment_refractory_status,
    lines_recorded_for,
    treatment_refractory_status_for,
)
from trials.services.value_options import ValueOptions

OUTCOMES = [None, '', *ValueOptions().therapy_outcomes.keys()]
LEGACY_MRD = ('MRD', 'Minimal Residual Disease (MRD) Negativity')
PRIOR_THERAPIES = [None, *ValueOptions().prior_therapies.keys()]  # the keys include ''
ALL_INPUTS = list(itertools.product(
    PRIOR_THERAPIES,
    itertools.product(OUTCOMES, repeat=3),
    itertools.product((False, True), repeat=3),
))
NO_LINE_DATA = (False, False, False)


def _blank(value):
    return value in (None, '')


OLD_LEVELS = (
    'notRefractory',
    'primaryRefractory',
    'secondaryRefractory',
    'multiRefractory',
)


def _formula_before_this_change(prior_therapy, outcomes):
    # The 2026-12-03 formula (#6094), kept here so this test does not depend
    # on a migration module. It still had the removed Multi-Refractory level.
    if prior_therapy == 'None':
        return 'notRefractory'
    recorded = [o for o in outcomes if not _blank(o)]
    if not recorded or 'MRD' in recorded:
        return None
    return OLD_LEVELS[sum(1 for o in recorded if o in ('SD', 'PD'))]


def _received(prior_therapy, outcomes, lines_recorded):
    declared = DECLARED_LINE_COUNTS.get(prior_therapy, 0)
    evidenced = [i < declared or lines_recorded[i] or not _blank(outcomes[i]) for i in range(3)]
    # Lines are sequential: a received later line implies the earlier ones.
    return [any(evidenced[i:]) for i in range(3)]


def _status(prior_therapy, outcomes, lines_recorded=NO_LINE_DATA):
    return compute_treatment_refractory_status(prior_therapy, *outcomes, lines_recorded=lines_recorded)


def test_vocabularies_cover_the_cases():
    # Guards the enumerations below against passing vacuously.
    assert 'MRD' not in OUTCOMES
    assert 'MRD' not in ValueOptions().therapy_outcomes
    assert 'Minimal Residual Disease (MRD) Negativity' not in ValueOptions().therapy_outcomes.values()
    assert set(LEGACY_MRD) == NO_RESPONSE_OUTCOMES == LEGACY_MRD_OUTCOMES
    assert 'MR' in OUTCOMES
    assert {'SD', 'PD', 'CR'} <= set(OUTCOMES)
    assert set(DECLARED_LINE_COUNTS) <= set(PRIOR_THERAPIES)
    assert 'None' in PRIOR_THERAPIES
    assert 'multiRefractory' not in REFRACTORY_STATUS_LEVELS
    assert 'multiRefractory' not in ValueOptions().treatment_refractory_statuses


def test_mr_is_a_response_not_a_refractory_outcome():
    # cancerbot#6150: MR is a conventional response, not a refractory outcome
    # and not an ambiguous no-response marker like MRD.
    assert 'MR' not in REFRACTORY_OUTCOMES
    assert 'MR' not in NO_RESPONSE_OUTCOMES
    assert _status('One line', ('MR', None, None), NO_LINE_DATA) == 'notRefractory'
    assert _status('Two lines', ('SD', 'MR', None), (True, True, False)) == 'primaryRefractory'
    assert _status('Two lines', ('MR', 'PD', None), (True, True, False)) == 'primaryRefractory'


def test_three_or_more_refractory_lines_derive_secondary_refractory():
    assert _status(None, ('SD', 'PD', 'PD'), (True, True, True)) == 'secondaryRefractory'
    assert _status('More than two lines of therapy', ('PD', 'SD', 'PD'), (True, True, True)) == 'secondaryRefractory'


def test_lines_recorded_is_required():
    with pytest.raises(TypeError):
        compute_treatment_refractory_status('One line', 'CR', None, None)


def test_explicit_no_prior_therapy_is_not_refractory():
    # SME, 2026-12-08: a treatment-naive patient must not match a trial
    # requiring refractory disease.
    failures = [
        args for args in ALL_INPUTS
        if args[0] == 'None' and _status(*args) != 'notRefractory'
    ]
    assert failures == []


def test_a_received_line_without_an_outcome_makes_the_status_unknown():
    failures = []
    for prior, outcomes, recorded in ALL_INPUTS:
        if prior == 'None':
            continue
        received = _received(prior, outcomes, recorded)
        missing = any(r and _blank(o) for r, o in zip(received, outcomes))
        if missing and _status(prior, outcomes, recorded) is not None:
            failures.append((prior, outcomes, recorded))
    assert failures == []


def test_legacy_mrd_outcome_in_any_line_keeps_the_status_unknown():
    # ALL_INPUTS is the conventional enum; exercise each retired spelling in
    # each slot explicitly so this invariant is not vacuous.
    for legacy in LEGACY_MRD:
        for slot in range(3):
            for prior in PRIOR_THERAPIES:
                if prior == 'None':
                    continue
                for other in itertools.product(OUTCOMES, repeat=2):
                    outcomes = list(other)
                    outcomes.insert(slot, legacy)
                    outcomes = tuple(outcomes)
                    for recorded in itertools.product((False, True), repeat=3):
                        status = _status(prior, outcomes, recorded)
                        assert status is None, (legacy, prior, outcomes, recorded)


def test_otherwise_the_formula_is_unchanged_except_multi_is_secondary():
    # The change is scoped to received lines without an outcome and to the
    # removed Multi-Refractory level: three+ refractory lines now stay
    # Secondary; every other input keeps the previous result.
    failures = []
    for prior, outcomes, recorded in ALL_INPUTS:
        received = _received(prior, outcomes, recorded)
        if any(r and _blank(o) for r, o in zip(received, outcomes)):
            continue
        expected = _formula_before_this_change(prior, outcomes)
        if expected == 'multiRefractory':
            expected = 'secondaryRefractory'
        if _status(prior, outcomes, recorded) != expected:
            failures.append((prior, outcomes, recorded))
    assert failures == []


def test_known_exactly_when_every_received_line_has_a_conventional_outcome():
    failures = []
    for prior, outcomes, recorded in ALL_INPUTS:
        if prior == 'None':
            continue
        received = _received(prior, outcomes, recorded)
        known = (
            any(received)
            and all(not _blank(o) for r, o in zip(received, outcomes) if r)
        )
        status = _status(prior, outcomes, recorded)
        if known != (status in REFRACTORY_STATUS_LEVELS) or (not known and status is not None):
            failures.append((prior, outcomes, recorded, status))
    assert failures == []


def test_a_gap_before_a_recorded_outcome_makes_the_status_unknown():
    # Stated without the formula's own notion of "received": an outcome on a
    # later slot means the earlier lines happened, so a blank outcome before it
    # leaves their response unknown.
    failures = []
    for prior, outcomes, recorded in ALL_INPUTS:
        if prior == 'None':
            continue
        last = max((i for i, o in enumerate(outcomes) if not _blank(o)), default=-1)
        if any(_blank(o) for o in outcomes[:last]) and _status(prior, outcomes, recorded) is not None:
            failures.append((prior, outcomes, recorded))
    assert failures == []


def test_adding_a_line_without_an_outcome_never_keeps_a_known_status():
    # A known status plus one more recorded line with no outcome is unknown.
    failures = []
    for prior, outcomes, recorded in ALL_INPUTS:
        if prior == 'None' or _status(prior, outcomes, recorded) is None:
            continue
        for slot in range(3):
            if not _blank(outcomes[slot]) or recorded[slot]:
                continue
            more = tuple(True if i == slot else r for i, r in enumerate(recorded))
            if _status(prior, outcomes, more) is not None:
                failures.append((prior, outcomes, recorded, slot))
    assert failures == []


@pytest.mark.parametrize('prior, outcomes, recorded, expected', [
    # The "Proposed" column the SME confirmed on 2026-12-08.
    ('One line', ('MRD', None, None), (True, False, False), None),
    ('Two lines', ('SD', 'MRD', None), (True, True, False), None),
    ('One line', (None, None, None), (True, False, False), None),
    ('Two lines', ('CR', None, None), (True, True, False), None),
    ('Two lines', ('PD', None, None), (True, True, False), None),
    # A declared line counts as received with nothing else recorded for it.
    ('Two lines', ('CR', None, None), (True, False, False), None),
    ('More than two lines of therapy', ('PD', 'PD', None), (True, True, False), None),
    # A therapy or a date alone also makes the line received.
    (None, ('CR', None, None), (True, True, False), None),
    (None, ('CR', None, None), (True, False, True), None),
    # Lines are sequential: an outcome on a later line means the earlier
    # lines were received, so a missing earlier outcome leaves it unknown.
    (None, (None, 'PD', None), (False, False, False), None),
    (None, (None, None, 'PD'), (False, False, False), None),
    ('One line', ('CR', None, 'PD'), (True, False, False), None),
    # Every received line has an outcome: counted as before.
    ('One line', ('PD', None, None), (True, False, False), 'primaryRefractory'),
    # cancerbot#6150: Minimal Response (MR) is a non-refractory response.
    ('One line', ('MR', None, None), (True, False, False), 'notRefractory'),
    ('Two lines', ('SD', 'MR', None), (True, True, False), 'primaryRefractory'),
    ('Two lines', ('CR', 'PD', None), (True, True, False), 'primaryRefractory'),
    ('Two lines', ('SD', 'PD', None), (True, True, False), 'secondaryRefractory'),
    ('More than two lines of therapy', ('SD', 'PD', 'PD'), (True, True, True), 'secondaryRefractory'),
    # cancerbot#6152: Multi-Refractory is no longer a level; three refractory
    # lines stay Secondary.
    ('More than two lines of therapy', ('PD', 'PD', 'PD'), (True, True, True), 'secondaryRefractory'),
    (None, ('CR', None, None), (False, False, False), 'notRefractory'),
    # Nothing received.
    (None, (None, None, None), (False, False, False), None),
    ('', ('', '', ''), (False, False, False), None),
    # Explicit "no prior therapy".
    ('None', (None, None, None), (False, False, False), 'notRefractory'),
])
def test_examples(prior, outcomes, recorded, expected):
    assert _status(prior, outcomes, recorded) == expected


def _patient(**fields):
    defaults = dict(
        prior_therapy=None,
        first_line_therapy=None, first_line_date=None, first_line_outcome=None,
        first_line_mrd_status=None,
        second_line_therapy=None, second_line_date=None, second_line_outcome=None,
        second_line_mrd_status=None,
        later_therapy=None, later_therapies=[], later_date=None, later_outcome=None,
        later_mrd_status=None,
    )
    return SimpleNamespace(**{**defaults, **fields})


@pytest.mark.parametrize('fields, expected', [
    ({}, (False, False, False)),
    ({'first_line_therapy': 'lenalidomide'}, (True, False, False)),
    ({'first_line_therapy': '  '}, (False, False, False)),
    ({'second_line_date': '2025-01-01'}, (False, True, False)),
    ({'later_therapy': 'pomalidomide'}, (False, False, True)),
    ({'later_therapies': [{'therapy': 'daratumumab', 'date': None}]}, (False, False, True)),
    ({'later_therapies': [{'therapy': None, 'date': '2025-01-01'}]}, (False, False, True)),
    ({'later_therapies': ['carfilzomib']}, (False, False, True)),
    ({'later_therapies': [{'therapy': None, 'date': None}, {}]}, (False, False, False)),
    ({'later_date': '2025-01-01'}, (False, False, True)),
    # Outcomes are not line data here; the formula reads them separately.
    ({'first_line_outcome': 'CR'}, (False, False, False)),
    # #6151: an MRD status proves the line was received without giving a
    # conventional response.
    ({'first_line_mrd_status': 'negative'}, (True, False, False)),
    ({'second_line_mrd_status': 'positive'}, (False, True, False)),
    ({'later_mrd_status': 'negative'}, (False, False, True)),
    ({'first_line_mrd_status': '  '}, (False, False, False)),
])
def test_lines_recorded_for(fields, expected):
    assert lines_recorded_for(_patient(**fields)) == expected


def test_status_for_a_patient_with_a_second_line_and_no_outcome():
    patient = _patient(prior_therapy='Two lines', first_line_therapy='VRd', first_line_outcome='CR',
                       second_line_therapy='KRd')
    assert treatment_refractory_status_for(patient) is None
    patient.second_line_outcome = 'PD'
    assert treatment_refractory_status_for(patient) == 'primaryRefractory'


# EXACT has no pre_save signal; the formula reaches a patient through the
# normaliser and through PatientInfoAttributes.

MATCH_CASES = [
    ('notRefractory', False),
    ('primaryRefractory', True),
    ('secondaryRefractory', True),
    # Legacy stored values may still be present; they keep matching as refractory.
    ('multiRefractory', True),
    ('Multi-Refractory', True),
    ('Not Refractory (progression halted)', False),
]


@pytest.mark.django_db
@pytest.mark.parametrize('status, refractory', MATCH_CASES, ids=[c[0] for c in MATCH_CASES])
def test_matcher_and_search_for_new_and_legacy_values(status, refractory):
    from trials.models import Trial
    from trials.services.patient_info.patient_info import PatientInfo
    from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
    from tests.factories import TrialFactory

    refractory_trial = TrialFactory(disease='multiple myeloma', refractory_required=True)
    not_refractory_trial = TrialFactory(
        disease='multiple myeloma', not_refractory_required=True,
    )
    any_trial = TrialFactory(disease='multiple myeloma')
    patient = PatientInfo(disease='multiple myeloma', treatment_refractory_status=status)

    assert UserToTrialAttrMatcher(
        refractory_trial, patient,
    ).attr_match_status('treatment_refractory_status') == (
        'matched' if refractory else 'not_matched')
    assert UserToTrialAttrMatcher(
        not_refractory_trial, patient,
    ).attr_match_status('treatment_refractory_status') == (
        'not_matched' if refractory else 'matched')
    assert UserToTrialAttrMatcher(
        any_trial, patient,
    ).attr_match_status('treatment_refractory_status') == 'matched'

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    kept_ids = set(kept.values_list('id', flat=True))
    assert (refractory_trial.id in kept_ids) is refractory
    assert (not_refractory_trial.id in kept_ids) is not refractory
    assert any_trial.id in kept_ids


@pytest.mark.django_db
@pytest.mark.parametrize('outcomes, expected', [
    (('MRD', None, None), None),
    (('SD', 'MRD', None), None),
    (('SD', 'PD', None), 'secondaryRefractory'),
    (('PD', 'PD', 'PD'), 'secondaryRefractory'),
    # cancerbot#5650, 2026-12-08: the declared second line has no outcome.
    (('CR', None, None), None),
    (('PD', None, None), None),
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
@pytest.mark.parametrize('prior_therapy, stored_outcome, expected', [
    ('One line', 'Minimal Residual Disease Negativity', None),
    ('One line', 'Minimal Residual Disease (MRD) Negativity', None),
    ('One line', 'Stable Disease', 'primaryRefractory'),
    # cancerbot#5650: PROMOP's line count declares a second line with no outcome.
    ('Two lines', 'Complete Response', None),
])
def test_promop_outcome_reaches_the_formula_as_a_code(prior_therapy, stored_outcome, expected):
    # PROMOP stores outcome names; the adapter maps them to codes before the
    # normaliser runs. A name that did not map would read as a response.
    from trials.services.patient_info.promop_adapter import build_patient_info_from_promop_row

    pi = build_patient_info_from_promop_row({
        'disease': 'multiple myeloma',
        'prior_therapy': prior_therapy,
        'first_line_outcome': stored_outcome,
        'treatment_refractory_status': 'Not Refractory',
    })
    assert pi.treatment_refractory_status == expected


@pytest.mark.parametrize('mrd_status', ['negative', 'positive'])
def test_mrd_status_alone_does_not_determine_refractory_status(mrd_status):
    # The line is known to exist, but without a conventional outcome the
    # overall status stays unknown whatever the MRD polarity is.
    patient = _patient(prior_therapy='One line', first_line_mrd_status=mrd_status)
    assert treatment_refractory_status_for(patient) is None


@pytest.mark.parametrize('mrd_status', ['negative', 'positive'])
@pytest.mark.parametrize('outcome, expected', [
    ('CR', 'notRefractory'),
    ('MR', 'notRefractory'),
    ('SD', 'primaryRefractory'),
    ('PD', 'primaryRefractory'),
])
def test_mrd_status_does_not_change_the_conventional_outcome_verdict(mrd_status, outcome, expected):
    patient = _patient(
        prior_therapy='One line',
        first_line_therapy='VRd',
        first_line_outcome=outcome,
        first_line_mrd_status=mrd_status,
    )
    assert treatment_refractory_status_for(patient) == expected
