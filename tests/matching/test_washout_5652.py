"""cb#5652: washout_period_duration is a soft criterion.

Ported from CancerBot PR #6285 (cancerbot#5652). The matcher returns
``matched`` only for an absent washout, ``prior_therapy == 'None'``, or
``washout < elapsed_days`` (strict); a not-yet-satisfied washout and an unknown
``last_treatment`` are ``unknown``/Potential, never a mismatch or exclusion.
The candidate queryset keeps every trial, and the SQL potential/fill-in split
matches the matcher. Both the native ``PatientInfo`` surface and the PROMOP
``PatientRecordSurface`` (including the row adapter) are covered.
"""
import datetime as dt

import pytest

from exact_matching.patient_record import PatientRecordSurface
from trials.models import Trial
from trials.services.blank_attribute_records_count import BlankAttributeRecordsCount
from trials.services.patient_info.normalize import normalize_patient_info
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.patient_info.patient_info_attributes import PatientInfoAttributes
from trials.services.patient_info.promop_adapter import (
    build_patient_info_from_promop_row,
    normalize_promop_row,
)
from trials.services.patient_info.resolve import _build_in_memory
from trials.services.trial_details.trial_attributes import TrialAttributes
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
from trials.services.user_to_trial_attrs_mapper import UserToTrialAttrsMapper
from tests.factories import TrialFactory

pytestmark = pytest.mark.django_db

DISEASE = 'multiple myeloma'


def _days_ago(days):
    return dt.date.today() - dt.timedelta(days=days)


class _Record:
    """A PROMOP row: unset columns are NULL, not missing."""

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return None


class _Surface(PatientRecordSurface):
    _meta = PatientInfo._meta


def _native_known(days=25):
    last = _days_ago(days)
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='One line',
        first_line_therapy='VRd',
        first_line_date=last,
        last_treatment=last,
    )
    normalize_patient_info(patient)
    return patient


def _promop_known(days=25):
    last = _days_ago(days)
    start = _days_ago(days + 30)
    return _Surface(_Record(
        disease=DISEASE,
        prior_therapy='One line',
        first_line_therapy='VRd',
        first_line_start_date=start,
        first_line_end_date=last,
        last_treatment=last,
    ))


def _native_unknown():
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='One line',
        first_line_therapy='VRd',
        first_line_date=None,
        last_treatment=None,
    )
    normalize_patient_info(patient)
    return patient


def _promop_unknown():
    return _Surface(_Record(
        disease=DISEASE,
        prior_therapy='One line',
        first_line_therapy='VRd',
        first_line_start_date=None,
        first_line_end_date=None,
        last_treatment=None,
    ))


def _status(trial, patient):
    return UserToTrialAttrMatcher(trial, patient).attr_match_status('last_treatment')


def _trial_status(trial, patient):
    return UserToTrialAttrMatcher(trial, patient).trial_match_status()


def _candidate_ids(patient):
    qs, _traces = Trial.objects.filter_by_patient_info(patient)
    return set(qs.values_list('id', flat=True))


def _bucket_ids(patient, bucket):
    qs = Trial.objects.all().with_potential_attrs_count(patient, search_type=bucket)
    return set(qs.values_list('id', flat=True))


# ---------------------------------------------------------------------------
# Matcher: strict boundary, bypass, unknown fallback
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('make_patient', [_native_known, _promop_known])
def test_washout_satisfied_matches(make_patient):
    patient = make_patient(days=75)
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)

    assert patient.last_treatment is not None or isinstance(patient, PatientInfo)
    assert PatientInfoAttributes(patient).last_treatment_is_known()
    assert _status(trial, patient) == 'matched'
    assert _trial_status(trial, patient) == 'eligible'
    assert trial.id in _candidate_ids(patient)
    assert trial.id in _bucket_ids(patient, 'eligible')
    assert trial.id not in _bucket_ids(patient, 'potential')


@pytest.mark.parametrize('make_patient', [_native_known, _promop_known])
def test_washout_boundary_equality_is_unknown_potential(make_patient):
    patient = make_patient(days=50)
    at_boundary = TrialFactory(disease=DISEASE, washout_period_duration=50)
    below = TrialFactory(disease=DISEASE, washout_period_duration=49)

    assert _status(at_boundary, patient) == 'unknown'
    assert _trial_status(at_boundary, patient) == 'potential'
    assert _status(below, patient) == 'matched'
    assert _trial_status(below, patient) == 'eligible'

    assert at_boundary.id in _candidate_ids(patient)
    assert at_boundary.id in _bucket_ids(patient, 'potential')
    assert at_boundary.id not in _bucket_ids(patient, 'eligible')
    assert below.id in _bucket_ids(patient, 'eligible')


@pytest.mark.parametrize('make_patient', [_native_known, _promop_known])
def test_washout_not_yet_satisfied_is_unknown_never_not_matched(make_patient):
    patient = make_patient(days=25)
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)

    assert _status(trial, patient) == 'unknown'
    assert _trial_status(trial, patient) == 'potential'
    assert trial.id in _candidate_ids(patient)
    assert trial.id in _bucket_ids(patient, 'potential')


@pytest.mark.parametrize('make_patient', [_native_unknown, _promop_unknown])
def test_unknown_last_treatment_is_unknown_potential(make_patient):
    patient = make_patient()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)

    assert not PatientInfoAttributes(patient).last_treatment_is_known()
    assert _status(trial, patient) == 'unknown'
    assert _trial_status(trial, patient) == 'potential'
    assert trial.id in _candidate_ids(patient)
    assert trial.id in _bucket_ids(patient, 'potential')


