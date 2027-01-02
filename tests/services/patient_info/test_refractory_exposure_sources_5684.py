"""cb#5684: how a record reaches the exposure code in EXACT.

EXACT builds the patient from a PROMOP row, an inline payload or a wrapped PROMOP record,
and each path drops or clears something. One rule holds for all of them: what was dropped
never reads as "this drug was never given", because that would match a trial which needs
the disease not to be refractory to it.
"""
import csv
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.db import connection

from exact_matching.patient_info.refractory_exposure import (
    DRUG_BY_INGREDIENT_ID, EXPOSED, NEVER_EXPOSED, UNKNOWN, refractory_target_exposure,
)
from exact_matching.patient_info.refractory_target_criteria import (
    TARGET_LISTS, _exposure, target_list_missing_sources,
)
from exact_matching.patient_info.refractory_targets import (
    REFRACTORY_DRUGS, REFRACTORY_TARGET_CODES, REFRACTORY_TARGET_FIELDS, REFRACTORY_TARGETS,
)
from exact_matching.patient_record import PatientRecordSurface
from exact_matching.request_evaluation import AttributeResult, TrialResult
from tests.factories import TherapyFactory, TrialFactory
from trials.models import Therapy, TherapyComponent, Trial
from trials.services.matching.typed_runtime import attribute_counts, missing_attributes
from trials.services.patient_info import promop_adapter
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.patient_info.promop_adapter import (
    build_patient_info_from_promop_row, normalize_promop_row,
)
from trials.services.patient_info.resolve import _build_in_memory
from trials.services.trial_details.trial_attributes import TrialAttributes
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher

pytestmark = pytest.mark.django_db

MM = 'multiple myeloma'
CONFIRMED = {'disease': MM, 'therapy_history_complete': True}
ANY = next(item for item in TARGET_LISTS if item.trial_field == 'not_refractory_to_any')
REQUIRED = next(item for item in TARGET_LISTS if item.trial_field == 'refractory_to_required_all')


@pytest.fixture(autouse=True)
def regimen():
    """Rd with both spellings a record can use: the code and the concept_id."""
    therapy = TherapyFactory(code='rd_5684', title='Rd 5684', omop_concept_id=568401)
    therapy.components.add(TherapyComponent.objects.get(code='lenalidomide'))
    return therapy


def verdicts(patient):
    return set(refractory_target_exposure(patient).values())


def round_trip(row):
    """The federated host posts the normalized row back as an inline payload."""
    return _build_in_memory(json.loads(json.dumps(normalize_promop_row(dict(row)))), strict=True)


BUILDERS = pytest.mark.parametrize(
    'build', [build_patient_info_from_promop_row, round_trip], ids=['person', 'federated'])


@BUILDERS
class TestPromopRow:
    @pytest.fixture(autouse=True)
    def therapy_mode(self, settings, monkeypatch):
        settings.EXACT_OMOP_THERAPY = False
        # The seeded catalog has ambiguous titles, which the real resolver refuses.
        codes = {'Rd 5684': 'rd_5684', 'rd_5684': 'rd_5684'}
        monkeypatch.setattr(promop_adapter, 'resolve_therapy_code', codes.get)

    def test_a_readable_history_is_closed(self, build):
        patient = build({
            **CONFIRMED, 'therapy_lines_count': 1, 'first_line_therapy': 'Rd 5684'})
        exposure = refractory_target_exposure(patient)
        assert (exposure['lenalidomide'], exposure['bortezomib']) == (EXPOSED, NEVER_EXPOSED)

    @pytest.mark.parametrize('lines', [0, 1])
    def test_supportive_text_keeps_the_history_open(self, build, lines):
        row = {
            **CONFIRMED, 'therapy_lines_count': lines,
            'supportive_therapies': 'Bortezomib maintenance'}
        if lines:
            row['first_line_therapy'] = 'Rd 5684'
        assert NEVER_EXPOSED not in verdicts(build(row))

    @pytest.mark.parametrize('blank', [None, '', '  ', []])
    def test_no_supportive_therapy_does_not(self, build, blank):
        patient = build({**CONFIRMED, 'therapy_lines_count': 0, 'supportive_therapies': blank})
        assert verdicts(patient) == {NEVER_EXPOSED}

    def test_a_line_exact_cannot_name_keeps_the_history_open(self, build):
        # The count says "no lines" and the record names one.
        patient = build({
            **CONFIRMED, 'therapy_lines_count': 0, 'first_line_therapy': 'Something new'})
        assert verdicts(patient) == {UNKNOWN}

    def test_three_lines_need_the_count_of_the_record(self, build):
        row = {**CONFIRMED, 'first_line_therapy': 'Rd 5684', 'second_line_therapy': 'Rd 5684',
               'later_therapies': [{'therapy': 'rd_5684'}]}
        assert refractory_target_exposure(
            build({**row, 'therapy_lines_count': 3}))['bortezomib'] == NEVER_EXPOSED
        assert refractory_target_exposure(
            build({**row, 'therapy_lines_count': 4}))['bortezomib'] == UNKNOWN


