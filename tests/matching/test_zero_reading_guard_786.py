"""The confirmed-zero guard for the blood counts (cb#5986 port, #786).

CB's `TrialQuerySet._narrow_for_zero_readings` excludes a trial whose authored
minimum a patient's CONFIRMED zero reading fails; an unconfirmed zero is the
retired `create_missing_info` seed and stays Unknown. CB keeps that guard in its
own subclass, so the packaged queryset — which EXACT's service uses — kept the
trial for a zero that is a measured answer.

EXACT holds no clinical record, so the package cannot ask `user_confirmed_fields`
or a PROMOP row itself. The host supplies the proof as a marker on the patient
(`exact_matching.patient_info.zero_readings.MARKER`); the guard applies only to
the attributes flagged `zero_is_a_reading`, and only when the marker names the
field. Without it nothing changes.
"""
import pytest

from exact_matching.patient_info.patient_info_attributes import PatientInfoAttributes
from exact_matching.patient_info.zero_readings import MARKER
from trials.models import Trial
from trials.services.patient_info.patient_info import PatientInfo
from tests.factories import TrialFactory

pytestmark = pytest.mark.django_db


LABS = [
    ('absolute_neutrophile_count', 'absolute_neutrophile_count_min', 1000),
    ('platelet_count', 'platelet_count_min', 100000),
    ('hemoglobin_level', 'hemoglobin_level_min', 9),
]


def _patient(**fields):
    from trials.services.patient_info.resolve import _build_in_memory

    return _build_in_memory(dict(disease='multiple myeloma', patient_age=65, **fields))


def _confirmed(patient, *names):
    setattr(patient, MARKER, frozenset(names))
    return patient


@pytest.mark.parametrize('lab, trial_min, minimum', LABS)
def test_a_confirmed_zero_fails_the_authored_minimum(lab, trial_min, minimum):
    """The guard itself: a measured 0 cannot satisfy a positive minimum."""
    trial = TrialFactory(disease='Multiple Myeloma', **{trial_min: minimum})
    patient = _confirmed(_patient(**{lab: 0}), lab)

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    assert trial.id not in set(kept.values_list('id', flat=True))
    assert trial.matching_type(patient) == 'not_eligible'


@pytest.mark.parametrize('lab, trial_min, minimum', LABS)
def test_an_unconfirmed_zero_stays_unknown(lab, trial_min, minimum):
    """A legacy seed zero (no marker) must not exclude the patient anywhere."""
    trial = TrialFactory(disease='Multiple Myeloma', **{trial_min: minimum})
    patient = _patient(**{lab: 0})

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    assert trial.id in set(kept.values_list('id', flat=True))
    assert trial.matching_type(patient) == 'potential'


def test_a_confirmed_zero_satisfies_an_in_band_ceiling():
    """The guard only stops the "not entered" shortcut; the comparison decides.

    The ceiling is inside haemoglobin's sane_range (2–25 g/dL) on purpose: an
    out-of-band bound is nullified by the sanity guard, so the row would be
    kept even if the zero were read as blank and the test would prove nothing.
    """
    trial = TrialFactory(disease='Multiple Myeloma', hemoglobin_level_max=20)
    patient = _confirmed(_patient(hemoglobin_level=0), 'hemoglobin_level')

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    assert trial.id in set(kept.values_list('id', flat=True))
    # An unanswered value would be POTENTIAL here; a measured zero satisfies
    # the ceiling outright.
    assert trial.matching_type(patient) == 'eligible'


def test_a_confirmed_haemoglobin_zero_reaches_crab_and_progression():
    """The one derived consequence, pinned so it is not mistaken for drift.

    A life-threatening haemoglobin is CB's CRAB anaemia criterion, so the
    confirmed zero moves `meets_crab` and the progression derived from it.
    That is the same conclusion CB draws from the same value; it is recorded
    here because the guard's three-lab scope makes it easy to miss.
    """
    from trials.services.patient_info.resolve import _build_in_memory

    payload = {'disease': 'multiple myeloma', 'patient_age': 65,
               'hemoglobin_level': 0}
    unconfirmed = _build_in_memory(dict(payload))
    # The proof has to be there BEFORE normalization: the derivation reads it.
    confirmed = _build_in_memory(
        dict(payload), confirmed_zero_readings=['hemoglobin_level'])

    assert unconfirmed.meets_crab is None and unconfirmed.progression is None
    assert confirmed.meets_crab is True and confirmed.progression == 'active'


