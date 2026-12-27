"""
Tests for disease-aware therapyOutcome in /form-settings/ (#60 / #70 / #83, #6150).

Calling /form-settings/?disease=BC or ?disease=MCL downgrades the union
therapyOutcome enum to the 4-value RECIST / Cheson-Lugano subset
(CR / PR / SD / PD). MM sees the pre-existing IMWG enum plus the MM-only
Minimal Response (MR, cancerbot#6150). FL / CLL and the back-compat union
keep the six-value IMWG enum without MR. Without this override, BC or MCL
patients on a frontend that reads /form-settings/ therapyOutcome see
MM-specific IMWG categories (sCR / VGPR, and for MM MR) that don't
apply clinically. MRD moved out of outcomes into `mrdStatus` (cancerbot#6151).
"""
import pytest
from unittest.mock import MagicMock

from trials.api.trials_views import FormSettingsViewSet
from trials.services.value_options import ValueOptions


BC_OUTCOMES = {'CR', 'PR', 'SD', 'PD'}
BASE_OUTCOMES = {'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD'}
MM_OUTCOMES = BASE_OUTCOMES | {'MR'}


def _form_settings_response(disease_param):
    """Drive FormSettingsViewSet.list with a query-param request, bypass auth."""
    view = FormSettingsViewSet()
    mock_request = MagicMock()
    mock_request.query_params = {'disease': disease_param} if disease_param else {}
    return view.list(mock_request).data


class TestTherapyOutcomesByDiseaseCode:
    """Unit-level: per-disease subsetting in ValueOptions."""

    @pytest.mark.parametrize('code', ['BC', 'MCL'])
    def test_recist_diseases_return_four_value_subset(self, code):
        # BC uses RECIST, MCL uses Cheson 2014 / Lugano 2014 — both yield
        # the same 4-value CR/PR/SD/PD subset.
        result = ValueOptions().therapy_outcomes_by_disease_code(code)
        assert set(result.keys()) == BC_OUTCOMES
        assert 'MR' not in result

    def test_mm_gets_minimal_response(self):
        result = ValueOptions().therapy_outcomes_by_disease_code('MM')
        assert set(result.keys()) == MM_OUTCOMES
        assert result['MR'] == 'Minimal Response (MR)'

    @pytest.mark.parametrize('code', ['FL', 'CLL'])
    def test_other_imwg_diseases_exclude_mr(self, code):
        result = ValueOptions().therapy_outcomes_by_disease_code(code)
        assert set(result.keys()) == BASE_OUTCOMES
        assert 'MR' not in result

    def test_unknown_disease_falls_through_to_base_enum(self):
        result = ValueOptions().therapy_outcomes_by_disease_code('UNKNOWN')
        assert set(result.keys()) == BASE_OUTCOMES
        assert 'MR' not in result

    def test_empty_disease_code_excludes_mr(self):
        for empty in ('', None):
            result = ValueOptions().therapy_outcomes_by_disease_code(empty)
            assert set(result.keys()) == BASE_OUTCOMES
            assert 'MR' not in result

    @pytest.mark.parametrize('lower', ['bc', 'mcl'])
    def test_lowercase_disease_code_is_normalized(self, lower):
        # therapy_outcomes_by_disease_code uppercases the input.
        result = ValueOptions().therapy_outcomes_by_disease_code(lower)
        assert set(result.keys()) == BC_OUTCOMES

    def test_lowercase_mm_code_is_normalized(self):
        result = ValueOptions().therapy_outcomes_by_disease_code('mm')
        assert set(result.keys()) == MM_OUTCOMES


class TestFormSettingsTherapyOutcomeOverride:
    """Integration-level: FormSettingsViewSet.list substitutes therapyOutcome."""

    @pytest.mark.django_db
    def test_no_disease_param_returns_back_compat_enum_without_mr(self):
        data = _form_settings_response('')
        codes = [opt['value'] for opt in data['therapyOutcome']['options']]
        assert set(codes) == BASE_OUTCOMES
        assert 'MR' not in codes

    @pytest.mark.django_db
    @pytest.mark.parametrize('disease', ['breast cancer', 'mantle cell lymphoma'])
    def test_recist_diseases_downgrade_therapy_outcome(self, disease):
        data = _form_settings_response(disease)
        codes = [opt['value'] for opt in data['therapyOutcome']['options']]
        assert set(codes) == BC_OUTCOMES, \
            f'{disease!r} ?disease= must downgrade therapyOutcome to 4-value subset'

    @pytest.mark.django_db
    def test_mm_includes_mr_with_label(self):
        data = _form_settings_response('multiple myeloma')
        options = data['therapyOutcome']['options']
        assert {opt['value'] for opt in options} == MM_OUTCOMES
        labels = {opt['value']: opt['label'] for opt in options}
        assert labels['MR'] == 'Minimal Response (MR)'

    @pytest.mark.django_db
    @pytest.mark.parametrize('disease', [
        'follicular lymphoma',
        'chronic lymphocytic leukemia',
    ])
    def test_other_imwg_diseases_keep_base_enum_without_mr(self, disease):
        data = _form_settings_response(disease)
        options = data['therapyOutcome']['options']
        codes = [opt['value'] for opt in options]
        assert set(codes) == BASE_OUTCOMES
        assert 'MR' not in codes

    @pytest.mark.django_db
    @pytest.mark.parametrize('shortcode', ['MM', 'BC', 'FL', 'CLL', 'MCL'])
    def test_disease_shortcodes_route_through_override(self, shortcode):
        # _normalize_disease_code must accept every supported shortcode, not
        # just MM/BC/FL/CLL. Without MCL in the tuple, ?disease=MCL falls
        # through to disease_code='', the override block is skipped, and the
        # union therapyOutcome leaks out.
        data = _form_settings_response(shortcode)
        codes = [opt['value'] for opt in data['therapyOutcome']['options']]
        if shortcode in ('BC', 'MCL'):
            assert set(codes) == BC_OUTCOMES
        elif shortcode == 'MM':
            assert set(codes) == MM_OUTCOMES
        else:
            assert set(codes) == BASE_OUTCOMES

    @pytest.mark.django_db
    def test_mrd_status_options_are_published(self):
        data = _form_settings_response('')
        assert data['mrdStatus'] == {
            'options': [
                {'value': '', 'label': 'Unknown'},
                {'value': 'negative', 'label': 'Negative'},
                {'value': 'positive', 'label': 'Positive'},
            ]
        }

    @pytest.mark.django_db
    def test_per_disease_outcome_keys_still_present(self):
        # Sanity: the per-disease registry keys remain (they're what the
        # trial-detail layer at trial_attributes._DISEASE_TO_OUTCOME_KEY
        # consumes).
        data = _form_settings_response('')
        for key in ('therapyOutcomeMm', 'therapyOutcomeFl', 'therapyOutcomeBc',
                    'therapyOutcomeCll', 'therapyOutcomeMcl'):
            assert key in data, f'Missing {key} in form-settings response'
        assert {opt['value'] for opt in data['therapyOutcomeMm']['options']} == MM_OUTCOMES
        assert {opt['value'] for opt in data['therapyOutcome']['options']} == BASE_OUTCOMES