@pytest.mark.parametrize('patient', [
    PatientInfo(disease=DISEASE, prior_therapy='None'),
    _Surface(_Record(disease=DISEASE, prior_therapy='None')),
], ids=['native', 'promop'])
def test_no_prior_therapy_bypasses_washout(patient):
    trial = TrialFactory(disease=DISEASE, washout_period_duration=100)

    assert _status(trial, patient) == 'matched'
    assert _trial_status(trial, patient) == 'eligible'
    assert trial.id in _candidate_ids(patient)
    assert trial.id in _bucket_ids(patient, 'eligible')
    res, filled = UserToTrialAttrsMapper().potential_attrs_to_check(
        patient, with_eligible=True)
    assert 'last_treatment' not in res
    assert 'last_treatment' not in filled


@pytest.mark.parametrize('make_patient', [_native_unknown, _promop_unknown])
def test_absent_washout_matches_unknown_date(make_patient):
    patient = make_patient()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=None)

    assert _status(trial, patient) == 'matched'
    assert _trial_status(trial, patient) == 'eligible'


# ---------------------------------------------------------------------------
# SQL potential/filled split
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('make_patient, days', [
    (_native_known, 50),
    (_promop_known, 50),
])
def test_known_washout_splits_potential_and_filled_sql(make_patient, days):
    patient = make_patient(days=days)
    potential, filled = UserToTrialAttrsMapper().potential_attrs_to_check(
        patient, with_eligible=True)
    weight = 1

    assert potential['last_treatment'] == (
        '(CASE WHEN washout_period_duration IS NOT NULL '
        f'AND washout_period_duration >= {days} THEN {weight} ELSE NULL END)'
    )
    assert filled['last_treatment'] == (
        '(CASE WHEN washout_period_duration IS NOT NULL '
        f'AND washout_period_duration < {days} THEN {weight} ELSE NULL END)'
    )


@pytest.mark.parametrize('make_patient', [_native_unknown, _promop_unknown])
def test_unknown_last_treatment_uses_generic_potential_sql(make_patient):
    patient = make_patient()
    potential, filled = UserToTrialAttrsMapper().potential_attrs_to_check(
        patient, with_eligible=True)

    assert potential['last_treatment'] == (
        '(CASE WHEN washout_period_duration IS NULL THEN NULL ELSE 1 END)'
    )
    assert 'last_treatment' not in filled


def test_counts_keep_the_washout_count_weight():
    patient = _native_known(days=50)
    potential, filled = UserToTrialAttrsMapper().potential_attrs_to_check(
        patient, counts={'last_treatment': 3}, with_eligible=True)

    assert '>= 50 THEN 3 ELSE NULL' in potential['last_treatment']
    assert '< 50 THEN 3 ELSE NULL' in filled['last_treatment']


# ---------------------------------------------------------------------------
# Fill-in hints and display
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('make_patient', [_native_known, _promop_known])
def test_known_last_treatment_is_not_an_attribute_to_fill_in(make_patient):
    patient = make_patient(days=25)
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    counts = BlankAttributeRecordsCount().counts(
        scope=Trial.objects.filter(pk=trial.pk), patient_info=patient)
    assert counts == {'last_treatment': 1}

    attrs = trial.attrs_to_fill_in(counts, patient)
    assert 'lastTreatment' not in {
        item['userAttributeName'] for item in attrs
    }


@pytest.mark.parametrize('make_patient', [_native_unknown, _promop_unknown])
def test_unknown_last_treatment_is_a_fill_in(make_patient):
    patient = make_patient()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    counts = BlankAttributeRecordsCount().counts(
        scope=Trial.objects.filter(pk=trial.pk), patient_info=patient)
    assert counts == {'last_treatment': 1}

    attrs = trial.attrs_to_fill_in(counts, patient)
    assert 'lastTreatment' in {
        item['userAttributeName'] for item in attrs
    }


def test_trial_details_show_known_duration_and_hide_fallback():
    known = _native_known(days=25)
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    known_row = TrialAttributes(trial, known).get_user_details({})[
        'washout_period_duration']
    assert known_row['uvalue'] == _days_ago(25)

    fallback = PatientInfo(
        disease=DISEASE,
        prior_therapy='Two lines',
        first_line_therapy='VRd',
        first_line_date=_days_ago(75),
        second_line_therapy='KRd',
        second_line_date=None,
        last_treatment=_days_ago(75),
    )
    normalize_patient_info(fallback)
    assert not PatientInfoAttributes(fallback).last_treatment_is_known()
    fallback_row = TrialAttributes(trial, fallback).get_user_details({})[
        'washout_period_duration']
    assert fallback_row['uvalue'] is None


# ---------------------------------------------------------------------------
# Patient surfaces: legacy fallback and PROMOP adapter
# ---------------------------------------------------------------------------

def test_legacy_earlier_line_fallback_is_unknown_and_potential():
    first_date = _days_ago(75)
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='Two lines',
        first_line_therapy='VRd',
        first_line_date=first_date,
        second_line_therapy='KRd',
        second_line_date=None,
        last_treatment=first_date,
    )
    normalize_patient_info(patient)
    assert patient.last_treatment == first_date  # legacy fallback remains stored
    assert not PatientInfoAttributes(patient).last_treatment_is_known()

    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, patient) == 'unknown'
    assert _trial_status(trial, patient) == 'potential'
    assert trial.id in _candidate_ids(patient)
    assert trial.id in _bucket_ids(patient, 'potential')

    counts = BlankAttributeRecordsCount().counts(
        scope=Trial.objects.filter(pk=trial.pk), patient_info=patient)
    assert counts == {'last_treatment': 1}
    assert 'lastTreatment' in {
        item['userAttributeName']
        for item in trial.attrs_to_fill_in(counts, patient)
    }


def test_legacy_reported_two_lines_without_second_date_is_unknown():
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='Two lines',
        first_line_therapy='VRd',
        first_line_date=_days_ago(25),
        second_line_therapy=None,
        second_line_date=None,
        last_treatment=_days_ago(25),
    )
    normalize_patient_info(patient)

    assert not PatientInfoAttributes(patient).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, patient) == 'unknown'


