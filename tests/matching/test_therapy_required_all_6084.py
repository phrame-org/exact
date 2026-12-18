"""cb#6084: "all of" required-therapy lists.

`therapies_required_all`, `therapy_types_required_all` and
`therapy_components_required_all` sit beside the existing any-of required lists.
A trial writes "prior IMiD and PI and anti-CD38" into the all-of column and keeps
"prior PI or IMiD" in the any-of column; the upper-level AND between the three
levels is unchanged. Both matching paths are covered here: the matcher verdict
(`attr_match_status`) and search (`filter_by_patient_info`), plus the potential
count and the SQL-vs-matcher equivalence.
"""
import pytest

from trials.models import (
    Therapy, TherapyComponent, TherapyComponentCategory,
    TherapyComponentCategoryConnection, TherapyComponentConnection, Trial,
)
from trials.services.matching import status_equivalence as se
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
from trials.services.user_to_trial_attrs_mapper import UserToTrialAttrsMapper
from tests.factories import TrialFactory

PI = 'proteasome_inhibitor'
IMID = 'immunomodulatory_drug_(imid)'
ANTI_CD38 = 'monoclonal_antibody_(anti_cd38)'
BORTEZOMIB = 'bortezomib'
LENALIDOMIDE = 'lenalidomide'
DARATUMUMAB = 'daratumumab'


def _regimen(code, components=()):
    """Create a regimen; each component is ``(code, [class codes])``."""
    therapy, _ = Therapy.objects.get_or_create(code=code, defaults={'title': code})
    for component_code, category_codes in components:
        component, _ = TherapyComponent.objects.get_or_create(
            code=component_code, defaults={'title': component_code})
        TherapyComponentConnection.objects.get_or_create(
            therapy=therapy, component=component)
        for category_code in category_codes:
            category, _ = TherapyComponentCategory.objects.get_or_create(
                code=category_code, defaults={'title': category_code})
            TherapyComponentCategoryConnection.objects.get_or_create(
                component=component, category=category)
    return therapy


@pytest.fixture
def vrd_vocabulary(db):
    """VRd = PI + IMiD; Dara-VRd adds an anti-CD38 class and daratumumab."""
    _regimen('vrd_6084', [
        (BORTEZOMIB, [PI]),
        (LENALIDOMIDE, [IMID]),
    ])
    _regimen('dara_vrd_6084', [
        (BORTEZOMIB, [PI]),
        (LENALIDOMIDE, [IMID]),
        (DARATUMUMAB, [ANTI_CD38]),
    ])
    _regimen('cy_bor_d_6084')


def _patient(*, prior_therapy='One line', first_line=None, second_line=None):
    return PatientInfo(
        disease='multiple myeloma', patient_age=60,
        prior_therapy=prior_therapy,
        first_line_therapy=first_line,
        second_line_therapy=second_line,
    )


def _verdict(trial, patient):
    return UserToTrialAttrMatcher(trial, patient).attr_match_status('first_line_therapy')


