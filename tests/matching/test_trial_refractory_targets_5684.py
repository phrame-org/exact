"""cb#5684: a myeloma trial's lists of drugs and drug classes. Ported from CancerBot.

The expected answer to one code is written out per patient state (``ANSWERS``); the
lists are then walked against every state through all three readers: the verdict, the
search and the list counts.
"""
import itertools
import random

import pytest

from exact_matching.patient_info import refractory_exposure, refractory_target_criteria
from exact_matching.patient_info.refractory_target_criteria import (
    EXPOSURE_SOURCES, TARGET_LISTS, target_list_missing_sources, target_list_sources,
    target_list_value,
)
from exact_matching.patient_info.refractory_targets import (
    REFRACTORY_TARGET_CODES, REFRACTORY_TARGET_FIELDS, REFRACTORY_TARGETS,
)
from trials.models import TherapyComponent, Trial
from trials.services.attribute_names import AttributeNames
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.patient_info.patient_info_attributes import PatientInfoAttributes
from trials.services.trial_details.trial_templates import TrialTemplates
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
from trials.services.user_to_trial_attrs_mapper import UserToTrialAttrsMapper
from trials.services.value_options import ValueOptions
from tests.factories import TherapyFactory, TrialFactory

pytestmark = pytest.mark.django_db

MM = 'multiple myeloma'
ALL, ANY, EXCLUDED, NOT_ANY, DEMONSTRATED = (target_list.trial_field for target_list in TARGET_LISTS)
BY_FIELD = {target_list.trial_field: target_list for target_list in TARGET_LISTS}

#: Lenalidomide was given in the only line, bortezomib was not.
HISTORY = {'prior_therapy': 'One line', 'first_line_therapy': 'rd_5684'}
LEN, BOR = 'lenalidomide', 'bortezomib'

STATES = {
    'nothing_known': {},
    'no_prior_therapy': {'prior_therapy': 'None'},
    'history_only': HISTORY,
    'len_refractory': {**HISTORY, 'refractory_to_lenalidomide': True},
    'len_not_refractory': {**HISTORY, 'refractory_to_lenalidomide': False},
    'both_answered': {
        **HISTORY, 'refractory_to_lenalidomide': False, 'refractory_to_bortezomib': True},
    'answers_without_history': {
        'refractory_to_lenalidomide': False, 'refractory_to_bortezomib': False},
}

#: ``(refractory, not refractory, demonstrated)`` for lenalidomide, then bortezomib.
T, F, U = True, False, None
ANSWERS = {
    'nothing_known': ((U, U, U), (U, U, U)),
    'no_prior_therapy': ((F, T, F), (F, T, F)),
    'history_only': ((U, U, U), (F, T, F)),
    'len_refractory': ((T, F, F), (F, T, F)),
    'len_not_refractory': ((F, T, T), (F, T, F)),
    # A direct "refractory" wins over a history that does not name the drug.
    'both_answered': ((F, T, T), (T, F, F)),
    # "Not refractory" without a history shows no exposure.
    'answers_without_history': ((F, T, U), (F, T, U)),
}
COLUMN_OF = {ALL: 0, ANY: 0, EXCLUDED: 1, NOT_ANY: 1, DEMONSTRATED: 2}


@pytest.fixture(autouse=True)
def regimen():
    therapy = TherapyFactory(code='rd_5684', title='Rd')
    therapy.components.add(TherapyComponent.objects.get(code='lenalidomide'))
    return therapy


def _patient(disease=MM, **answers):
    return PatientInfo(disease=disease, **answers)


def _verdict(trial, patient, column):
    return UserToTrialAttrMatcher(trial, patient).attr_match_status(BY_FIELD[column].patient_field)


def _search_ids(patient):
    return set(Trial.objects.filter_by_patient_info(patient)[0].values_list('id', flat=True))


