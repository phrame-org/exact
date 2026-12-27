"""cancerbot#6151: MRD status is a separate per-line attribute, not an outcome.

Ported from CancerBot PR #6339. The three per-line fields live on PatientInfo
and its patient surface; ValueOptions offers ``mrdStatus`` separately and no
longer offers MRD among the therapy outcomes; the refractory formula reads a
non-blank ``*_mrd_status`` only as evidence that the line was received and
never as a response or refractory verdict.
"""
import json

import pytest
from rest_framework.renderers import JSONRenderer

from trials.api.patient_info_serializers import (
    GraphPatientInfoSerializer,
    PatientInfoSerializer,
)
from trials.models import Trial
from trials.services.patient_info.field_domains import (
    MRD_STATUS,
    MRD_STATUS_FIELDS,
)
from trials.services.patient_info.normalize import (
    AUTHORABLE_LINE_PARTS,
    normalize_patient_info,
    recompute_note,
    therapy_line_is_authorable,
)
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.patient_info.patient_info_attributes import PatientInfoAttributes
from trials.services.patient_info.promop_adapter import (
    build_patient_info_from_promop_row,
    normalize_promop_row,
)
from trials.services.patient_info.resolve import (
    MalformedPatientValue,
    _build_in_memory,
)
from trials.services.patient_info.treatment_refractory_status import (
    LEGACY_MRD_OUTCOMES,
    NO_RESPONSE_OUTCOMES,
    treatment_refractory_status_for,
)
from trials.services.trial_details.configs import (
    ATTR_DEPS_MAPPING,
    ATTR_LABEL_MAPPING,
)
from trials.services.trial_details.trial_attributes import TrialAttributes
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
from trials.services.value_options import ValueOptions
from tests.factories import TrialFactory

pytestmark = pytest.mark.django_db

LEGACY_LABEL = 'Minimal Residual Disease (MRD) Negativity'
MRD_OPTIONS = [
    {'value': '', 'label': 'Unknown'},
    {'value': 'negative', 'label': 'Negative'},
    {'value': 'positive', 'label': 'Positive'},
]


def test_domain_and_options_share_one_declaration():
    assert MRD_STATUS == {'negative': 'Negative', 'positive': 'Positive'}
    assert MRD_STATUS_FIELDS == (
        'first_line_mrd_status',
        'second_line_mrd_status',
        'later_mrd_status',
    )
    assert ValueOptions().mrd_statuses == {
        '': 'Unknown', 'negative': 'Negative', 'positive': 'Positive',
    }


def test_value_options_remove_mrd_from_outcomes_and_publish_mrd_status():
    options = ValueOptions()

    assert options.cache_key() == 'ValueOptions.all_options.v13'
    assert 'MRD' not in options.therapy_outcomes
    assert LEGACY_LABEL not in options.therapy_outcomes.values()
    assert 'MR' in options.therapy_outcomes

    all_options = options.get_all_options()
    assert all_options['mrdStatus'] == {'options': MRD_OPTIONS}
    for key in ('therapyOutcome', 'therapyOutcomeMm', 'therapyOutcomeFl',
                'therapyOutcomeBc', 'therapyOutcomeCll', 'therapyOutcomeMcl'):
        values = [option['value'] for option in all_options[key]['options']]
        assert 'MRD' not in values, key


@pytest.mark.parametrize('code, expected', [
    ('BC', {'CR', 'PR', 'SD', 'PD'}),
    ('MCL', {'CR', 'PR', 'SD', 'PD'}),
    ('MM', {'CR', 'sCR', 'VGPR', 'PR', 'MR', 'SD', 'PD'}),
    ('FL', {'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD'}),
    ('CLL', {'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD'}),
    ('UNKNOWN', {'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD'}),
    ('', {'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD'}),
    (None, {'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD'}),
])
def test_therapy_outcomes_by_disease_never_offer_mrd(code, expected):
    result = ValueOptions().therapy_outcomes_by_disease_code(code)
    assert set(result) == expected
    assert 'MRD' not in result


def test_patient_info_declares_mrd_fields_and_serializers_emit_them():
    fields = {field.name: field for field in PatientInfo._meta.get_fields()}
    for field in MRD_STATUS_FIELDS:
        assert field in fields
        assert fields[field].default is None
        assert fields[field].choices == [
            ('', 'Unknown'), ('negative', 'Negative'), ('positive', 'Positive'),
        ]

    patient = PatientInfo(
        disease='multiple myeloma',
        first_line_mrd_status='negative',
        second_line_mrd_status='positive',
        later_mrd_status='',
    )
    for serializer in (PatientInfoSerializer, GraphPatientInfoSerializer):
        data = serializer(patient).data
        assert data['first_line_mrd_status'] == 'negative'
        assert data['second_line_mrd_status'] == 'positive'
        assert data['later_mrd_status'] == ''