class TestMatcherVerdict:
    @pytest.mark.django_db
    def test_all_of_types_requires_every_class(self, vrd_vocabulary):
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_types_required_all=[PI, IMID, ANTI_CD38],
        )

        # VRd gives PI + IMiD, but no anti-CD38.
        assert _verdict(trial, _patient(first_line='vrd_6084')) == 'not_matched'
        # Dara-VRd gives all three.
        assert _verdict(trial, _patient(first_line='dara_vrd_6084')) == 'matched'

    @pytest.mark.django_db
    def test_any_of_types_keeps_its_overlap_semantics(self, vrd_vocabulary):
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_types_required=[PI, IMID, ANTI_CD38],
        )
        assert _verdict(trial, _patient(first_line='vrd_6084')) == 'matched'

    @pytest.mark.django_db
    def test_both_lists_together_require_any_of_and_all_of(self, vrd_vocabulary):
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_types_required=[PI],
            therapy_types_required_all=[IMID, ANTI_CD38],
        )
        assert _verdict(trial, _patient(first_line='vrd_6084')) == 'not_matched'
        assert _verdict(trial, _patient(first_line='dara_vrd_6084')) == 'matched'

    @pytest.mark.django_db
    def test_all_of_components_requires_every_drug(self, vrd_vocabulary):
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_components_required_all=[BORTEZOMIB, DARATUMUMAB],
        )
        assert _verdict(trial, _patient(first_line='vrd_6084')) == 'not_matched'
        assert _verdict(trial, _patient(first_line='dara_vrd_6084')) == 'matched'

    @pytest.mark.django_db
    def test_all_of_regimens_requires_every_regimen(self, vrd_vocabulary):
        trial = TrialFactory(
            disease='multiple myeloma',
            therapies_required_all=['vrd_6084', 'cy_bor_d_6084'],
        )
        one_line = _patient(prior_therapy='One line', first_line='vrd_6084')
        two_lines = _patient(prior_therapy='Two lines', first_line='vrd_6084',
                             second_line='cy_bor_d_6084')

        assert _verdict(trial, one_line) == 'not_matched'
        assert _verdict(trial, two_lines) == 'matched'

    @pytest.mark.django_db
    def test_empty_and_null_all_of_lists_are_no_constraint(self):
        empty = TrialFactory(disease='multiple myeloma', therapy_types_required_all=[])
        null = TrialFactory(disease='multiple myeloma')
        Trial.objects.filter(id=null.id).update(therapy_types_required_all=None)
        null.refresh_from_db()

        patient = _patient(first_line='vrd_6084')

        assert _verdict(empty, patient) == 'matched'
        assert _verdict(null, patient) == 'matched'

    @pytest.mark.django_db
    def test_unanswered_therapy_history_is_unknown_not_a_failure(self):
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_types_required_all=[PI, IMID],
        )
        patient = _patient(prior_therapy='One line', first_line=None)

        assert _verdict(trial, patient) == 'unknown'

    @pytest.mark.django_db
    def test_treatment_naive_patient_fails_an_exposure_requirement(self):
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_types_required_all=[PI, IMID],
        )
        patient = _patient(prior_therapy='None', first_line=None)

        assert _verdict(trial, patient) == 'not_matched'