def _expected(column, answers):
    if BY_FIELD[column].every:
        value = F if F in answers else (U if U in answers else T)
    else:
        value = T if T in answers else (U if U in answers else F)
    return {T: 'matched', F: 'not_matched', U: 'unknown'}[value]


@pytest.mark.parametrize('state', STATES)
def test_the_answer_to_each_code(state):
    patient = _patient(**STATES[state])
    for target_list in TARGET_LISTS:
        answers = target_list.answers(patient)
        expected = tuple(answer[COLUMN_OF[target_list.trial_field]] for answer in ANSWERS[state])
        assert (answers[LEN], answers[BOR]) == expected, target_list.trial_field


@pytest.mark.parametrize('column', BY_FIELD)
def test_verdict_search_and_counts_agree(column):
    known = {LEN: 0, BOR: 1}
    lists = [[LEN], [BOR], [LEN, BOR], [LEN, LEN], [], None, ['somethingNew'],
             [LEN, 'somethingNew'], [BOR, 'somethingNew'], [{'code': LEN}, BOR]]
    trials = [TrialFactory(disease=MM, **{column: value}) for value in lists]
    plain = TrialFactory(disease=MM)

    for state, answers in STATES.items():
        patient = _patient(**answers)
        found = _search_ids(patient)
        assert plain.id in found, state
        rows = {t.id: t for t in Trial.objects.with_potential_attrs_count(patient)}
        for trial, value in zip(trials, lists, strict=True):
            verdict = _verdict(trial, patient, column)
            context = (state, value, verdict)
            # A code outside the vocabulary is Unknown and never excludes on its own.
            codes = [ANSWERS[state][known[code]][COLUMN_OF[column]]
                     if isinstance(code, str) and code in known else U for code in value or []]
            assert verdict == (_expected(column, codes) if codes else 'matched'), context
            assert (trial.id in found) is (verdict != 'not_matched'), context
            if verdict != 'not_matched':
                extra = (rows[trial.id].potential_attrs_count or 0) - (rows[plain.id].potential_attrs_count or 0)
                assert extra == (1 if verdict == 'unknown' else 0), context


@pytest.mark.parametrize('target', REFRACTORY_TARGETS, ids=lambda target: target.code)
def test_every_drug_and_class_in_every_list(target):
    trials = {column: TrialFactory(disease=MM, **{column: [target.code]}) for column in BY_FIELD}
    # Received nothing that is known, so "shown not refractory" stays open on "no".
    expected = {
        True: ('matched', 'matched', 'not_matched', 'not_matched', 'not_matched'),
        False: ('not_matched', 'not_matched', 'matched', 'matched', 'unknown'),
        None: ('unknown',) * 5,
    }
    for answer, verdicts in expected.items():
        patient = _patient(**{target.patient_field: answer})
        found = _search_ids(patient)
        for (column, trial), verdict in zip(trials.items(), verdicts, strict=True):
            assert _verdict(trial, patient, column) == verdict, (answer, column)
            assert (trial.id in found) is (verdict != 'not_matched'), (answer, column)


def _restated(column, codes, patient, exposure):
    """The five definitions once more, written without the code under test."""
    answers = []
    for code in codes:
        if code not in REFRACTORY_TARGET_CODES:
            answers.append(None)
            continue
        answer, never = getattr(patient, f'refractory_to_{code}'), exposure[code] == 'never_exposed'
        if column == DEMONSTRATED:
            received = exposure[code] == 'exposed'
            answers.append(
                False if answer is True or never else True if answer is False and received else None)
            continue
        if answer is None and never:
            answer = False
        answers.append(answer if column in (ALL, ANY) or answer is None else not answer)
    if not answers:
        return 'matched'
    decisive, verdict, rest = (
        (True, 'matched', 'not_matched') if column in (ANY, NOT_ANY)
        else (False, 'not_matched', 'matched'))
    return verdict if decisive in answers else 'unknown' if None in answers else rest