def test_inline_patient_payload_round_trips_mrd_status():
    payload = {
        'disease': 'multiple myeloma',
        'priorTherapy': 'More than two lines of therapy',
        'firstLineMrdStatus': 'negative',
        'secondLineMrdStatus': 'positive',
        'laterMrdStatus': '',
    }
    patient = _build_in_memory(json.loads(JSONRenderer().render(payload)), strict=True)

    assert patient.first_line_mrd_status == 'negative'
    assert patient.second_line_mrd_status == 'positive'
    assert patient.later_mrd_status == ''
    assert 'first_line_mrd_status' in patient._provided_fields


def test_inline_patient_payload_accepts_unknown_mrd_status():
    for value in (None, ''):
        patient = _build_in_memory(
            {
                'disease': 'multiple myeloma',
                'priorTherapy': 'One line',
                'firstLineMrdStatus': value,
            },
            strict=True,
        )
        assert patient.first_line_mrd_status == value


@pytest.mark.parametrize('value', ['MRD', 'Negative', 'positive ', 'unknown', 1])
def test_inline_patient_payload_rejects_out_of_domain_mrd_status(value):
    with pytest.raises(MalformedPatientValue):
        _build_in_memory(
            {
                'disease': 'multiple myeloma',
                'priorTherapy': 'One line',
                'firstLineMrdStatus': value,
            },
            strict=True,
        )


def test_promop_row_carries_mrd_status_to_patient_info():
    row = {
        'disease': 'multiple myeloma',
        'prior_therapy': 'More than two lines of therapy',
        'first_line_mrd_status': 'negative',
        'second_line_mrd_status': 'positive',
        'later_mrd_status': None,
    }
    normalized = normalize_promop_row(dict(row))
    assert normalized['first_line_mrd_status'] == 'negative'
    assert normalized['second_line_mrd_status'] == 'positive'

    patient = build_patient_info_from_promop_row(dict(row))
    assert patient.first_line_mrd_status == 'negative'
    assert patient.second_line_mrd_status == 'positive'
    assert patient.later_mrd_status is None


@pytest.mark.parametrize('stored, expected', [
    ('negative', 'negative'),
    ('Negative', 'negative'),
    (' POSITIVE ', 'positive'),
    ('', None),
    ('unknown', None),
    (123, None),
])
def test_promop_mrd_status_is_normalized_to_the_closed_domain(stored, expected):
    normalized = normalize_promop_row({
        'disease': 'multiple myeloma',
        'prior_therapy': 'One line',
        'first_line_mrd_status': stored,
    })
    assert normalized['first_line_mrd_status'] == expected

    # The normalized row must survive the strict federated inline boundary.
    patient = _build_in_memory(normalized, strict=True)
    assert patient.first_line_mrd_status == expected


@pytest.mark.parametrize('prior_therapy, expected', [
    ('More than two lines of therapy', ('negative', 'positive', 'negative')),
    ('Two lines', ('negative', 'positive', None)),
    ('One line', ('negative', None, None)),
    ('None', (None, None, None)),
])
def test_normalize_clears_out_of_range_mrd_statuses(prior_therapy, expected):
    patient = PatientInfo(
        disease='multiple myeloma',
        prior_therapy=prior_therapy,
        first_line_mrd_status='negative',
        second_line_mrd_status='positive',
        later_mrd_status='negative',
    )
    normalize_patient_info(patient)

    assert (
        patient.first_line_mrd_status,
        patient.second_line_mrd_status,
        patient.later_mrd_status,
    ) == expected


def test_cleanup_clears_out_of_range_mrd_statuses():
    patient = PatientInfo(
        disease='multiple myeloma',
        prior_therapy='One line',
        first_line_mrd_status='negative',
        second_line_mrd_status='positive',
        later_mrd_status='negative',
    )
    PatientInfoAttributes(patient).cleanup()

    assert patient.first_line_mrd_status == 'negative'
    assert patient.second_line_mrd_status is None
    assert patient.later_mrd_status is None


def test_mrd_fields_are_registered_and_authorable_line_parts():
    for field in MRD_STATUS_FIELDS:
        note = recompute_note(field)
        assert note is not None and note['when'] == 'sometimes'
    assert 'mrd_status' in AUTHORABLE_LINE_PARTS
    assert therapy_line_is_authorable('first_line_mrd_status', 'One line')
    assert not therapy_line_is_authorable('later_mrd_status', 'Two lines')