def test_legacy_later_start_date_is_not_confirmed_end():
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='More than two lines of therapy',
        first_line_therapy='VRd',
        first_line_date=_days_ago(75),
        later_therapy='Pomalidomide',
        later_date=_days_ago(75),
        later_therapies=[{
            'therapy': 'Pomalidomide',
            'startDate': _days_ago(25).isoformat(),
        }],
        last_treatment=_days_ago(75),
    )
    normalize_patient_info(patient)

    assert not PatientInfoAttributes(patient).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, patient) == 'unknown'


@pytest.mark.parametrize('promop', [False, True], ids=['native', 'promop'])
def test_promop_surface_uses_confirmed_end_not_start_fallback(promop):
    end = _days_ago(75)
    fields = {
        'disease': DISEASE,
        'prior_therapy': 'One line',
        'first_line_start_date': _days_ago(100),
        'first_line_end_date': end,
        'last_treatment': end,
    }
    if promop:
        patient = _Surface(_Record(**fields))
    else:
        patient = build_patient_info_from_promop_row({
            **fields,
            'first_line_start_date': fields['first_line_start_date'].isoformat(),
            'first_line_end_date': fields['first_line_end_date'].isoformat(),
            'last_treatment': fields['last_treatment'].isoformat(),
        })

    assert PatientInfoAttributes(patient).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, patient) == 'matched'
    assert trial.id in _bucket_ids(patient, 'eligible')


def test_promop_surface_start_date_only_is_unknown():
    start = _days_ago(75)
    surface = _Surface(_Record(
        disease=DISEASE,
        prior_therapy='One line',
        first_line_therapy='VRd',
        first_line_start_date=start,
        first_line_date=start,
        last_treatment=start,
    ))

    assert surface.last_treatment is None
    assert not PatientInfoAttributes(surface).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, surface) == 'unknown'


def test_promop_adapter_preserves_confirmed_end_and_rejects_start_fallback():
    end = _days_ago(75)
    confirmed = build_patient_info_from_promop_row({
        'disease': DISEASE,
        'prior_therapy': 'One line',
        'first_line_start_date': _days_ago(100).isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
    })
    assert confirmed.last_treatment == end
    assert PatientInfoAttributes(confirmed).last_treatment_is_known()

    start = _days_ago(75)
    fallback = build_patient_info_from_promop_row({
        'disease': DISEASE,
        'prior_therapy': 'One line',
        'first_line_start_date': start.isoformat(),
        'first_line_date': start.isoformat(),
        'last_treatment': start.isoformat(),
    })
    assert fallback.last_treatment is None
    assert not PatientInfoAttributes(fallback).last_treatment_is_known()


def test_federated_inline_promop_row_keeps_confirmed_end():
    end = _days_ago(75)
    normalized = normalize_promop_row({
        'disease': DISEASE,
        'prior_therapy': 'One line',
        'first_line_start_date': _days_ago(100).isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
    })
    patient = _build_in_memory(normalized, strict=True)

    assert patient.last_treatment == end
    assert PatientInfoAttributes(patient).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, patient) == 'matched'


# ---------------------------------------------------------------------------
# Review hardening: chronology preservation and shared fill-in policy
# ---------------------------------------------------------------------------

def test_promop_structured_later_dates_survive_omop_remap():
    from django.test import override_settings
    from trials.services.patient_info.promop_adapter import normalize_promop_row

    end = _days_ago(75)
    row = {
        'disease': DISEASE,
        'therapy_lines_count': 3,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(110).isoformat(),
        'second_line_start_date': _days_ago(105).isoformat(),
        'second_line_end_date': _days_ago(100).isoformat(),
        'later_therapy_ids': [35806261],
        'later_therapies': [{
            'lineNumber': 3,
            'therapy': 'Pomalidomide',
            'startDate': _days_ago(100).isoformat(),
            'endDate': end.isoformat(),
        }],
    }
    with override_settings(EXACT_OMOP_THERAPY=True):
        normalized = normalize_promop_row(dict(row))
        built = build_patient_info_from_promop_row(dict(normalized))
        from_inline = _build_in_memory(normalized, strict=True)

    assert normalized['later_therapies'] == [{'therapy': '35806261'}]
    assert built.last_treatment == end
    assert PatientInfoAttributes(built).last_treatment_is_known()
    assert from_inline.last_treatment == end
    assert PatientInfoAttributes(from_inline).last_treatment_is_known()


def test_promop_structured_ongoing_line_beats_flat_later_end_under_omop_remap():
    from django.test import override_settings
    from trials.services.patient_info.promop_adapter import normalize_promop_row

    row = {
        'disease': DISEASE,
        'therapy_lines_count': 3,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(110).isoformat(),
        'second_line_start_date': _days_ago(105).isoformat(),
        'second_line_end_date': _days_ago(100).isoformat(),
        'later_end_date': _days_ago(75).isoformat(),
        'later_therapy_ids': [],
        'later_therapies': [{
            'lineNumber': 3,
            'therapy': 'Pomalidomide',
            'startDate': _days_ago(95).isoformat(),
            'endDate': None,
        }],
    }
    with override_settings(EXACT_OMOP_THERAPY=True):
        normalized = normalize_promop_row(dict(row))
        built = build_patient_info_from_promop_row(dict(normalized))

    assert built.last_treatment is None
    assert not PatientInfoAttributes(built).last_treatment_is_known()


def test_numeric_line_count_blocks_earlier_line_match():
    end = _days_ago(75)
    surface = _Surface(_Record(
        disease=DISEASE,
        prior_therapy='Yes',
        therapy_lines_count=4,
        first_line_start_date=_days_ago(120),
        first_line_end_date=end,
        last_treatment=end,
    ))
    assert surface.last_treatment is None
    assert not PatientInfoAttributes(surface).last_treatment_is_known()

    from_adapter = build_patient_info_from_promop_row({
        'disease': DISEASE,
        'therapy_lines_count': 4,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
    })
    assert from_adapter.last_treatment is None
    assert not PatientInfoAttributes(from_adapter).last_treatment_is_known()