def test_random_patients_and_trials(regimen):
    """Verdict, search, counts, hints and subforms agree on records nobody picked."""
    rnd = random.Random(5684)
    pool = [*REFRACTORY_TARGET_CODES, 'somethingNew']
    lists = [
        {column: rnd.sample(pool, rnd.randint(1, 3)) if rnd.random() < .45 else rnd.choice([[], None])
         for column in BY_FIELD}
        for _ in range(25)]
    trials = [TrialFactory(disease=MM, **values) for values in lists]
    plain = TrialFactory(disease=MM)
    seen = set()
    for _ in range(40):
        therapies = [None, regimen.code, 'unknown_regimen']
        answers = {
            'prior_therapy': rnd.choice(
                [None, 'None', 'One line', 'Two lines', 'More than two lines of therapy']),
            'first_line_therapy': rnd.choice(therapies),
            'second_line_therapy': rnd.choice(therapies),
            'later_therapy': rnd.choice(therapies),
            'supportive_therapies': rnd.choice([
                [], [{'therapy': 'bortezomib_maintenance', 'date': None}],
                [{'therapy': 'aspirin_lt_81mg_daily', 'date': None}]]),
            'supportive_therapy_date': rnd.choice([None, '2026-01-05']),
            'stem_cell_transplant_history': rnd.choice([[], ['None'], ['completedASCT']]),
            **{field: rnd.choice([None, True, False]) for field in REFRACTORY_TARGET_FIELDS}}
        patient = _patient(**answers)
        exposure = refractory_exposure.refractory_target_exposure(patient)
        found = _search_ids(patient)
        if plain.id not in found:
            continue
        rows = {t.id: t for t in Trial.objects.with_potential_attrs_count(patient)}
        for trial, values in zip(trials, lists, strict=True):
            verdicts = []
            for column, target_list in BY_FIELD.items():
                codes = values[column] or []
                verdict = _verdict(trial, patient, column)
                assert verdict == _restated(column, codes, patient, exposure), (answers, column, codes)
                hints = target_list_missing_sources(target_list, patient, codes)
                assert set(hints) <= set(target_list_sources(target_list, patient, codes)), (answers, codes)
                if verdict == 'unknown' and patient.prior_therapy == 'None' and 'somethingNew' not in codes:
                    # Something besides the right answer "None" is named.
                    assert len(hints) > 1, answers
                elif patient.prior_therapy != 'None':
                    assert all(getattr(patient, field) in (None, '', []) for field in hints), answers
                verdicts.append(verdict)
                seen.add((column, verdict))
            assert (trial.id in found) is ('not_matched' not in verdicts), (answers, values)
            if trial.id in found:
                extra = (rows[trial.id].potential_attrs_count or 0) - (rows[plain.id].potential_attrs_count or 0)
                assert extra == verdicts.count('unknown'), (answers, values)
    assert len(seen) == 3 * len(BY_FIELD)


def test_the_lists_are_separate_requirements():
    patient = _patient(**STATES['both_answered'])
    met = TrialFactory(disease=MM, **{ALL: [BOR], EXCLUDED: [LEN], DEMONSTRATED: [LEN]})
    one_fails = TrialFactory(disease=MM, **{ANY: [LEN, BOR], EXCLUDED: [BOR]})

    assert _search_ids(patient) & {met.id, one_fails.id} == {met.id}


def test_a_class_is_not_inferred_from_its_drug():
    patient = _patient(**STATES['len_refractory'])
    trial = TrialFactory(disease=MM, **{ALL: ['imid']})

    assert _verdict(trial, patient, ALL) == 'unknown'


def test_other_diseases_ignore_the_lists():
    patient = _patient(disease='breast cancer', **STATES['len_not_refractory'])
    trial = TrialFactory(disease='breast cancer', **{ALL: [LEN]})

    assert trial.id in _search_ids(patient)
    assert UserToTrialAttrMatcher(trial, patient).trial_match_status() != 'not_eligible'