@pytest.mark.parametrize('lab, trial_min, minimum', LABS)
def test_a_confirmed_zero_does_not_constrain_a_trial_without_a_floor(lab, trial_min, minimum):
    trial = TrialFactory(disease='Multiple Myeloma')
    patient = _confirmed(_patient(**{lab: 0}), lab)

    kept, _ = Trial.objects.filter_by_patient_info(patient)
    assert trial.id in set(kept.values_list('id', flat=True))
    assert trial.matching_type(patient) == 'eligible'


def test_the_marker_alone_does_not_flag_every_zero():
    """`zero_is_a_reading` is the attribute's opt-in, not the marker's.

    WBC is the deliberate counter-example: it has genuine zeros, but it needs a
    clinical decision and its own write-path provenance, so it keeps the legacy
    "0 means not entered" rule (#5986 scope).
    """
    patient = _confirmed(_patient(white_blood_cell_count=0), 'white_blood_cell_count')
    assert PatientInfoAttributes(patient).is_attr_blank('white_blood_cell_count') is True

    flagged = _confirmed(_patient(hemoglobin_level=0), 'hemoglobin_level')
    assert PatientInfoAttributes(flagged).is_attr_blank('hemoglobin_level') is False
    assert PatientInfoAttributes(_patient(hemoglobin_level=0)).is_attr_blank(
        'hemoglobin_level') is True


@pytest.mark.parametrize('marker', [1, True, 12.5, [{'field': 1}], {'a': 1}])
def test_a_marker_that_cannot_be_read_confirms_nothing(marker):
    """The marker is caller data: a bad shape degrades, it does not raise."""
    patient = _patient(hemoglobin_level=0)
    patient._confirmed_zero_readings = marker

    assert PatientInfoAttributes(patient).is_attr_blank('hemoglobin_level') is True


def test_a_malformed_marker_in_the_payload_is_ignored_not_raised():
    """An inline payload key is as untrusted as every other value in it."""
    from trials.services.patient_info.resolve import _build_in_memory

    patient = _build_in_memory(
        {'disease': 'multiple myeloma', 'hemoglobin_level': 0,
         '_confirmed_zero_readings': 1})

    assert PatientInfoAttributes(patient).is_attr_blank('hemoglobin_level') is True


def test_the_marker_is_accepted_in_either_spelling():
    """The builder snake-cases inbound keys, so camelCase must not be lost."""
    from trials.services.patient_info.resolve import _build_in_memory

    patient = _build_in_memory(
        {'disease': 'multiple myeloma', 'hemoglobin_level': 0,
         '_confirmedZeroReadings': ['hemoglobin_level']})

    assert PatientInfoAttributes(patient).is_attr_blank('hemoglobin_level') is False


@pytest.mark.parametrize('marker', [frozenset({'hemoglobin_level'}),
                                    {'hemoglobin_level': 'patient'},
                                    ['hemoglobin_level'],
                                    'hemoglobin_level'])
def test_the_marker_shapes_the_hosts_may_send(marker):
    """A collection of names, or a mapping keyed by them, is the contract.

    A BARE string is refused: `'hemoglobin_level' in marker` would answer on a
    substring and silently confirm a field nobody named.
    """
    patient = PatientInfo(disease='multiple myeloma', hemoglobin_level=0)
    patient._confirmed_zero_readings = marker

    expected = isinstance(marker, str)
    assert PatientInfoAttributes(patient).is_attr_blank('hemoglobin_level') is (
        marker in (True, 1) or isinstance(marker, str))