@BUILDERS
class TestPromopRowUnderOmop:
    @pytest.fixture(autouse=True)
    def therapy_mode(self, settings):
        settings.EXACT_OMOP_THERAPY = True

    def test_a_concept_id_is_read_as_its_therapy(self, build):
        patient = build({
            **CONFIRMED, 'therapy_lines_count': 1, 'first_line_therapy': 'Anything',
            'first_line_therapy_id': 568401})
        exposure = refractory_target_exposure(patient)
        assert patient.first_line_therapy == '568401'
        assert (exposure['lenalidomide'], exposure['bortezomib']) == (EXPOSED, NEVER_EXPOSED)

    def test_a_concept_id_of_two_therapies_rules_nothing_out(self, build):
        TherapyFactory(code='rd_5684_twin', title='Rd twin', omop_concept_id=568401)
        patient = build({
            **CONFIRMED, 'therapy_lines_count': 1, 'first_line_therapy_id': 568401})
        assert verdicts(patient) == {UNKNOWN}

    def test_a_concept_id_nobody_has_rules_nothing_out(self, build):
        assert not Therapy.objects.filter(omop_concept_id=999999901).exists()
        patient = build({
            **CONFIRMED, 'therapy_lines_count': 1, 'first_line_therapy_id': 999999901})
        assert verdicts(patient) == {UNKNOWN}

    @pytest.mark.parametrize('recorded', [
        {'first_line_therapy': 'Rd'}, {'later_therapies': [{'therapy': 'Rd'}]}])
    def test_a_line_without_a_concept_keeps_the_history_open(self, build, recorded):
        patient = build({**CONFIRMED, 'therapy_lines_count': 0, **recorded})
        assert verdicts(patient) == {UNKNOWN}

    def test_a_later_line_lost_with_its_concept_keeps_the_history_open(self, build):
        row = {
            **CONFIRMED, 'therapy_lines_count': 3, 'first_line_therapy_id': 568401,
            'second_line_therapy_id': 568401, 'later_therapy_ids': [568401],
            # PROMOP repeats the name of the first later line here, without a concept_id.
            'later_therapy': 'Rd'}
        one = [{'therapy': 'Rd', 'concept_id': 568401}]
        for rows, expected in (
                (one, NEVER_EXPOSED), ('Rd', NEVER_EXPOSED),
                ([*one, {'therapy': '', 'date': None}], NEVER_EXPOSED),
                ([*one, {'therapy': 'Something new'}], UNKNOWN)):
            exposure = refractory_target_exposure(build({**row, 'later_therapies': rows}))
            assert exposure['bortezomib'] == expected

    def test_a_later_name_without_any_concept_is_not_forgotten(self, build):
        patient = build({
            **CONFIRMED, 'therapy_lines_count': 2, 'first_line_therapy_id': 568401,
            'second_line_therapy_id': 568401, 'later_therapy': 'Dara-Rd'})
        assert refractory_target_exposure(patient)['daratumumab'] == UNKNOWN

    @pytest.mark.parametrize('recorded, closed', [
        ([], True), ('[]', True), (None, True), ('', True),
        ('false', False), ('0', False), ('Rd', False)])
    def test_only_an_empty_later_list_loses_nothing(self, build, recorded, closed):
        patient = build({**CONFIRMED, 'therapy_lines_count': 0, 'later_therapies': recorded})
        assert verdicts(patient) == ({NEVER_EXPOSED} if closed else {UNKNOWN})