class TestExposureMemo:
    @pytest.mark.parametrize('disease, columns', [(MM, {}), ('breast cancer', {ALL: [LEN]})])
    def test_it_is_not_read_when_nothing_asks_for_it(
            self, monkeypatch, disease, columns):
        patient = _patient(disease=disease, **HISTORY)
        trial = TrialFactory(disease=disease, **columns)
        monkeypatch.setattr(
            refractory_target_criteria, '_exposure', lambda patient_info: pytest.fail('read'))
        matcher = UserToTrialAttrMatcher(trial, patient)
        if disease == MM:
            for column in BY_FIELD:
                assert _verdict(trial, patient, column) == 'matched'
        else:
            matcher.trial_match_status()
            _search_ids(patient)

    def test_a_search_result_costs_the_same_for_any_number_of_trials(
            self, monkeypatch):
        calls = []
        real = refractory_exposure.refractory_target_exposure
        monkeypatch.setattr(
            refractory_target_criteria, 'refractory_target_exposure',
            lambda patient_info: calls.append(1) or real(patient_info))
        patient = _patient(**HISTORY)
        for _ in range(4):
            trial = TrialFactory(disease=MM, **{column: [LEN, BOR] for column in BY_FIELD})
            UserToTrialAttrMatcher(trial, patient).trial_match_status()
        assert len(calls) == 1

        patient.prior_therapy = 'None'
        BY_FIELD[ALL].answers(patient)
        assert len(calls) == 2

    def test_the_key_names_every_answer_the_exposure_reads(self):
        patient = _patient(prior_therapy='More than two lines of therapy')
        fields = {field.name for field in PatientInfo._meta.get_fields()}
        read = set()

        class Recorder:
            def __getattr__(self, name):
                if name in fields:
                    read.add(name)
                return getattr(patient, name)

        for prior_therapy in ('None', 'One line', 'Two lines', 'More than two lines of therapy', None):
            patient.prior_therapy = prior_therapy
            refractory_exposure.refractory_target_exposure(Recorder())
        assert read
        assert read <= set(EXPOSURE_SOURCES)