def test_later_outcome_or_mrd_marks_a_later_line_without_end_unknown():
    end = _days_ago(75)
    surface = _Surface(_Record(
        disease=DISEASE,
        prior_therapy='Two lines',
        second_line_start_date=_days_ago(120),
        second_line_end_date=end,
        later_mrd_status='positive',
        last_treatment=end,
    ))
    assert surface.last_treatment is None
    assert not PatientInfoAttributes(surface).last_treatment_is_known()


def test_legacy_mixed_numbered_rows_keep_cb_highest_row_selection():
    dated = _days_ago(75)
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='More than two lines of therapy',
        first_line_therapy='VRd',
        first_line_date=_days_ago(100),
        later_therapy='Pomalidomide',
        later_date=dated,
        later_therapies=[
            {'lineNumber': 0, 'therapy': 'VRd', 'date': _days_ago(150).isoformat()},
            {'lineNumber': 3, 'therapy': 'Pomalidomide'},
            {'therapy': 'Carfilzomib', 'date': dated.isoformat()},
        ],
        last_treatment=dated,
    )
    assert not PatientInfoAttributes(patient).last_treatment_is_known()


@pytest.mark.parametrize('malformed', [
    '2020-12-01-invalid',
    '2020-13-01',
    'not-a-date',
])
def test_split_promop_date_must_be_a_complete_iso_value(malformed):
    surface = _Surface(_Record(
        disease=DISEASE,
        prior_therapy='One line',
        first_line_start_date=_days_ago(100),
        first_line_end_date=malformed,
        last_treatment=_days_ago(75),
    ))
    assert surface.last_treatment is None
    assert not PatientInfoAttributes(surface).last_treatment_is_known()


def test_shared_fill_in_policy_drops_known_last_treatment():
    from exact_matching.user_to_trial_attrs_mapper import answered_false_is_not_missing

    known = _native_known(days=25)
    assert answered_false_is_not_missing(['last_treatment'], known) == []
    unknown = _native_unknown()
    assert answered_false_is_not_missing(['last_treatment'], unknown) == [
        'last_treatment'
    ]


def test_blank_prior_therapy_does_not_confirm_a_start_date_fallback():
    start = _days_ago(150)
    patient = _build_in_memory({
        '_promop_backed': True,
        'disease': DISEASE,
        'first_line_date': start.isoformat(),
        'last_treatment': start.isoformat(),
    }, strict=True)
    assert patient.last_treatment is None
    assert not PatientInfoAttributes(patient).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, patient) == 'unknown'

    built = build_patient_info_from_promop_row({
        'disease': DISEASE,
        'first_line_date': start.isoformat(),
        'last_treatment': start.isoformat(),
    })
    assert built.last_treatment is None
    assert not PatientInfoAttributes(built).last_treatment_is_known()


def test_legacy_inline_payload_with_null_line_count_stays_legacy():
    end = _days_ago(75)
    patient = _build_in_memory({
        'disease': DISEASE,
        'prior_therapy': 'One line',
        'first_line_therapy': 'VRd',
        'first_line_date': end.isoformat(),
        'therapy_lines_count': None,
        'last_treatment': end.isoformat(),
    }, strict=True)
    assert patient.last_treatment == end
    assert PatientInfoAttributes(patient).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, patient) == 'matched'


def test_promop_evidence_beyond_exact_line_count_is_unresolved():
    first_end = _days_ago(100)
    stale_later_end = _days_ago(25)
    surface = _Surface(_Record(
        disease=DISEASE,
        prior_therapy='One line',
        first_line_start_date=_days_ago(130),
        first_line_end_date=first_end,
        second_line_start_date=_days_ago(80),
        second_line_end_date=_days_ago(60),
        later_end_date=stale_later_end,
        last_treatment=stale_later_end,
    ))
    assert surface.last_treatment is None
    assert not PatientInfoAttributes(surface).last_treatment_is_known()


def test_promop_conflicting_line_dates_are_unknown():
    end = _days_ago(75)
    cases = [
        # end before start
        _Record(
            disease=DISEASE, prior_therapy='One line',
            first_line_start_date=_days_ago(10),
            first_line_end_date=_days_ago(20),
        ),
        # later line's end goes backwards
        _Record(
            disease=DISEASE, prior_therapy='Two lines',
            first_line_start_date=_days_ago(120),
            first_line_end_date=_days_ago(90),
            second_line_start_date=_days_ago(80),
            second_line_end_date=_days_ago(100),
        ),
        # duplicate structured line number conflicts
        _Record(
            disease=DISEASE, prior_therapy='More than two lines of therapy',
            first_line_end_date=end,
            later_therapies=[
                {'lineNumber': 3, 'startDate': _days_ago(100).isoformat(), 'endDate': _days_ago(80).isoformat()},
                {'lineNumber': 3, 'startDate': _days_ago(100).isoformat(), 'endDate': _days_ago(70).isoformat()},
            ],
        ),
        # malformed later_therapies container
        _Record(
            disease=DISEASE, prior_therapy='More than two lines of therapy',
            first_line_end_date=end,
            later_therapies='not-a-list',
        ),
    ]
    for record in cases:
        surface = _Surface(record)
        assert surface.last_treatment is None
        assert not PatientInfoAttributes(surface).last_treatment_is_known()