class TestSearch:
    @pytest.mark.django_db
    def test_filter_by_patient_info_keeps_only_satisfied_all_of_lists(self, vrd_vocabulary):
        no_constraint = TrialFactory(disease='multiple myeloma')
        pi_only = TrialFactory(disease='multiple myeloma', therapy_types_required_all=[PI])
        triple = TrialFactory(
            disease='multiple myeloma',
            therapy_types_required_all=[PI, IMID, ANTI_CD38],
        )

        found, _ = Trial.objects.filter_by_patient_info(_patient(first_line='vrd_6084'))
        assert set(found) == {no_constraint, pi_only}

        found, _ = Trial.objects.filter_by_patient_info(_patient(first_line='dara_vrd_6084'))
        assert set(found) == {no_constraint, pi_only, triple}

    @pytest.mark.django_db
    def test_components_and_regimens_all_of_reach_search(self, vrd_vocabulary):
        components = TrialFactory(
            disease='multiple myeloma',
            therapy_components_required_all=[BORTEZOMIB, DARATUMUMAB],
        )
        regimens = TrialFactory(
            disease='multiple myeloma',
            therapies_required_all=['vrd_6084', 'cy_bor_d_6084'],
        )

        found, _ = Trial.objects.filter_by_patient_info(_patient(first_line='vrd_6084'))
        assert components not in found
        assert regimens not in found

        found, _ = Trial.objects.filter_by_patient_info(_patient(first_line='dara_vrd_6084'))
        assert components in found
        assert regimens not in found

    @pytest.mark.django_db
    def test_unknown_therapy_vocabulary_stays_unknown_on_both_paths(self):
        """A regimen code the vocabulary cannot resolve leaves the leg unknown;
        search must not filter it, matching the verdict (None vs [] distinction)."""
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_types_required_all=[PI],
        )
        patient = _patient(first_line='not_a_regimen_code_5013')

        assert _verdict(trial, patient) == 'unknown'
        found, _ = Trial.objects.filter_by_patient_info(patient)
        assert trial in found

    @pytest.mark.django_db
    def test_resolved_empty_components_reject_an_all_of_component_requirement(self):
        """A known regimen with no mapped components resolves to [], a definite
        miss: search must drop the trial exactly like the verdict does."""
        _regimen('componentless_regimen_6084')
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_components_required_all=[BORTEZOMIB],
        )
        patient = _patient(first_line='componentless_regimen_6084')

        assert _verdict(trial, patient) == 'not_matched'
        found, _ = Trial.objects.filter_by_patient_info(patient)
        assert trial not in found

    @pytest.mark.django_db
    def test_resolved_empty_types_reject_an_all_of_type_requirement(self):
        _regimen('uncategorised_regimen_6084', [('some_component', [])])
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_types_required_all=[PI],
        )
        patient = _patient(first_line='uncategorised_regimen_6084')

        assert _verdict(trial, patient) == 'not_matched'
        found, _ = Trial.objects.filter_by_patient_info(patient)
        assert trial not in found

    @pytest.mark.django_db
    def test_no_sql_matcher_divergence(self, vrd_vocabulary):
        TrialFactory(disease='multiple myeloma',
                     therapy_types_required_all=[PI, IMID, ANTI_CD38])
        TrialFactory(disease='multiple myeloma',
                     therapy_components_required_all=[BORTEZOMIB, DARATUMUMAB])
        TrialFactory(disease='multiple myeloma',
                     therapies_required_all=['vrd_6084', 'cy_bor_d_6084'])
        TrialFactory(disease='multiple myeloma')

        for patient in (
            _patient(first_line='vrd_6084'),
            _patient(first_line='dara_vrd_6084'),
            _patient(prior_therapy='None', first_line=None),
        ):
            assert se.compare(Trial.objects.all(), patient) == []


class TestWhitespaceAndShapes:
    @pytest.mark.django_db
    def test_whitespace_in_a_stored_therapy_code_agrees_on_all_paths(self, vrd_vocabulary):
        """Search strips patient codes; the verdict and row must do the same or a
        legacy `' vrd '` row is admitted by the list and rejected by the badge."""
        patient = _patient(first_line=' vrd_6084 ')
        trial = TrialFactory(disease='multiple myeloma', therapies_required_all=['vrd_6084'])

        assert _verdict(trial, patient) == 'matched'
        found, _ = Trial.objects.filter_by_patient_info(patient)
        assert trial in found
        row = UserToTrialAttrMatcher(trial, patient).therapy_related_things_match_status()[
            'therapiesRequiredAll']
        assert row['status'] == 'matched'
        assert any(value.startswith('**') for value in row['values'])

    @pytest.mark.django_db
    def test_whitespace_in_a_stored_code_still_drives_class_criteria(self, vrd_vocabulary):
        patient = _patient(first_line=' vrd_6084 ')

        pi_trial = TrialFactory(disease='multiple myeloma', therapy_types_required_all=[PI])
        cd38_trial = TrialFactory(disease='multiple myeloma', therapy_types_required_all=[ANTI_CD38])

        assert _verdict(pi_trial, patient) == 'matched'
        assert _verdict(cd38_trial, patient) == 'not_matched'

        found, _ = Trial.objects.filter_by_patient_info(patient)
        assert pi_trial in found
        assert cd38_trial not in found

    @pytest.mark.django_db
    def test_blank_only_history_is_a_miss_on_all_paths(self):
        patient = _patient(first_line='   ')
        trial = TrialFactory(disease='multiple myeloma', therapies_required_all=['vrd'])

        assert _verdict(trial, patient) == 'not_matched'
        found, _ = Trial.objects.filter_by_patient_info(patient)
        assert trial not in found

    @pytest.mark.django_db
    def test_a_bare_string_therapy_row_is_a_code(self):
        """CB stores bare codes as well as `{therapy: ...}` rows (#4951)."""
        patient = _patient(first_line=None)
        patient.later_therapies = ['vrd']
        trial = TrialFactory(disease='multiple myeloma', therapies_required=['vrd'])

        assert _verdict(trial, patient) == 'matched'

    @pytest.mark.django_db
    def test_unexpandable_vocabulary_is_unknown_on_the_row_too(self):
        patient = _patient(first_line='not_a_regimen_code_5013')
        trial = TrialFactory(disease='multiple myeloma', therapy_types_required_all=[PI])

        assert _verdict(trial, patient) == 'unknown'
        row = UserToTrialAttrMatcher(trial, patient).therapy_related_things_match_status()[
            'therapyTypesRequiredAll']
        assert row['status'] == 'unknown'

    @pytest.mark.django_db
    def test_omop_lane_does_not_apply_legacy_all_of_columns(self):
        from django.test import override_settings

        trial = TrialFactory(disease='multiple myeloma', therapies_required_all=['vrd'])
        with override_settings(EXACT_OMOP_THERAPY=True):
            kept = Trial.objects.filter(pk=trial.pk).eligible_for_required_and_excluded_lists(
                ['not-a-concept'], 'therapies_required', 'therapies_excluded',
                required_all_attr_name='therapies_required_all',
            )
        assert kept.filter(pk=trial.pk).exists()


