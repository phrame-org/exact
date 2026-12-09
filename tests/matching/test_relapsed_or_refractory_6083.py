"""cb#6083: trial "relapsed or refractory" as one combined requirement.

A trial whose wording is "relapsed or refractory" was stored as
`refractory_required`, so a relapsed, non-refractory patient was excluded. The
new flag answers exactly that combined criterion; the patient value is derived
from the two existing answers (relapse count + refractory status), so the
patient edits those sources, not this value.
"""
import pytest

from trials.models import Trial
from trials.services.matching import status_equivalence as se
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.patient_info.patient_info_attributes import PatientInfoAttributes
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
from trials.services.user_to_trial_attrs_mapper import UserToTrialAttrsMapper
from tests.factories import TrialFactory

PATIENT_ATTR = 'relapsed_or_refractory'
TRIAL_ATTR = 'relapsed_or_refractory_required'
RELAPSE = 'relapse_count'
STATUS = 'treatment_refractory_status'

DERIVATION_CASES = [
    ('relapsed', {RELAPSE: 2}, True),
    ('relapsed_one', {RELAPSE: 1}, True),
    ('refractory_primary', {STATUS: 'primaryRefractory'}, True),
    ('refractory_secondary', {STATUS: 'secondaryRefractory'}, True),
    ('refractory_multi', {STATUS: 'multiRefractory'}, True),
    # The legacy display labels are accepted by the refractory matcher and are
    # still present in production rows.
    ('refractory_legacy_label', {STATUS: 'Primary Refractory'}, True),
    ('no_relapse_and_not_refractory', {RELAPSE: 0, STATUS: 'notRefractory'}, False),
    ('legacy_not_refractory', {RELAPSE: 0, STATUS: 'Not Refractory (progression halted)'}, False),
    ('no_relapse_only', {RELAPSE: 0}, None),
    ('not_refractory_only', {STATUS: 'notRefractory'}, None),
    ('never_asked', {}, None),
    # The profile disables both sources with no prior therapy; stale answers
    # must not survive into the combined verdict.
    ('no_prior_therapy', {'prior_therapy': 'None', RELAPSE: 2}, False),
]

#: The same states drive the verdict and the search, so a change to one path
#: cannot pass by testing only the other.
MATCH_CASES = [
    ('relapsed', {RELAPSE: 1}, 'matched', True),
    ('refractory_code', {STATUS: 'primaryRefractory'}, 'matched', True),
    ('refractory_multi', {STATUS: 'multiRefractory'}, 'matched', True),
    ('refractory_legacy_label', {STATUS: 'Primary Refractory'}, 'matched', True),
    ('relapsed_not_refractory', {RELAPSE: 2, STATUS: 'notRefractory'}, 'matched', True),
    ('confirmed_no', {RELAPSE: 0, STATUS: 'notRefractory'}, 'not_matched', False),
    ('no_relapse_only', {RELAPSE: 0}, 'unknown', True),
    ('never_asked', {}, 'unknown', True),
]


def _patient(**answers):
    values = {
        'disease': 'multiple myeloma',
        'patient_age': 60,
        'relapse_count': None,
        'treatment_refractory_status': None,
        **answers,
    }
    return PatientInfo(**values)


def _verdict(trial, patient):
    return UserToTrialAttrMatcher(trial, patient).attr_match_status(PATIENT_ATTR)


def _search(patient):
    return set(Trial.objects.filter_by_patient_info(patient)[0].values_list('id', flat=True))


def _sql_status(trial, patient):
    """The verdict the trial list shows, computed the way the list computes it."""
    base = Trial.objects.filter(id=trial.id)
    kept, _traces = base.filter_by_patient_info(patient)
    if not kept.filter(id=trial.id).exists():
        return 'not_eligible'
    annotated = kept.with_potential_attrs_count(patient).filter(id=trial.id).first()
    return 'eligible' if (annotated.potential_attrs_count or 0) == 0 else 'potential'


class TestRelapsedOrRefractoryDerivation:
    @pytest.mark.django_db
    @pytest.mark.parametrize(
        'label, answers, expected', DERIVATION_CASES, ids=[c[0] for c in DERIVATION_CASES],
    )
    def test_property(self, label, answers, expected):
        patient = _patient(**answers)

        assert PatientInfoAttributes(patient).relapsed_or_refractory is expected
        assert patient.relapsed_or_refractory is expected


class TestRelapsedOrRefractoryMatching:
    @pytest.mark.django_db
    @pytest.mark.parametrize(
        'label, answers, expected, included',
        MATCH_CASES, ids=[c[0] for c in MATCH_CASES],
    )
    def test_verdict_and_search(self, label, answers, expected, included):
        patient = _patient(**answers)
        trial = TrialFactory(disease='multiple myeloma', **{TRIAL_ATTR: True})

        assert _verdict(trial, patient) == expected
        assert (trial.id in _search(patient)) is included
        assert _sql_status(trial, patient) == UserToTrialAttrMatcher(
            trial, patient).trial_match_status()

    @pytest.mark.django_db
    @pytest.mark.parametrize('flag', [None, False])
    def test_trial_without_the_requirement_does_not_gate(self, flag):
        patient = _patient(**{RELAPSE: 0, STATUS: 'notRefractory'})
        trial = TrialFactory(disease='multiple myeloma', **{TRIAL_ATTR: flag})

        assert _verdict(trial, patient) == 'matched'
        assert trial.id in _search(patient)

    @pytest.mark.django_db
    def test_disease_scope_ignores_the_criterion_for_other_diseases(self):
        patient = _patient(**{RELAPSE: 0, STATUS: 'notRefractory'})
        patient.disease = 'breast cancer'
        trial = TrialFactory(disease='breast cancer', **{TRIAL_ATTR: True})

        assert Trial.objects.filter_by_patient_info(patient)[0].filter(pk=trial.pk).exists()
        assert UserToTrialAttrMatcher(trial, patient).trial_match_status() == 'eligible'

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        'label, answers, _expected, _included',
        MATCH_CASES, ids=[c[0] for c in MATCH_CASES],
    )
    def test_sql_and_matcher_agree(self, label, answers, _expected, _included):
        TrialFactory(disease='multiple myeloma', **{TRIAL_ATTR: True})
        TrialFactory(disease='multiple myeloma')
        patient = _patient(**answers)
        assert se.compare(Trial.objects.all(), patient) == []


class TestRelapsedOrRefractoryPresentation:
    @pytest.mark.django_db
    def test_counts_offer_the_two_sources(self):
        patient = _patient()
        trial = TrialFactory(disease='multiple myeloma', **{TRIAL_ATTR: True})

        attrs = UserToTrialAttrsMapper().potential_attrs_for_trial(
            trial, counts={PATIENT_ATTR: 1}, patient_info=patient,
        )

        assert {item['userAttributeName'] for item in attrs} == {
            'relapseCount', 'treatmentRefractoryStatus',
        }