class TestInlinePayload:
    @pytest.mark.parametrize('supportive, closed', [
        ([], True),
        (None, True),
        ('', True),
        ([{'therapy': 'ivig'}], True),
        ("[{'therapy': 'ivig', 'date': None}]", True),
        ([None, ''], True),
        ('Bortezomib maintenance', False),
        ([{'therapy': 'ivig'}, 42], False),
        ({'therapy_0': 'bortezomib_maintenance'}, False),
        ('{"therapy_0": "bortezomib_maintenance"}', False),
    ], ids=str)
    def test_what_the_builder_drops_keeps_the_history_open(self, supportive, closed):
        patient = _build_in_memory({
            'disease': MM, 'priorTherapy': 'None', 'supportiveTherapies': supportive})
        assert verdicts(patient) == ({NEVER_EXPOSED} if closed else {UNKNOWN})

    @pytest.mark.parametrize('answers, named', [
        ({'stem_cell_transplant_history': ['completedASCT']}, ['stem_cell_transplant_history']),
        ({'supportive_therapies': [{'therapy': 'lenalidomide_maintenance'}]},
         ['supportive_therapies']),
        ({'supportive_therapy_date': '2026-01-05'}, ['supportive_therapy_date']),
        ({'first_line_therapy': 'rd_5684'}, []),
    ])
    def test_what_normalization_clears_still_contradicts_no_prior_therapy(self, answers, named):
        patient = _build_in_memory({'disease': MM, 'prior_therapy': 'None', **answers})

        assert patient.supportive_therapies == [] and patient.first_line_therapy is None
        assert verdicts(patient) == {UNKNOWN}
        trial = TrialFactory(disease=MM, not_refractory_to_any=['bortezomib'])
        matcher = UserToTrialAttrMatcher(trial, patient)
        assert matcher.attr_match_status(ANY.patient_field) == 'unknown'
        assert target_list_missing_sources(
            ANY, patient, ['bortezomib']) == ['prior_therapy', *named]

    def test_no_prior_therapy_clears_the_answers(self):
        answers = dict.fromkeys(REFRACTORY_TARGET_FIELDS, True)
        kept = _build_in_memory({'disease': MM, 'prior_therapy': 'One line', **answers})
        cleared = _build_in_memory({'disease': MM, 'prior_therapy': 'None', **answers})
        assert {getattr(kept, field) for field in REFRACTORY_TARGET_FIELDS} == {True}
        assert {getattr(cleared, field) for field in REFRACTORY_TARGET_FIELDS} == {None}

    def test_the_answers_arrive_in_both_spellings(self):
        payload = {target.wire_key: False for target in REFRACTORY_TARGETS}
        patient = _build_in_memory({'disease': MM, **payload})
        assert {getattr(patient, field) for field in REFRACTORY_TARGET_FIELDS} == {False}
        patient = _build_in_memory({'disease': MM, 'refractory_to_pi': 1})
        assert patient.refractory_to_pi is True


class _Surface(PatientRecordSurface):
    _meta = PatientInfo._meta


class _Record:
    """PROMOP-shaped record: unset columns read as None."""

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return None


def _record(**fields):
    return _Record(**{**CONFIRMED, 'prior_therapy': 'None', **fields})


class TestPatientRecordSurface:
    def test_hidden_supportive_therapies_keep_the_history_open(self):
        assert verdicts(_Surface(_record())) == {NEVER_EXPOSED}
        assert verdicts(_Surface(_record(supportive_therapies=''))) == {NEVER_EXPOSED}
        surface = _Surface(_record(supportive_therapies='Bortezomib maintenance'))
        assert surface.supportive_therapies is None
        assert verdicts(surface) == {UNKNOWN}

    def test_a_record_without_the_answers_is_unknown(self):
        """PROMOP does not store them yet: no trial may be excluded or matched by that."""
        surface = _Surface(_record(prior_therapy=None))
        for target_list in TARGET_LISTS:
            assert set(target_list.answers(surface).values()) == {None}
        trial = TrialFactory(disease=MM, refractory_to_required_all=['pi'])
        assert trial in Trial.objects.filter_by_patient_info(surface)[0]


def _surface(row):
    lines = {0: 'None', 1: 'One line', 2: 'Two lines'}.get(
        row['therapy_lines_count'], 'More than two lines of therapy')
    return _Surface(_Record(**{**row, 'prior_therapy': lines}))


@pytest.mark.parametrize(
    'build', [build_patient_info_from_promop_row, round_trip, _surface],
    ids=['person', 'federated', 'surface'])