def test_promop_multi_line_chronology_uses_latest_confirmed_end():
    first_end = _days_ago(120)
    second_end = _days_ago(90)
    later_end = _days_ago(30)
    surface = _Surface(_Record(
        disease=DISEASE,
        prior_therapy='More than two lines of therapy',
        first_line_start_date=_days_ago(150),
        first_line_end_date=first_end,
        second_line_start_date=_days_ago(130),
        second_line_end_date=second_end,
        later_therapies=[
            {'lineNumber': 3, 'startDate': _days_ago(110).isoformat(), 'endDate': _days_ago(60).isoformat()},
            {'lineNumber': 4, 'startDate': _days_ago(50).isoformat(), 'endDate': later_end.isoformat()},
        ],
    ))
    assert surface.last_treatment == later_end
    assert PatientInfoAttributes(surface).last_treatment_is_known()


def test_omop_later_ids_without_dates_are_not_ignored():
    from django.test import override_settings
    from trials.services.patient_info.promop_adapter import normalize_promop_row

    end = _days_ago(75)
    row = {
        'disease': DISEASE,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': end.isoformat(),
        'later_therapy_ids': [35806261],
        'later_therapies': [],
    }
    with override_settings(EXACT_OMOP_THERAPY=True):
        normalized = normalize_promop_row(dict(row))
        built = build_patient_info_from_promop_row(dict(normalized))
        inline = _build_in_memory(normalized, strict=True)
    for patient in (built, inline):
        assert patient.last_treatment is None
        assert not PatientInfoAttributes(patient).last_treatment_is_known()
        trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
        assert _status(trial, patient) == 'unknown'


def test_json_encoded_empty_later_rows_do_not_mask_flat_later_end():
    from django.test import override_settings
    from trials.services.patient_info.promop_adapter import normalize_promop_row

    end = _days_ago(75)
    row = {
        'disease': DISEASE,
        'therapy_lines_count': 3,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(110).isoformat(),
        'second_line_start_date': _days_ago(105).isoformat(),
        'second_line_end_date': _days_ago(100).isoformat(),
        'later_date': _days_ago(90).isoformat(),
        'later_end_date': end.isoformat(),
        'later_therapies': '[]',
    }
    with override_settings(EXACT_OMOP_THERAPY=True):
        normalized = normalize_promop_row(dict(row))
        built = build_patient_info_from_promop_row(dict(normalized))
    assert built.last_treatment == end
    assert PatientInfoAttributes(built).last_treatment_is_known()


def test_inline_json_encoded_empty_later_rows_keep_flat_end():
    from trials.services.patient_info.promop_adapter import normalize_promop_row

    end = _days_ago(75)
    row = {
        'disease': DISEASE,
        'therapy_lines_count': 3,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(110).isoformat(),
        'second_line_start_date': _days_ago(105).isoformat(),
        'second_line_end_date': _days_ago(100).isoformat(),
        'later_date': _days_ago(90).isoformat(),
        'later_end_date': end.isoformat(),
        'later_therapies': '[]',
    }
    built = build_patient_info_from_promop_row(dict(row))
    inline = _build_in_memory(normalize_promop_row(dict(row)), strict=True)
    for patient in (built, inline):
        assert patient.last_treatment == end
        assert PatientInfoAttributes(patient).last_treatment_is_known()


def test_malformed_zero_line_date_stays_unresolved():
    surface = _Surface(_Record(
        disease=DISEASE,
        therapy_lines_count=1,
        first_line_start_date=_days_ago(120),
        first_line_end_date=_days_ago(75),
        second_line_start_date='0',
        last_treatment=_days_ago(75),
    ))
    assert surface.last_treatment is None
    assert not PatientInfoAttributes(surface).last_treatment_is_known()


@pytest.mark.parametrize('bad_number', [3.5, '3.5', '3.0000000000000001', '1e-9999999999999999999999', 'Infinity', 'NaN'])
def test_fractional_episode_number_is_unresolved_on_legacy_selection(bad_number):
    dated = _days_ago(75)
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='More than two lines of therapy',
        later_therapy='Pomalidomide',
        later_date=dated,
        later_therapies=[{
            'lineNumber': bad_number,
            'therapy': 'Pomalidomide',
            'date': dated.isoformat(),
        }],
        last_treatment=dated,
    )
    assert not PatientInfoAttributes(patient).last_treatment_is_known()


def test_integral_decimal_string_uses_positional_fallback():
    first_date = _days_ago(150)
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='More than two lines of therapy',
        later_therapy='Pomalidomide',
        later_date=first_date,
        later_therapies=[
            {'lineNumber': '3.0', 'therapy': 'VRd', 'date': first_date.isoformat()},
            {'therapy': 'Carfilzomib'},
        ],
        last_treatment=first_date,
    )
    assert not PatientInfoAttributes(patient).last_treatment_is_known()

    end = _days_ago(75)
    surface = _Surface(_Record(
        disease=DISEASE,
        prior_therapy='Two lines',
        therapy_lines_count=2,
        later_therapies=[{
            'lineNumber': 3,
            'startDate': _days_ago(100).isoformat(),
            'endDate': _days_ago(90).isoformat(),
        }, {
            'lineNumber': '3.0',
            'startDate': _days_ago(85).isoformat(),
            'endDate': end.isoformat(),
        }],
        last_treatment=end,
    ))
    assert surface.last_treatment == end
    assert PatientInfoAttributes(surface).last_treatment_is_known()


def test_nonstandard_numeric_string_uses_unnumbered_fallback():
    dated = _days_ago(75)
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='More than two lines of therapy',
        later_therapy='Pomalidomide',
        later_date=dated,
        later_therapies=[{
            'lineNumber': '3_.5',
            'therapy': 'Pomalidomide',
            'date': dated.isoformat(),
        }],
        last_treatment=dated,
    )
    assert PatientInfoAttributes(patient).last_treatment_is_known()