class TestMissingAnswers:
    @pytest.mark.parametrize('state, column, codes, missing', [
        ('nothing_known', ALL, [LEN, 'imid'], ['refractory_to_imid', 'refractory_to_lenalidomide']),
        ('history_only', ALL, [LEN], ['refractory_to_lenalidomide']),
        # Decided: bortezomib was never given.
        ('history_only', ALL, [LEN, BOR], []),
        ('history_only', EXCLUDED, [LEN, BOR], ['refractory_to_lenalidomide']),
        ('len_refractory', ANY, [LEN, 'imid'], []),
        # The answer is there, the history is not.
        ('answers_without_history', DEMONSTRATED, [LEN], ['prior_therapy']),
        ('no_prior_therapy', NOT_ANY, [LEN], []),
        ('nothing_known', ALL, ['somethingNew'], []),
        ('nothing_known', ALL, None, []),
    ])
    def test_hints_name_what_this_trial_still_needs(
            self, state, column, codes, missing):
        patient = _patient(**STATES[state])
        assert target_list_missing_sources(BY_FIELD[column], patient, codes) == missing

    @pytest.mark.parametrize('extra', [
        {'stem_cell_transplant_history': ['completedASCT']},
        {'supportive_therapies': [{'therapy': 'lenalidomide_maintenance', 'date': None}]},
        {'supportive_therapy_date': '2026-01-05'},
    ])
    def test_a_history_against_no_prior_therapy_is_what_to_correct(self, extra):
        # The answers about each drug are cleared with "no prior therapy".
        patient = _patient(prior_therapy='None', **extra)
        asked = ['prior_therapy', *extra]
        assert target_list_missing_sources(BY_FIELD[ANY], patient, [LEN]) == asked
        assert target_list_sources(BY_FIELD[ANY], patient, [LEN]) == asked

        trial = TrialFactory(disease=MM, **{ANY: [LEN]})
        view = TrialTemplates(trial=trial, patient_info=patient).potential_attributes_first_view(None)
        row = next(r for r in view['trialEligibilityAttributes'] if r['name'] == 'refractoryToRequiredAny')
        assert [f['name'] for f in row['subform_details']] == [
            AttributeNames.get_by_snake_case(field) for field in asked]

    def test_answers_that_agree_with_no_prior_therapy_are_not_named(self):
        harmless = [{'therapy': 'aspirin_lt_81mg_daily', 'date': None}]
        maintenance = [{'therapy': 'lenalidomide_maintenance', 'date': None}]
        for supportive, transplant, named in (
                (harmless, ['completedASCT'], 'stem_cell_transplant_history'),
                (maintenance, ['neverReceivedSCT'], 'supportive_therapies')):
            patient = _patient(
                prior_therapy='None', supportive_therapies=supportive,
                stem_cell_transplant_history=transplant)
            assert target_list_missing_sources(
                BY_FIELD[ANY], patient, [BOR]) == ['prior_therapy', named]

    @pytest.mark.parametrize('later, named, asked', [
        ({}, 'later_therapy', True),
        ({'later_therapy': 'rd_5684'}, 'later_therapy', False),
        ({'later_therapies': [{'therapy': 'rd_5684', 'date': None}]}, 'later_therapies', False),
    ])
    def test_the_later_line_is_named_by_the_column_that_holds_it(
            self, later, named, asked):
        patient = _patient(
            prior_therapy='More than two lines of therapy',
            first_line_therapy='rd_5684', second_line_therapy='rd_5684',
            refractory_to_bortezomib=False, **later)
        assert target_list_sources(BY_FIELD[DEMONSTRATED], patient, [BOR]) == [
            'refractory_to_bortezomib', 'prior_therapy', 'first_line_therapy',
            'second_line_therapy', named]
        assert target_list_missing_sources(
            BY_FIELD[DEMONSTRATED], patient, [BOR]) == ([named] if asked else [])

    @pytest.mark.parametrize('column', BY_FIELD)
    def test_answering_the_hints_decides_the_list(self, column):
        for codes in ([LEN], [LEN, BOR]):
            for answers in itertools.product((True, False), repeat=len(codes)):
                patient = _patient(**HISTORY)
                for code, answer in zip(codes, answers, strict=True):
                    if f'refractory_to_{code}' in target_list_missing_sources(
                            BY_FIELD[column], patient, codes):
                        setattr(patient, f'refractory_to_{code}', answer)
                assert BY_FIELD[column].verdict(patient, codes) is not None, (codes, answers)

    def test_the_lists_do_not_change_profile_completeness(self):
        patient = _patient(**HISTORY)
        service = PatientInfoAttributes(patient)
        before = service.profile_completeness()
        mapping = {key: meta for key, meta in service.mapping.items() if not meta.get('asked_per_trial')}
        assert len(service.mapping) - len(mapping) == len(TARGET_LISTS)
        service.mapping = mapping
        assert service.profile_completeness() == before