@pytest.mark.parametrize('omop', [False, True], ids=['legacy', 'omop'])
class TestEveryPathReadsTheRecordTheSameWay:
    @pytest.fixture(autouse=True)
    def therapy_mode(self, settings, omop, monkeypatch, build):
        settings.EXACT_OMOP_THERAPY = omop
        monkeypatch.setattr(promop_adapter, 'resolve_therapy_code', {'rd_5684': 'rd_5684'}.get)

    def history(self, lines):
        """A confirmed history of that many lines in the spelling of both modes."""
        row = {**CONFIRMED, 'therapy_lines_count': lines}
        for line in ('first_line', 'second_line')[:lines]:
            row.update({f'{line}_therapy': 'rd_5684', f'{line}_therapy_id': 568401})
        if lines == 3:
            row.update({
                'later_therapies': [{'therapy': 'rd_5684', 'concept_id': 568401}],
                'later_therapy_ids': [568401]})
        if lines:
            # The ingredient with other levels of the same drug, as PROMOP lists them.
            row['therapy_component_ids'] = [19026972, 35803149, 19122473]
        return row

    def test_a_confirmed_history_is_closed(self, build, omop):
        for lines in range(4):
            exposure = refractory_target_exposure(build(self.history(lines)))
            assert exposure['daratumumab'] == NEVER_EXPOSED, lines
            assert exposure['lenalidomide'] == (EXPOSED if lines else NEVER_EXPOSED)

    @pytest.mark.parametrize('flag', [None, False, 'absent'])
    def test_an_unconfirmed_history_is_not(self, build, omop, flag):
        for lines in range(4):
            row = {**self.history(lines), 'therapy_history_complete': flag}
            if flag == 'absent':
                del row['therapy_history_complete']
            assert NEVER_EXPOSED not in verdicts(build(row)), lines

    def test_a_listed_drug_was_given_whatever_the_regimen_says(self, build, omop):
        row = {**self.history(1), 'therapy_component_ids': [19026972, 35605744]}
        exposure = refractory_target_exposure(build(row))
        assert exposure['daratumumab'] == exposure['anti_cd38'] == EXPOSED
        assert exposure['bortezomib'] == NEVER_EXPOSED

    def test_a_listed_drug_contradicts_no_prior_therapy(self, build, omop):
        exposure = refractory_target_exposure(
            build({**self.history(0), 'therapy_component_ids': [35605744]}))
        assert (exposure['daratumumab'], exposure['bortezomib']) == (EXPOSED, UNKNOWN)


@pytest.mark.parametrize('extra', [
    {'second_line_therapy': 'rd_5684'}, {'second_line_outcome': 'PD'},
    {'second_line_mrd_status': 'negative'}, {'later_date': '2026-01-05'},
    {'later_therapies': [{'therapy': 'rd_5684'}]}], ids=str)
def test_an_inline_line_beyond_the_count_keeps_the_history_open(extra):
    """Normalization clears such a line, so it must be seen before that."""
    history = {'disease': MM, 'prior_therapy': 'One line', 'first_line_therapy': 'rd_5684'}
    assert refractory_target_exposure(_build_in_memory(history))['bortezomib'] == NEVER_EXPOSED
    empty_rows = {'later_therapies': [{'therapy': '', 'date': None}]}
    assert refractory_target_exposure(
        _build_in_memory({**history, **empty_rows}))['bortezomib'] == NEVER_EXPOSED
    assert refractory_target_exposure(
        _build_in_memory({**history, **extra}))['bortezomib'] == UNKNOWN


@pytest.mark.parametrize('trace', [
    'therapy_history_complete', 'first_line_end_date', 'first_line_therapy_id',
    'later_therapy_ids', 'later_component_ids', '_promop_therapy_lines_count'])
def test_a_field_only_promop_has_marks_an_inline_history_as_unconfirmed(trace):
    history = {'disease': MM, 'prior_therapy': 'None', trace: None}
    assert verdicts(_build_in_memory(history)) == {UNKNOWN}
    confirmed = {**history, 'therapy_history_complete': True}
    assert verdicts(_build_in_memory(confirmed)) == {NEVER_EXPOSED}


@pytest.mark.parametrize('change', [
    {'therapy_component_ids': [19026972]}, {'therapy_history_complete': None}], ids=str)
def test_a_changed_record_is_read_again(change):
    record = _record()
    surface = _Surface(record)
    assert set(_exposure(surface).values()) == {NEVER_EXPOSED}
    record.__dict__.update(change)
    assert NEVER_EXPOSED not in _exposure(surface).values()


@pytest.mark.parametrize(
    'ids', [5, 'x', {'a': 1}, [None], [True], [[1]], [1.5], ['a\x00b'], ['9' * 5000]], ids=ascii)
def test_an_unreadable_component_list_keeps_the_history_open(ids):
    patient = PatientInfo(disease=MM, prior_therapy='None', therapy_component_ids=ids)
    assert verdicts(patient) == {UNKNOWN}
    patient.therapy_component_ids = []
    assert verdicts(patient) == {NEVER_EXPOSED}