def test_legacy_zero_ordinal_preserves_cb_selection():
    dated = _days_ago(75)
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='More than two lines of therapy',
        later_therapy='Pomalidomide',
        later_date=dated,
        later_therapies=[
            {'lineNumber': 0, 'therapy': 'VRd', 'date': _days_ago(150).isoformat()},
            {'lineNumber': 3, 'therapy': 'Pomalidomide', 'date': dated.isoformat()},
        ],
        last_treatment=dated,
    )
    assert PatientInfoAttributes(patient).last_treatment_is_known()


def test_later_line_evidence_cleared_by_normalizer_stays_unresolved():
    end = _days_ago(75)
    row = {
        'disease': DISEASE,
        'prior_therapy': 'Two lines',
        'second_line_start_date': _days_ago(120).isoformat(),
        'second_line_end_date': end.isoformat(),
        'later_mrd_status': 'positive',
        'last_treatment': end.isoformat(),
    }
    built = build_patient_info_from_promop_row(dict(row))
    from_normalize = normalize_promop_row(dict(row))
    inline = _build_in_memory(from_normalize, strict=True)
    for patient in (built, inline):
        assert patient.last_treatment is None
        assert not PatientInfoAttributes(patient).last_treatment_is_known()
        trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
        assert _status(trial, patient) == 'unknown'


@pytest.mark.parametrize('evidence_field, evidence_value', [
    ('second_line_progression_date', _days_ago(20)),
    ('second_line_outcome', 'PD'),
    ('second_line_mrd_status', 'positive'),
    ('second_line_component_ids', [123]),
    ('second_line_therapy_type_ids', [456]),
    ('later_outcome', 'PD'),
    ('later_mrd_status', 'positive'),
    ('later_progression_date', _days_ago(20)),
    ('later_therapy_type_ids', [456]),
])
def test_later_line_evidence_keeps_washout_unknown(evidence_field, evidence_value):
    end = _days_ago(75)
    base = {
        'disease': DISEASE,
        'prior_therapy': 'One line',
        'first_line_start_date': _days_ago(120),
        'first_line_end_date': end,
        'last_treatment': end,
    }
    baseline = _Surface(_Record(**base))
    assert baseline.last_treatment == end
    assert PatientInfoAttributes(baseline).last_treatment_is_known()

    surface = _Surface(_Record(**base, **{evidence_field: evidence_value}))
    assert surface.last_treatment is None
    assert not PatientInfoAttributes(surface).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, surface) == 'unknown'

    row = {
        **base,
        'first_line_start_date': base['first_line_start_date'].isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
        evidence_field: (
            evidence_value.isoformat()
            if hasattr(evidence_value, 'isoformat') else evidence_value
        ),
    }
    baseline_adapter = build_patient_info_from_promop_row({
        k: v for k, v in row.items() if k != evidence_field
    })
    assert baseline_adapter.last_treatment == end
    assert PatientInfoAttributes(baseline_adapter).last_treatment_is_known()
    from_adapter = build_patient_info_from_promop_row(row)
    assert from_adapter.last_treatment is None
    assert not PatientInfoAttributes(from_adapter).last_treatment_is_known()


@pytest.mark.parametrize('omop', [False, True], ids=['legacy', 'omop'])
def test_noncontiguous_episode_numbers_use_the_recorded_line_count(omop):
    from django.test import override_settings
    from trials.services.patient_info.promop_adapter import normalize_promop_row

    end = _days_ago(75)
    fields = {
        'disease': DISEASE,
        'prior_therapy': 'Two lines',
        'therapy_lines_count': 2,
        'first_line_start_date': _days_ago(120),
        'first_line_end_date': _days_ago(100),
        'later_therapies': [{
            'lineNumber': 3,
            'therapy': 'Pomalidomide',
            'startDate': _days_ago(100).isoformat(),
            'endDate': end.isoformat(),
        }],
        'last_treatment': end,
    }
    surface = _Surface(_Record(**fields))
    assert surface.last_treatment == end
    assert PatientInfoAttributes(surface).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, surface) == 'matched'

    with override_settings(EXACT_OMOP_THERAPY=omop):
        row = {
            **fields,
            'first_line_start_date': fields['first_line_start_date'].isoformat(),
            'first_line_end_date': fields['first_line_end_date'].isoformat(),
            'last_treatment': end.isoformat(),
            'later_therapy_ids': [35806261],
        }
        normalized = normalize_promop_row(dict(row))
        built = build_patient_info_from_promop_row(dict(normalized))
        inline = _build_in_memory(normalized, strict=True)
    for patient in (built, inline):
        assert patient.last_treatment == end
        assert PatientInfoAttributes(patient).last_treatment_is_known()
        assert _status(trial, patient) == 'matched'


@pytest.mark.parametrize('bad_number', [3.5, '3.5', '3.0000000000000001', '1e-9999999999999999999999', 'Infinity', 'NaN'])
def test_fractional_episode_number_does_not_merge_into_completed_line(bad_number):
    end = _days_ago(75)
    surface = _Surface(_Record(
        disease=DISEASE,
        prior_therapy='More than two lines of therapy',
        first_line_start_date=_days_ago(140),
        first_line_end_date=_days_ago(130),
        second_line_start_date=_days_ago(125),
        second_line_end_date=_days_ago(115),
        later_therapies=[
            {
                'lineNumber': 3,
                'therapy': 'Pomalidomide',
                'startDate': _days_ago(110).isoformat(),
                'endDate': end.isoformat(),
            },
            {
                'lineNumber': bad_number,
                'therapy': 'Carfilzomib',
                'endDate': None,
            },
        ],
        last_treatment=end,
    ))
    assert surface.last_treatment is None
    assert not PatientInfoAttributes(surface).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, surface) == 'unknown'


