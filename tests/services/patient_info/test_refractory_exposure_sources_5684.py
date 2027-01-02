"""cb#5684: how a record reaches the exposure code in EXACT.

EXACT builds the patient from a PROMOP row, an inline payload or a wrapped PROMOP record,
and each path drops or clears something. One rule holds for all of them: what was dropped
never reads as "this drug was never given", because that would match a trial which needs
the disease not to be refractory to it.
"""
import json
from types import SimpleNamespace

import pytest

from exact_matching.patient_info.refractory_exposure import (
    EXPOSED, NEVER_EXPOSED, UNKNOWN, refractory_target_exposure,
)
from exact_matching.patient_info.refractory_target_criteria import (
    TARGET_LISTS, target_list_missing_sources,
)
from exact_matching.patient_info.refractory_targets import (
    REFRACTORY_TARGET_CODES, REFRACTORY_TARGET_FIELDS, REFRACTORY_TARGETS,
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
            'disease': MM, 'therapy_lines_count': 1, 'first_line_therapy': 'Rd 5684'})
        exposure = refractory_target_exposure(patient)
        assert (exposure['lenalidomide'], exposure['bortezomib']) == (EXPOSED, NEVER_EXPOSED)

    @pytest.mark.parametrize('lines', [0, 1])
    def test_supportive_text_keeps_the_history_open(self, build, lines):
        row = {
            'disease': MM, 'therapy_lines_count': lines,
            'supportive_therapies': 'Bortezomib maintenance'}
        if lines:
            row['first_line_therapy'] = 'Rd 5684'
        assert NEVER_EXPOSED not in verdicts(build(row))

    @pytest.mark.parametrize('blank', [None, '', '  ', []])
    def test_no_supportive_therapy_does_not(self, build, blank):
        patient = build({'disease': MM, 'therapy_lines_count': 0, 'supportive_therapies': blank})
        assert verdicts(patient) == {NEVER_EXPOSED}

    def test_a_line_exact_cannot_name_keeps_the_history_open(self, build):
        # The count says "no lines" and the record names one.
        patient = build({
            'disease': MM, 'therapy_lines_count': 0, 'first_line_therapy': 'Something new'})
        assert verdicts(patient) == {UNKNOWN}

    def test_three_lines_need_the_count_of_the_record(self, build):
        row = {'disease': MM, 'first_line_therapy': 'Rd 5684', 'second_line_therapy': 'Rd 5684',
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
            'disease': MM, 'therapy_lines_count': 1, 'first_line_therapy': 'Anything',
            'first_line_therapy_id': 568401})
        exposure = refractory_target_exposure(patient)
        assert patient.first_line_therapy == '568401'
        assert (exposure['lenalidomide'], exposure['bortezomib']) == (EXPOSED, NEVER_EXPOSED)

    def test_a_concept_id_of_two_therapies_rules_nothing_out(self, build):
        TherapyFactory(code='rd_5684_twin', title='Rd twin', omop_concept_id=568401)
        patient = build({
            'disease': MM, 'therapy_lines_count': 1, 'first_line_therapy_id': 568401})
        assert verdicts(patient) == {UNKNOWN}

    def test_a_concept_id_nobody_has_rules_nothing_out(self, build):
        assert not Therapy.objects.filter(omop_concept_id=999999901).exists()
        patient = build({
            'disease': MM, 'therapy_lines_count': 1, 'first_line_therapy_id': 999999901})
        assert verdicts(patient) == {UNKNOWN}

    @pytest.mark.parametrize('recorded', [
        {'first_line_therapy': 'Rd'}, {'later_therapies': [{'therapy': 'Rd'}]}])
    def test_a_line_without_a_concept_keeps_the_history_open(self, build, recorded):
        patient = build({'disease': MM, 'therapy_lines_count': 0, **recorded})
        assert verdicts(patient) == {UNKNOWN}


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
    return _Record(**{'disease': MM, 'prior_therapy': 'None', **fields})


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