def test_trial_details_publish_mrd_options_and_subform_fields():
    assert ATTR_LABEL_MAPPING['firstLineMrdStatus'] == 'First Line MRD Status'
    assert ATTR_LABEL_MAPPING['secondLineMrdStatus'] == 'Second Line MRD Status'
    assert ATTR_LABEL_MAPPING['laterMrdStatus'] == 'Later MRD Status'
    assert {'firstLineMrdStatus', 'secondLineMrdStatus', 'laterMrdStatus'} <= set(
        ATTR_DEPS_MAPPING['treatmentRefractoryStatus']
    )

    patient = PatientInfo(
        disease='multiple myeloma',
        prior_therapy='More than two lines of therapy',
        first_line_mrd_status='negative',
        second_line_mrd_status='positive',
        later_mrd_status=None,
    )
    attrs = TrialAttributes(
        TrialFactory(disease='Multiple Myeloma'), patient,
    )

    for key in ('firstLineMrdStatus', 'secondLineMrdStatus', 'laterMrdStatus'):
        assert attrs.all_options[key] is attrs.all_options['mrdStatus']
        assert attrs.all_options[key]['options'] == MRD_OPTIONS

    entries = {
        entry['upatientField']: entry
        for entry in attrs.get_user_subform_attrs()['therapies_required']
    }
    for field, name, label, value in (
        ('first_line_mrd_status', 'firstLineMrdStatus', 'First Line MRD Status', 'negative'),
        ('second_line_mrd_status', 'secondLineMrdStatus', 'Second Line MRD Status', 'positive'),
        ('later_mrd_status', 'laterMrdStatus', 'Later MRD Status', None),
    ):
        entry = entries[field]
        assert entry['name'] == name
        assert entry['label'] == label
        assert entry['value'] == value
        assert entry['options'] == MRD_OPTIONS
        assert entry['upatientRecomputed'] is False


def test_trial_details_outcome_options_never_offer_mrd_for_any_disease():
    for disease in (
        'multiple myeloma', 'follicular lymphoma', 'breast cancer',
        'chronic lymphocytic leukemia', 'mantle cell lymphoma', '',
    ):
        patient = PatientInfo(disease=disease)
        attrs = TrialAttributes(TrialFactory(), patient)
        for key in ('firstLineOutcome', 'secondLineOutcome', 'laterOutcome'):
            values = [option['value'] for option in attrs.all_options[key]['options']]
            labels = [option['label'] for option in attrs.all_options[key]['options']]
            assert 'MRD' not in values, (disease, key)
            assert LEGACY_LABEL not in labels, (disease, key)
        assert attrs.all_options['firstLineMrdStatus']['options'] == MRD_OPTIONS


@pytest.mark.parametrize('field', MRD_STATUS_FIELDS)
@pytest.mark.parametrize('state', [None, 'negative', 'positive'])
def test_mrd_status_never_changes_a_known_conventional_response(field, state):
    answers = {
        'prior_therapy': 'More than two lines of therapy',
        'first_line_therapy': 'VRd',
        'first_line_outcome': 'CR',
        'second_line_therapy': 'KRd',
        'second_line_outcome': 'CR',
        'later_therapy': 'Dara-VRd',
        'later_outcome': 'CR',
        field: state,
    }
    patient = PatientInfo(disease='multiple myeloma', **answers)
    normalize_patient_info(patient)

    assert getattr(patient, field) == state
    assert patient.treatment_refractory_status == 'notRefractory'
    assert treatment_refractory_status_for(patient) == 'notRefractory'

    refractory_trial = TrialFactory(
        disease='multiple myeloma', refractory_required=True,
    )
    not_refractory_trial = TrialFactory(
        disease='multiple myeloma', not_refractory_required=True,
    )
    assert UserToTrialAttrMatcher(
        refractory_trial, patient,
    ).attr_match_status('treatment_refractory_status') == 'not_matched'
    assert UserToTrialAttrMatcher(
        not_refractory_trial, patient,
    ).attr_match_status('treatment_refractory_status') == 'matched'

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    kept_ids = set(kept.values_list('id', flat=True))
    assert refractory_trial.id not in kept_ids
    assert not_refractory_trial.id in kept_ids


@pytest.mark.parametrize('field', MRD_STATUS_FIELDS)
@pytest.mark.parametrize('state', [None, 'negative', 'positive'])
@pytest.mark.parametrize('outcomes, expected', [
    (('SD', 'CR', 'CR'), 'primaryRefractory'),
    (('SD', 'PD', 'PD'), 'secondaryRefractory'),
])
def test_mrd_polarity_never_changes_a_refractory_verdict(
        field, state, outcomes, expected):
    first, second, later = outcomes
    patient = PatientInfo(
        disease='multiple myeloma',
        prior_therapy='More than two lines of therapy',
        first_line_therapy='VRd',
        first_line_outcome=first,
        second_line_therapy='KRd',
        second_line_outcome=second,
        later_therapy='Dara-VRd',
        later_outcome=later,
        **{field: state},
    )
    normalize_patient_info(patient)

    assert patient.treatment_refractory_status == expected
    assert treatment_refractory_status_for(patient) == expected