@pytest.mark.parametrize('bad_number', [0, -1])
def test_invalid_episode_numbers_are_unresolved(bad_number):
    end = _days_ago(75)
    surface = _Surface(_Record(
        disease=DISEASE,
        therapy_lines_count=2,
        first_line_start_date=_days_ago(120),
        first_line_end_date=end,
        later_therapies=[{'lineNumber': bad_number, 'therapy': 'Pomalidomide'}],
        last_treatment=end,
    ))
    assert surface.last_treatment is None
    assert not PatientInfoAttributes(surface).last_treatment_is_known()


@pytest.mark.parametrize('id_field, empty', [
    ('second_line_therapy_id', 0),
    ('second_line_therapy_id', '0'),
    ('second_line_component_ids', {}),
    ('later_therapy_ids', [0]),
    ('later_therapy_ids', ['0']),
    ('later_therapy_ids', '[]'),
    ('later_therapy_ids', '[0]'),
    ('later_therapy_ids', {}),
    ('later_component_ids', [0]),
])
def test_empty_omop_concept_sentinels_are_not_line_evidence(id_field, empty):
    end = _days_ago(75)
    surface = _Surface(_Record(
        disease=DISEASE,
        therapy_lines_count=1,
        first_line_start_date=_days_ago(120),
        first_line_end_date=end,
        last_treatment=end,
        **{id_field: empty},
    ))
    assert surface.last_treatment == end
    assert PatientInfoAttributes(surface).last_treatment_is_known()


def test_inline_promop_only_evidence_triggers_promop_guard():
    first_date = _days_ago(75)
    patient = _build_in_memory({
        'disease': DISEASE,
        'first_line_therapy': 'VRd',
        'first_line_date': first_date.isoformat(),
        'second_line_progression_date': _days_ago(20).isoformat(),
        'last_treatment': first_date.isoformat(),
    }, strict=True)
    assert patient.last_treatment is None
    assert not PatientInfoAttributes(patient).last_treatment_is_known()


def test_malformed_later_rows_snapshot_is_preserved():
    end = _days_ago(75)
    base = {
        'disease': DISEASE,
        'therapy_lines_count': 1,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
    }
    baseline = build_patient_info_from_promop_row(dict(base))
    assert baseline.last_treatment == end
    assert PatientInfoAttributes(baseline).last_treatment_is_known()

    malformed = {**base, 'later_therapies': {
        'lineNumber': 4, 'startDate': _days_ago(10).isoformat(),
    }}
    built = build_patient_info_from_promop_row(dict(malformed))
    inline = _build_in_memory(normalize_promop_row(dict(malformed)), strict=True)
    for patient in (built, inline):
        assert patient.last_treatment is None
        assert not PatientInfoAttributes(patient).last_treatment_is_known()


@pytest.mark.parametrize('omop', [False, True], ids=['legacy', 'omop'])
def test_inline_python_repr_later_rows_are_decoded_for_washout(omop):
    from django.test import override_settings
    from trials.services.patient_info.promop_adapter import normalize_promop_row

    end = _days_ago(75)
    row = {
        'disease': DISEASE,
        'therapy_lines_count': 2,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(100).isoformat(),
        'last_treatment': end.isoformat(),
        'later_therapies': str([{
            'lineNumber': 3,
            'therapy': 'Pomalidomide',
            'startDate': _days_ago(100).isoformat(),
            'endDate': end.isoformat(),
        }]),
    }
    with override_settings(EXACT_OMOP_THERAPY=omop):
        built = build_patient_info_from_promop_row(dict(row))
        inline_raw = _build_in_memory(dict(row), strict=True)
        normalized = normalize_promop_row(dict(row))
        inline_normalized = _build_in_memory(dict(normalized), strict=True)
        import json
        from rest_framework.renderers import JSONRenderer
        posted = json.loads(JSONRenderer().render(normalized))
        inline_posted = _build_in_memory(posted, strict=True)
    for patient in (built, inline_raw, inline_normalized, inline_posted):
        assert patient.last_treatment == end
        assert PatientInfoAttributes(patient).last_treatment_is_known()


def test_unreadable_later_rows_keep_washout_unknown():
    end = _days_ago(75)
    base = {
        'disease': DISEASE,
        'therapy_lines_count': 1,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
    }
    baseline = build_patient_info_from_promop_row(dict(base))
    assert baseline.last_treatment == end
    assert PatientInfoAttributes(baseline).last_treatment_is_known()

    for row in (
        {**base, 'later_therapies': '[unreadable'},
        {**base, 'laterTherapies': '[unreadable'},
    ):
        built = build_patient_info_from_promop_row(dict(row))
        inline = _build_in_memory(dict(row), strict=False)
        for patient in (built, inline):
            assert patient.last_treatment is None
            assert not PatientInfoAttributes(patient).last_treatment_is_known()


def test_nonfinite_episode_number_keeps_washout_unknown():
    end = _days_ago(75)
    patient = _build_in_memory({
        'disease': DISEASE,
        'therapy_lines_count': 2,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(100).isoformat(),
        'last_treatment': end.isoformat(),
        'later_therapies': [{
            'lineNumber': float('inf'),
            'therapy': 'Pomalidomide',
            'startDate': _days_ago(100).isoformat(),
            'endDate': end.isoformat(),
        }],
    }, strict=True)
    assert patient.last_treatment is None
    assert not PatientInfoAttributes(patient).last_treatment_is_known()


@pytest.mark.parametrize('bad_number', [float('inf'), float('nan')])
def test_legacy_nonfinite_episode_number_keeps_washout_unknown(bad_number):
    dated = _days_ago(75)
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='More than two lines of therapy',
        later_therapy='Pomalidomide',
        later_date=dated,
        later_therapies=[{
            'lineNumber': bad_number,
            'therapy': 'Pomalidomide',
            'date': dated.isoformat(),
        }],
        last_treatment=dated,
    )
    assert not PatientInfoAttributes(patient).last_treatment_is_known()