class TestTrialDetailsConfig:
    def test_the_new_rows_have_labels_types_and_subforms(self):
        from trials.services.trial_details.configs import (
            ATTR_FALSE_VALUE_IS_BLANK, ATTR_LABEL_MAPPING,
            ATTR_TYPE_MAPPING, SUBFORM_ATTRS_MAPPING,
        )
        from types import SimpleNamespace

        assert ATTR_LABEL_MAPPING['therapiesRequiredAll'] == 'Therapies (All of)'
        assert ATTR_LABEL_MAPPING['relapsedOrRefractoryRequired'] == 'Relapsed or Refractory'
        assert ATTR_TYPE_MAPPING['therapiesRequiredAll'] == 'multiselect'
        assert ATTR_TYPE_MAPPING['urelapsedOrRefractory'] == 'tri_boolean'
        assert 'relapsedOrRefractoryRequired' in ATTR_FALSE_VALUE_IS_BLANK
        assert SUBFORM_ATTRS_MAPPING['relapsed_or_refractory'](
            SimpleNamespace(prior_therapy='One line')) == [
            'relapse_count', 'treatment_refractory_status']
        assert SUBFORM_ATTRS_MAPPING['relapsed_or_refractory'](
            SimpleNamespace(prior_therapy='None')) == []
        assert SUBFORM_ATTRS_MAPPING['therapies_required_all'] is not None


class TestPresentation:
    @pytest.mark.django_db
    def test_all_of_rows_are_offered_as_fill_ins(self, vrd_vocabulary):
        trial = TrialFactory(
            disease='multiple myeloma',
            therapy_types_required_all=[PI, IMID, ANTI_CD38],
        )
        attrs = UserToTrialAttrsMapper().potential_attrs_for_trial(
            trial, {'first_line_therapy': 1},
        )
        names = {item['trialAttributeName'] for item in attrs}
        assert 'therapyTypesRequiredAll' in names

    @pytest.mark.django_db
    def test_all_of_count_reads_an_empty_list_as_no_constraint(self):
        res = UserToTrialAttrsMapper().potential_attrs_to_check(
            patient_info=None, counts={'first_line_therapy': 1},
        )
        assert any("therapy_types_required_all = '[]'::jsonb" in sql
                   for sql in res.values())
