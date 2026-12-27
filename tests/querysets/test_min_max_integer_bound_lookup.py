"""Integer trial bounds use directional rounding for fractional readings (#6263)."""
from decimal import Decimal

import pytest

from exact_matching.querysets.trial import _integer_bound_lookup_value
from trials.models import Trial
from tests.factories import TrialFactory

MIN_FIELD = 'estimated_glomerular_filtration_rate_min'
MAX_FIELD = 'estimated_glomerular_filtration_rate_max'
DISEASE = 'multiple myeloma'


@pytest.mark.parametrize('value,expected_min,expected_max', [
    (Decimal('60.5'), 60, 61),
    (Decimal('59.5'), 59, 60),
    (Decimal('60.000000000000001'), 60, 61),
    (Decimal('-0.5'), -1, 0),
    (Decimal('-1.5'), -2, -1),
    (60.5, 60, 61),
    (59.5, 59, 60),
    (-0.5, -1, 0),
    (-1.5, -2, -1),
])
def test_integer_field_fractions_round_directionally(value, expected_min, expected_max):
    assert _integer_bound_lookup_value(Trial, MIN_FIELD, value, ceiling=False) == expected_min
    assert _integer_bound_lookup_value(Trial, MAX_FIELD, value, ceiling=True) == expected_max


@pytest.mark.parametrize('value', [
    Decimal('60'),
    Decimal('60.0'),
    60.0,
    60,
    -2,
])
def test_integral_values_are_left_unchanged(value):
    assert _integer_bound_lookup_value(Trial, MIN_FIELD, value, ceiling=False) == value
    assert _integer_bound_lookup_value(Trial, MAX_FIELD, value, ceiling=True) == value


@pytest.mark.parametrize('ceiling', [False, True])
@pytest.mark.parametrize('field_name,value', [
    # DecimalField trial bound.
    ('hemoglobin_level_min', Decimal('10.5')),
    ('hemoglobin_level_max', Decimal('10.5')),
    # FloatField trial bound.
    ('prothrombin_time_uln_min', Decimal('1.25')),
    ('prothrombin_time_uln_max', Decimal('1.25')),
])
def test_decimal_and_float_trial_bounds_are_not_rounded(field_name, value, ceiling):
    result = _integer_bound_lookup_value(Trial, field_name, value, ceiling=ceiling)
    assert result is value


def test_non_numeric_and_unknown_field_values_are_unchanged():
    assert _integer_bound_lookup_value(Trial, MIN_FIELD, '60.5', ceiling=False) == '60.5'
    assert _integer_bound_lookup_value(Trial, MIN_FIELD, None, ceiling=False) is None
    assert _integer_bound_lookup_value(Trial, MIN_FIELD, True, ceiling=False) is True
    assert _integer_bound_lookup_value(Trial, MIN_FIELD, float('inf'), ceiling=True) == float('inf')
    assert _integer_bound_lookup_value(Trial, MIN_FIELD, Decimal('NaN'), ceiling=True).is_nan()
    assert _integer_bound_lookup_value(Trial, 'not_a_trial_field', 60.5, ceiling=False) == 60.5


@pytest.mark.django_db
@pytest.mark.parametrize('value,bounds_match', [
    (Decimal('60.5'), {'min': True, 'max': False}),
    (Decimal('59.5'), {'min': False, 'max': True}),
    (60.5, {'min': True, 'max': False}),
    (59.5, {'min': False, 'max': True}),
])
def test_queryset_integer_bounds_match_inclusive_python_semantics(value, bounds_match):
    min_trial = TrialFactory(disease=DISEASE, **{MIN_FIELD: 60})
    max_trial = TrialFactory(disease=DISEASE, **{MAX_FIELD: 60})
    pks = [min_trial.pk, max_trial.pk]

    kept_min = set(
        Trial.objects.filter(pk__in=pks)
        .eligible_for_min_max_value(MIN_FIELD, None, value)
        .values_list('pk', flat=True)
    )
    kept_max = set(
        Trial.objects.filter(pk__in=pks)
        .eligible_for_min_max_value(None, MAX_FIELD, value)
        .values_list('pk', flat=True)
    )
    assert (min_trial.pk in kept_min) is bounds_match['min']
    assert (max_trial.pk in kept_max) is bounds_match['max']


@pytest.mark.django_db
def test_decimal_trial_bounds_keep_exact_sql_comparison():
    min_trial = TrialFactory(disease=DISEASE, hemoglobin_level_min=Decimal('10.2'))
    max_trial = TrialFactory(disease=DISEASE, hemoglobin_level_max=Decimal('10.8'))
    pks = [min_trial.pk, max_trial.pk]

    kept_min = set(
        Trial.objects.filter(pk__in=pks)
        .eligible_for_min_max_value('hemoglobin_level_min', None, Decimal('10.5'))
        .values_list('pk', flat=True)
    )
    kept_max = set(
        Trial.objects.filter(pk__in=pks)
        .eligible_for_min_max_value(None, 'hemoglobin_level_max', Decimal('10.5'))
        .values_list('pk', flat=True)
    )
    # Directional rounding here would turn 10.5 into 10 (min) / 11 (max) and
    # wrongly exclude both trials.
    assert min_trial.pk in kept_min
    assert max_trial.pk in kept_max


@pytest.mark.django_db
def test_float_trial_bounds_keep_exact_sql_comparison():
    min_trial = TrialFactory(disease=DISEASE, prothrombin_time_uln_min=1.2)
    max_trial = TrialFactory(disease=DISEASE, prothrombin_time_uln_max=1.2)
    pks = [min_trial.pk, max_trial.pk]

    kept_min = set(
        Trial.objects.filter(pk__in=pks)
        .eligible_for_min_max_value('prothrombin_time_uln_min', None, Decimal('1.5'))
        .values_list('pk', flat=True)
    )
    kept_max = set(
        Trial.objects.filter(pk__in=pks)
        .eligible_for_min_max_value(None, 'prothrombin_time_uln_max', Decimal('1.1'))
        .values_list('pk', flat=True)
    )
    assert min_trial.pk in kept_min
    assert max_trial.pk in kept_max


@pytest.mark.django_db
def test_equal_bounds_ceiling_is_preserved_with_fractional_values():
    trial = TrialFactory(
        disease=DISEASE,
        **{MIN_FIELD: 60, MAX_FIELD: 60},
    )
    base = Trial.objects.filter(pk=trial.pk)

    # 60.5 exceeds the ceiling 60, while 59.5 satisfies it; equal bounds still
    # make the stored pair a ceiling and skip the floor branch.
    kept_below = base.eligible_for_min_max_value(
        MIN_FIELD, MAX_FIELD, Decimal('60.5'), equal_bounds_are_ceiling=True,
    )
    assert not kept_below.exists()

    kept_above = base.eligible_for_min_max_value(
        MIN_FIELD, MAX_FIELD, Decimal('59.5'), equal_bounds_are_ceiling=True,
    )
    assert kept_above.exists()