def test_python_repr_later_rows_with_container_therapy_do_not_crash():
    end = _days_ago(75)
    built = build_patient_info_from_promop_row({
        'disease': DISEASE,
        'therapy_lines_count': 3,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(110).isoformat(),
        'second_line_start_date': _days_ago(105).isoformat(),
        'second_line_end_date': _days_ago(100).isoformat(),
        'last_treatment': end.isoformat(),
        'later_therapies': str([{
            'lineNumber': 3,
            'therapy': ['bad'],
            'startDate': _days_ago(95).isoformat(),
            'endDate': end.isoformat(),
        }]),
    })
    assert built.last_treatment == end
    assert PatientInfoAttributes(built).last_treatment_is_known()


@pytest.mark.parametrize('literal', ['()', '1+2j', '[{"lineNumber": 1e309}]'])
def test_malformed_later_evidence_survives_json_round_trip(literal):
    import json
    from rest_framework.renderers import JSONRenderer
    from trials.services.patient_info.promop_adapter import normalize_promop_row

    end = _days_ago(75)
    row = {
        'disease': DISEASE,
        'therapy_lines_count': 1,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
        'later_therapies': literal,
    }
    normalized = normalize_promop_row(dict(row))
    posted = json.loads(JSONRenderer().render(normalized))
    patient = _build_in_memory(posted, strict=True)
    assert patient.last_treatment is None
    assert not PatientInfoAttributes(patient).last_treatment_is_known()


def test_promop_adapter_decodes_python_repr_json_fields():
    built = build_patient_info_from_promop_row({
        'disease': DISEASE,
        'therapy_lines_count': 1,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(75).isoformat(),
        'last_treatment': _days_ago(75).isoformat(),
        'supportive_therapies': str([{'therapy': 'denosumab'}]),
        'genetic_mutations': str([{'gene': 'TP53'}]),
    })
    assert built.supportive_therapies
    assert built.supportive_therapies[0].get('therapy') == 'denosumab'
    assert built.genetic_mutations
    assert built.genetic_mutations[0].get('gene')


@pytest.mark.parametrize('field, expected_known', [
    ('genetic_mutations', True),
    ('later_therapies', False),
])
def test_promop_builder_handles_deeply_nested_json_string(field, expected_known):
    end = _days_ago(75)
    built = build_patient_info_from_promop_row({
        'disease': DISEASE,
        'therapy_lines_count': 1,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
        field: '[' * 16000 + ']' * 16000,
    })
    assert PatientInfoAttributes(built).last_treatment_is_known() is expected_known


def test_promop_adapter_keeps_explicit_no_transplant_string():
    from exact_matching.patient_info.configs import sct_value_is_none

    built = build_patient_info_from_promop_row({
        'disease': DISEASE,
        'therapy_lines_count': 1,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(75).isoformat(),
        'last_treatment': _days_ago(75).isoformat(),
        'stem_cell_transplant_history': 'None',
    })
    assert sct_value_is_none(built.stem_cell_transplant_history)


def test_inline_blank_later_rows_do_not_hide_confirmed_first_line():
    end = _days_ago(75)
    patient = _build_in_memory({
        'disease': DISEASE,
        'therapy_lines_count': 1,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
        'later_therapies': '   ',
    }, strict=True)
    assert patient.last_treatment == end
    assert PatientInfoAttributes(patient).last_treatment_is_known()


@pytest.mark.parametrize('deep_value', [
    '[' * 2000 + ']' * 2000,
    pytest.param(None, id='nested-list'),
])
def test_deeply_nested_concept_evidence_is_unresolved_not_a_500(deep_value):
    if deep_value is None:
        deep_value = 0
        for _ in range(2000):
            deep_value = [deep_value]
    end = _days_ago(75)
    patient = _build_in_memory({
        'disease': DISEASE,
        'therapy_lines_count': 1,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': end.isoformat(),
        'last_treatment': end.isoformat(),
        'later_therapy_ids': deep_value,
    }, strict=True)
    assert patient.last_treatment is None
    assert not PatientInfoAttributes(patient).last_treatment_is_known()


def test_nonempty_json_encoded_later_rows_are_decoded_for_washout():
    from trials.services.patient_info.promop_adapter import normalize_promop_row
    import json

    end = _days_ago(75)
    row = {
        'disease': DISEASE,
        'therapy_lines_count': 2,
        'first_line_start_date': _days_ago(120).isoformat(),
        'first_line_end_date': _days_ago(100).isoformat(),
        'last_treatment': end.isoformat(),
        'later_therapies': json.dumps([{
            'lineNumber': 3,
            'therapy': 'Pomalidomide',
            'startDate': _days_ago(100).isoformat(),
            'endDate': end.isoformat(),
        }]),
    }
    built = build_patient_info_from_promop_row(dict(row))
    inline = _build_in_memory(normalize_promop_row(dict(row)), strict=True)
    for patient in (built, inline):
        assert patient.last_treatment == end
        assert PatientInfoAttributes(patient).last_treatment_is_known()


@pytest.mark.parametrize('evidence_field, evidence_value', [
    ('second_line_outcome', 'PD'),
    ('second_line_mrd_status', 'positive'),
    ('later_outcome', 'PD'),
    ('later_mrd_status', 'positive'),
])
def test_legacy_outcome_or_mrd_evidence_makes_latest_line_undated(
    evidence_field, evidence_value,
):
    first_date = _days_ago(75)
    patient = PatientInfo(
        disease=DISEASE,
        prior_therapy='',
        first_line_therapy='VRd',
        first_line_date=first_date,
        last_treatment=first_date,
        **{evidence_field: evidence_value},
    )
    assert not PatientInfoAttributes(patient).last_treatment_is_known()
    trial = TrialFactory(disease=DISEASE, washout_period_duration=50)
    assert _status(trial, patient) == 'unknown'
    assert _trial_status(trial, patient) == 'potential'