def test_a_component_list_can_be_a_tuple():
    patient = PatientInfo(disease=MM, prior_therapy='One line', therapy_component_ids=(35605744,))
    assert refractory_target_exposure(patient)['daratumumab'] == EXPOSED


def test_every_drug_has_the_ingredient_of_the_crosswalk():
    path = Path(__file__).parents[3] / 'docs/omop/mapping/therapy_omop_mapping.csv'
    with path.open(newline='') as file:
        crosswalk = {
            row['cb_code']: int(row['omop_concept_id']) for row in csv.DictReader(file)
            if row['level'] == 'component' and row['omop_concept_id']}
    assert {code: concept_id for concept_id, code in DRUG_BY_INGREDIENT_ID.items()} == {
        drug.code: crosswalk[drug.code] for drug in REFRACTORY_DRUGS}


@pytest.mark.parametrize('prior_therapy', ['None', 'One line'])
def test_a_cancerbot_patient_needs_no_confirmation(prior_therapy):
    """CancerBot sends these three line dates too and has no `therapy_history_complete`."""
    lines = {'first_line_therapy': 'rd_5684'} if prior_therapy == 'One line' else {}
    patient = _build_in_memory({
        'disease': MM, 'prior_therapy': prior_therapy, **lines, 'first_line_start_date': None,
        'first_line_progression_date': None, 'later_start_date': None})
    assert refractory_target_exposure(patient)['bortezomib'] == NEVER_EXPOSED


@pytest.mark.parametrize('therapy', ['a\x00b', '\ud800', 123456, '9' * 5000], ids=ascii)
def test_a_therapy_the_database_refuses_rules_nothing_out(therapy):
    patient = _build_in_memory(
        {'disease': MM, 'prior_therapy': 'One line', 'first_line_therapy': therapy})
    assert verdicts(patient) == {UNKNOWN}


@pytest.mark.parametrize('marker, kept', [
    (5, None), ('later_therapies', None), ({'a': 1}, None), ([['x']], None), ([1, 'a'], ['a'])])
def test_a_malformed_marker_does_not_break_the_row(marker, kept):
    row = normalize_promop_row({**CONFIRMED, '_unread_therapy_columns': marker})
    assert row.get('_unread_therapy_columns') == kept


@pytest.mark.parametrize('value', ['null', '"lenalidomide"', '5', '{}'])
def test_one_malformed_trial_list_does_not_break_the_counts(value):
    trial = TrialFactory(disease=MM)
    with connection.cursor() as cursor:
        cursor.execute(
            f'UPDATE trials_trial SET {ANY.trial_field} = %s::jsonb WHERE id = %s',
            [value, trial.pk])
    patient = PatientInfo(disease=MM, prior_therapy='One line')
    assert trial.pk in {item.pk for item in Trial.objects.with_potential_attrs_count(patient)}


def test_typed_runtime_asks_for_the_answers_the_trial_needs():
    patient = _build_in_memory({'disease': MM, 'prior_therapy': 'One line'})
    trial = TrialFactory(disease=MM, refractory_to_required_all=['pi', 'lenalidomide'])
    result = TrialResult(
        trial_id=trial.pk, context_id='ctx', status='potential', score=None,
        attributes=(AttributeResult(REQUIRED.patient_field, 'patient_unknown'),), criteria=())
    evaluation = SimpleNamespace(patient_info=patient, result_for=lambda trial_id: result)
    counts = attribute_counts([trial], evaluation)

    rows = missing_attributes(result, counts, patient, trial=trial)
    assert [(row['trialAttributeName'], row['userAttributeName'], row['count']) for row in rows] == [
        ('refractoryToRequiredAll', 'refractoryToPi', 1),
        ('refractoryToRequiredAll', 'refractoryToLenalidomide', 1)]


def test_a_subform_answer_says_whether_an_edit_survives():
    trial = TrialFactory(disease=MM, refractory_to_required_all=['pi'])
    patient = PatientInfo(disease=MM, prior_therapy='One line')
    entry, = TrialAttributes(trial, patient_info=patient).get_user_subform_attrs()[
        REQUIRED.patient_field]
    assert entry['upatientField'] == 'refractory_to_pi'
    assert entry['upatientRecomputed'] is False
    assert [option['label'] for option in entry['options']] == ['Yes', 'No', 'Unknown']


def test_every_target_has_a_patient_column():
    fields = {field.name for field in PatientInfo._meta.get_fields()}
    assert set(REFRACTORY_TARGET_FIELDS) <= fields
    assert len(REFRACTORY_TARGET_CODES) == 11