@pytest.mark.parametrize('field, prior_therapy, answers', [
    ('second_line_mrd_status', 'One line', {
        'first_line_therapy': 'VRd', 'first_line_outcome': 'CR',
    }),
    ('later_mrd_status', 'Two lines', {
        'first_line_therapy': 'VRd', 'first_line_outcome': 'CR',
        'second_line_therapy': 'KRd', 'second_line_outcome': 'CR',
    }),
])
@pytest.mark.parametrize('state, expected', [
    (None, 'notRefractory'),
    ('', 'notRefractory'),
    ('negative', None),
    ('positive', None),
])
def test_nonblank_mrd_status_is_only_line_received_evidence(
        field, prior_therapy, answers, state, expected):
    patient = PatientInfo(
        disease='multiple myeloma',
        prior_therapy=prior_therapy,
        **answers,
        **{field: state},
    )
    # The formula is fed the un-normalised evidence so a line outside the
    # declared count can demonstrate the line-received role directly (the
    # normaliser clears an out-of-range line's fields by design).
    assert treatment_refractory_status_for(patient) == expected
    patient.treatment_refractory_status = expected

    trial = TrialFactory(disease='multiple myeloma', refractory_required=True)
    verdict = UserToTrialAttrMatcher(
        trial, patient,
    ).attr_match_status('treatment_refractory_status')
    if expected is None:
        assert verdict == 'unknown'
        kept, _ = Trial.objects.filter_by_patient_info(patient)
        assert trial.id in set(kept.values_list('id', flat=True))
    else:
        assert verdict == 'not_matched'


@pytest.mark.parametrize('state', [None, 'negative', 'positive'])
def test_first_line_mrd_status_without_conventional_outcome_stays_unknown(state):
    patient = PatientInfo(
        disease='multiple myeloma',
        prior_therapy='One line',
        first_line_mrd_status=state,
    )
    normalize_patient_info(patient)

    assert treatment_refractory_status_for(patient) is None
    trial = TrialFactory(disease='multiple myeloma', refractory_required=True)
    assert UserToTrialAttrMatcher(
        trial, patient,
    ).attr_match_status('treatment_refractory_status') == 'unknown'


@pytest.mark.parametrize('legacy', ['MRD', LEGACY_LABEL])
@pytest.mark.parametrize('outcome_field', [
    'first_line_outcome', 'second_line_outcome', 'later_outcome',
])
def test_legacy_mrd_outcome_is_never_reclassified_as_refractory(
        legacy, outcome_field):
    assert set(LEGACY_MRD_OUTCOMES) == NO_RESPONSE_OUTCOMES == {
        'MRD', LEGACY_LABEL,
    }
    answers = {
        'first_line_therapy': 'VRd',
        'first_line_outcome': 'CR',
        'second_line_therapy': 'KRd',
        'second_line_outcome': 'CR',
        'later_therapy': 'Dara-VRd',
        'later_outcome': 'CR',
        outcome_field: legacy,
    }
    patient = PatientInfo(
        disease='multiple myeloma',
        prior_therapy='More than two lines of therapy',
        **answers,
    )
    normalize_patient_info(patient)

    assert patient.treatment_refractory_status is None
    assert treatment_refractory_status_for(patient) is None
    for field in MRD_STATUS_FIELDS:
        assert getattr(patient, field) is None

    refractory_trial = TrialFactory(
        disease='multiple myeloma', refractory_required=True,
    )
    not_refractory_trial = TrialFactory(
        disease='multiple myeloma', not_refractory_required=True,
    )
    for trial in (refractory_trial, not_refractory_trial):
        assert UserToTrialAttrMatcher(
            trial, patient,
        ).attr_match_status('treatment_refractory_status') == 'unknown'

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    kept_ids = set(kept.values_list('id', flat=True))
    assert refractory_trial.id in kept_ids
    assert not_refractory_trial.id in kept_ids


def test_promop_legacy_mrd_outcome_reads_unknown_and_invents_no_mrd_status():
    patient = build_patient_info_from_promop_row({
        'disease': 'multiple myeloma',
        'prior_therapy': 'One line',
        'first_line_outcome': 'Minimal Residual Disease Negativity',
        'treatment_refractory_status': 'Not Refractory',
    })

    assert patient.first_line_outcome == 'MRD'
    assert patient.treatment_refractory_status is None
    assert patient.first_line_mrd_status is None