class TestTrialDetails:
    def test_rows_and_labels(self):
        patient = _patient(**STATES['len_refractory'])
        trial = TrialFactory(disease=MM, **{ALL: [LEN, BOR], EXCLUDED: ['pi'], DEMONSTRATED: [LEN]})
        view = TrialTemplates(trial=trial, patient_info=patient).potential_attributes_first_view(None)
        rows = {row['name']: row for row in view['trialEligibilityAttributes']}

        assert not {'refractoryToRequiredAny', 'notRefractoryToAny'} & rows.keys()
        row = rows['refractoryToRequiredAll']
        assert (row['label'], row['type'], row['utype'], row['matchingType'], row['ureadonly']) == (
            'Refractory To (All of)', 'multiselect', 'multiselect', 'not_matched', True)
        assert row['uvalue'] == [LEN]
        assert {o['value']: o['label'] for o in row['options']}[LEN] == 'Lenalidomide'
        assert len(row['options']) == len(REFRACTORY_TARGET_CODES)
        assert 'none' in {o['value'] for o in row['uoptions']}
        assert [(f['name'], f['type'], f['value']) for f in row['subform_details']] == [
            ('refractoryToLenalidomide', 'tri_boolean', True),
            ('refractoryToBortezomib', 'tri_boolean', None)]

        excluded = rows['refractoryToExcluded']
        assert (excluded['matchingType'], excluded['uvalue']) == ('matched', ['none'])
        assert [f['name'] for f in rows['demonstratedNonRefractoryRequired']['subform_details']] == [
            'refractoryToLenalidomide', 'priorTherapy', 'firstLineTherapy']

    @pytest.mark.parametrize('state, column, codes, shown', [
        ('len_refractory', ALL, [LEN, BOR], LEN),
        ('nothing_known', ALL, [LEN], ''),
        ('no_prior_therapy', ANY, [LEN], 'none'),
        # An exclusion shows what the patient is refractory to.
        ('len_refractory', EXCLUDED, [LEN, BOR], LEN),
        ('len_not_refractory', EXCLUDED, [LEN], 'none'),
        ('len_refractory', NOT_ANY, [LEN, BOR], BOR),
        ('len_not_refractory', DEMONSTRATED, [LEN], LEN),
        ('len_not_refractory', DEMONSTRATED, [LEN, BOR], LEN),
        ('nothing_known', ALL, None, ''),
    ])
    def test_the_patient_value_answers_this_trial(self, state, column, codes, shown):
        patient = _patient(**STATES[state])
        assert target_list_value(BY_FIELD[column], patient, codes) == shown

    def test_the_subform_asks_only_about_what_the_trial_lists(self):
        patient = _patient(**HISTORY)
        assert target_list_sources(BY_FIELD[ALL], patient, [LEN, 'pi']) == [
            'refractory_to_pi', 'refractory_to_lenalidomide']
        assert target_list_sources(BY_FIELD[DEMONSTRATED], patient, [LEN]) == [
            'refractory_to_lenalidomide', 'prior_therapy', 'first_line_therapy']
        assert target_list_sources(
            BY_FIELD[ALL], _patient(prior_therapy='None'), [LEN]) == []

    def test_maintenance_is_shown_as_the_evidence_it_is(self):
        patient = _patient(
            prior_therapy='One line', first_line_therapy='unknown_regimen',
            supportive_therapies=[{'therapy': 'bortezomib_maintenance', 'date': None}],
            refractory_to_bortezomib=False)
        assert BY_FIELD[DEMONSTRATED].verdict(patient, [BOR]) is True
        assert 'supportive_therapies' in target_list_sources(BY_FIELD[DEMONSTRATED], patient, [BOR])


def test_every_code_has_an_answer():
    patient = _patient()
    for target_list in TARGET_LISTS:
        assert tuple(target_list.answers(patient)) == REFRACTORY_TARGET_CODES


def test_the_fill_in_list_names_the_answers():
    patient = _patient(**HISTORY)
    trial = TrialFactory(disease=MM, **{EXCLUDED: [LEN, BOR]})
    mapper = UserToTrialAttrsMapper()
    counts = dict.fromkeys(mapper.potential_attrs_to_check(patient), 1)
    rows = mapper.potential_attrs_for_trial(trial, counts=counts, patient_info=patient)

    assert {row['userAttributeName'] for row in rows
            if row['trialAttributeName'] == 'refractoryToExcluded'} == {'refractoryToLenalidomide'}


def test_the_options_cover_both_sides():
    options = ValueOptions().all_options()
    for target_list in TARGET_LISTS:
        codes = [o['value'] for o in options[
            AttributeNames.get_by_snake_case(target_list.trial_field)]['options']]
        own = [o['value'] for o in options[
            AttributeNames.get_by_snake_case(target_list.patient_field)]['options']]
        assert codes == list(REFRACTORY_TARGET_CODES)
        assert own == [*codes, 'none']
