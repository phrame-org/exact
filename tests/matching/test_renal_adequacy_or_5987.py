"""Renal adequacy as an OR list of extracted criteria (cb#5987).

Ported from CancerBot, where both matching paths are covered per state: the
per-trial verdict (`attr_match_status`) and the search filter
(`filter_by_patient_info`). EXACT adds the SQL-vs-matcher equivalence check so
the two paths cannot drift apart.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from exact_matching.patient_record import PatientRecordSurface

from trials.models import Trial
from trials.services.matching import status_equivalence as se
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.patient_info.patient_info_attributes import PatientInfoAttributes
from trials.services.user_to_trial_attr_matcher import UserToTrialAttrMatcher
from trials.services.user_to_trial_attrs_mapper import UserToTrialAttrsMapper
from trials.services.patient_info.renal_adequacy import ALL_CODES
from tests.factories import TrialFactory

LAB_FIELDS = (
    'estimated_glomerular_filtration_rate',
    'creatinine_clearance_rate',
    'serum_creatinine_level',
    'serum_creatinine_level_units',
    'ethnicity',
    'gender',
)
LAB_DEFAULTS = {
    'estimated_glomerular_filtration_rate': None,
    'creatinine_clearance_rate': None,
    'serum_creatinine_level': None,
    'serum_creatinine_level_units': 'MG/DL',
    'ethnicity': None,
    'gender': None,
}


def make_patient(**labs):
    values = {**LAB_DEFAULTS, **labs}
    return PatientInfo(disease='Multiple Myeloma', patient_age=60, **values)


def codes(patient_info):
    return {c for c in PatientInfoAttributes(patient_info).renal_adequacy_criteria.split(',') if c}


def verdict(trial, patient_info):
    return UserToTrialAttrMatcher(trial, patient_info).attr_match_status('renal_adequacy_criteria')


def search_ids(patient_info):
    scope, _traces = Trial.objects.filter_by_patient_info(patient_info)
    return set(scope.values_list('id', flat=True))


def trial(**kwargs):
    return TrialFactory(disease='Multiple Myeloma', **kwargs)


# ---------------------------------------------------------------------------
# Patient-side derivation
# ---------------------------------------------------------------------------

class TestRenalAdequacyDerivation:
    def test_egfr_is_a_monotone_floor_set(self):
        pi = make_patient(estimated_glomerular_filtration_rate=65)
        assert codes(pi) == {
            'egfr_gte_60', 'egfr_gte_50', 'egfr_gte_45', 'egfr_gte_40', 'egfr_gte_30',
        }
        assert not PatientInfoAttributes(pi).is_attr_blank('renal_adequacy_criteria')

    def test_zero_egfr_is_a_known_failure_not_an_unknown(self):
        pi = make_patient(estimated_glomerular_filtration_rate=0)
        attrs = PatientInfoAttributes(pi)
        assert codes(pi) == set()
        assert attrs.renal_adequacy_has_inputs
        assert not attrs.is_attr_blank('renal_adequacy_criteria')
        unknown = attrs.renal_adequacy_criteria_all_unknown_codes
        assert 'egfr_gte_30' not in unknown
        assert 'crcl_gte_30' in unknown
        assert 'yes' in unknown

    def test_no_inputs_is_blank(self):
        pi = make_patient()
        attrs = PatientInfoAttributes(pi)
        assert codes(pi) == set()
        assert not attrs.renal_adequacy_has_inputs
        assert attrs.is_attr_blank('renal_adequacy_criteria')
        assert attrs.renal_adequacy_criteria_all_unknown_codes == ALL_CODES

    def test_serum_creatinine_ceiling_is_monotone(self):
        pi = make_patient(
            serum_creatinine_level=Decimal('1.60'),
            ethnicity='caucasian_or_european',
            gender='M',
        )
        patient_codes = codes(pi)
        assert {'scr_mg_dl_lte_1_6', 'scr_mg_dl_lte_2_0', 'scr_mg_dl_lte_2_5'} <= patient_codes
        assert 'scr_mg_dl_lte_1_5' not in patient_codes
        # 1.6 / 1.3 = 1.2307, so both ULN ceilings are met.
        assert {'scr_uln_lte_1_5', 'scr_uln_lte_2_0'} <= patient_codes

    def test_uln_boundary_uses_decimal_not_float(self):
        # 2.10 / 1.4 is 1.5000000000000002 as a float; it must satisfy 1.5.
        pi = make_patient(
            serum_creatinine_level=Decimal('2.10'),
            ethnicity='african_or_black',
            gender='M',
        )
        assert 'scr_uln_lte_1_5' in codes(pi)

        pi = make_patient(
            serum_creatinine_level=Decimal('2.11'),
            ethnicity='african_or_black',
            gender='M',
        )
        assert 'scr_uln_lte_1_5' not in codes(pi)

    def test_micromoles_are_converted_to_mg_dl(self):
        pi = make_patient(
            serum_creatinine_level=Decimal('150'),
            serum_creatinine_level_units='MICROMOLES/L',
            ethnicity='caucasian_or_european',
            gender='M',
        )
        attrs = PatientInfoAttributes(pi)
        assert 'scr_mg_dl_lte_1_5' not in codes(pi)
        assert {'scr_mg_dl_lte_2_0', 'scr_mg_dl_lte_2_5'} <= codes(pi)
        assert 'scr_uln_lte_1_5' in codes(pi)
        assert attrs.renal_adequacy_has_inputs

    def test_a_padded_mg_dl_unit_is_not_mis_converted(self):
        """A padded ' MG/DL ' must not take the SI divide branch (codex review)."""
        pi = make_patient(
            serum_creatinine_level=Decimal('3.0'),
            serum_creatinine_level_units=' MG/DL ',
            gender='M',
        )
        assert 'scr_mg_dl_lte_3_0' in codes(pi)
        assert 'scr_mg_dl_lte_2_5' not in codes(pi)
        # A unit the calculator cannot read stays unknown, never eGFR 263.
        assert not any(c.startswith('egfr_') for c in codes(pi))

    def test_blank_creatinine_unit_is_unknown_not_mg_dl(self):
        pi = make_patient(
            serum_creatinine_level=Decimal('1.20'),
            serum_creatinine_level_units='',
            ethnicity='caucasian_or_european',
            gender='M',
        )
        attrs = PatientInfoAttributes(pi)
        assert not any(c.startswith('scr_') for c in codes(pi))
        assert not attrs.renal_adequacy_has_inputs
        assert 'scr_mg_dl_lte_2_5' in attrs.renal_adequacy_criteria_all_unknown_codes

    def test_zero_creatinine_is_not_a_measurement(self):
        pi = make_patient(
            serum_creatinine_level=Decimal('0'),
            serum_creatinine_level_units='MG/DL',
            ethnicity='caucasian_or_european',
            gender='M',
        )
        attrs = PatientInfoAttributes(pi)
        assert not any(c.startswith('scr_') for c in codes(pi))
        assert 'scr_uln_lte_2_0' in attrs.renal_adequacy_criteria_all_unknown_codes

    def test_yes_is_always_unknown(self):
        assert 'yes' in PatientInfoAttributes(PatientInfo()).renal_adequacy_criteria_all_unknown_codes

    def test_unit_case_does_not_make_creatinine_unknown(self):
        pi = make_patient(
            serum_creatinine_level=Decimal('1.20'),
            serum_creatinine_level_units='mg/dL',
            ethnicity='caucasian_or_european',
            gender='M',
        )
        assert 'scr_mg_dl_lte_2_0' in codes(pi)


# ---------------------------------------------------------------------------
# Matcher verdict — OR across the extracted criteria
# ---------------------------------------------------------------------------

class TestRenalAdequacyMatcher:
    @pytest.mark.django_db
    def test_any_one_criterion_satisfies_the_or(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_60', 'crcl_gte_60'])
        pi = make_patient(estimated_glomerular_filtration_rate=65)
        assert verdict(t, pi) == 'matched'

    @pytest.mark.django_db
    def test_both_criteria_fail_is_a_confirmed_mismatch(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_60', 'crcl_gte_60'])
        pi = make_patient(
            estimated_glomerular_filtration_rate=55,
            creatinine_clearance_rate=55,
        )
        assert verdict(t, pi) == 'not_matched'

    @pytest.mark.django_db
    def test_missing_source_for_one_arm_is_unknown(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_60'])
        pi = make_patient(creatinine_clearance_rate=55)
        assert verdict(t, pi) == 'unknown'

    @pytest.mark.django_db
    def test_lower_floor_matches_a_higher_egfr(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_50'])
        pi = make_patient(estimated_glomerular_filtration_rate=65)
        assert verdict(t, pi) == 'matched'

    @pytest.mark.django_db
    def test_no_inputs_is_unknown_for_a_gated_trial(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_60'])
        pi = make_patient()
        assert verdict(t, pi) == 'unknown'
        assert verdict(trial(), pi) == 'matched'

    @pytest.mark.django_db
    def test_yes_only_is_potential(self):
        t = trial(renal_adequacy_criteria_required=['yes'])
        pi = make_patient(estimated_glomerular_filtration_rate=65)
        assert verdict(t, pi) == 'unknown'

    @pytest.mark.django_db
    def test_no_list_is_not_a_restriction(self):
        t = trial()
        pi = make_patient(estimated_glomerular_filtration_rate=20)
        assert verdict(t, pi) == 'matched'


# ---------------------------------------------------------------------------
# Record-backed surface: a deliberate creatinine clear
# ---------------------------------------------------------------------------

class _Record:
    """A PROMOP row: unset columns are NULL, not missing."""

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return None


class _BoundSurface(PatientRecordSurface):
    # The matcher reads the schema off the host's PatientInfo class.
    _meta = PatientInfo._meta


def _cleared_pair_surface(**fields):
    """A record whose creatinine pair was cleared but whose canonical mg/dL
    column (and nothing else) still stands, as PROMOP leaves it after a clear."""
    values = {
        'disease': 'Multiple Myeloma',
        # A reachable Person proves the age is not the unknown-DOB sentinel.
        'person': SimpleNamespace(year_of_birth=1965),
        'patient_age': 60,
        'gender': 'M',
        'serum_creatinine_level': None,
        'serum_creatinine_level_units': None,
        'serum_creatinine_mg_dl': Decimal('1.0'),
        'estimated_glomerular_filtration_rate': None,
        'egfr_ml_min_173m2': None,
        'creatinine_clearance_rate': None,
        'creatinine_clearance_ml_min': None,
    }
    values.update(fields)
    return _BoundSurface(_Record(**values))


class TestRenalAdequacyStoredEgfrPrecedence:
    def test_stored_egfr_is_published_but_pair_still_screens_the_worse_value(self):
        surface = _cleared_pair_surface(
            serum_creatinine_level=Decimal('3.0'),
            serum_creatinine_level_units='MG/DL',
            serum_creatinine_mg_dl=Decimal('3.0'),
            creatinine_clearance_rate=110,
            estimated_glomerular_filtration_rate=90,
        )
        assert surface.estimated_glomerular_filtration_rate == 90
        attrs = PatientInfoAttributes(surface)
        assert attrs._screening_egfr == 23.06
        assert attrs.renal_adequacy_status is False
        assert 'egfr_gte_30' not in codes(surface)

    def test_stored_zero_is_published_and_screens_as_zero(self):
        surface = _cleared_pair_surface(
            serum_creatinine_level=Decimal('0.8'),
            serum_creatinine_level_units='MG/DL',
            serum_creatinine_mg_dl=Decimal('0.8'),
            creatinine_clearance_rate=110,
            estimated_glomerular_filtration_rate=0,
        )
        assert surface.estimated_glomerular_filtration_rate == 0
        attrs = PatientInfoAttributes(surface)
        assert attrs._screening_egfr == 0
        assert attrs.renal_adequacy_status is False
        assert 'egfr_gte_30' not in codes(surface)


class TestRenalAdequacyRecordBackedClear:
    def test_a_cleared_pair_does_not_derive_egfr_from_the_canonical_fallback(self):
        surface = _cleared_pair_surface()
        assert not any(c.startswith('egfr_') for c in codes(surface))
        # CB parity: the scr_* arms still read the canonical mg/dL column
        # through the surface mapping; only the eGFR re-derivation is guarded
        # (the separate scr-arm decision is upstream, in CB).
        assert 'scr_mg_dl_lte_1_2' in codes(surface)

    @pytest.mark.django_db
    def test_the_screening_egfr_ignores_the_canonical_fallback_too(self):
        surface = _cleared_pair_surface()
        attrs = PatientInfoAttributes(surface)
        assert attrs._screening_egfr is None
        assert attrs.renal_adequacy_status is False

        with_clearance = _cleared_pair_surface(creatinine_clearance_rate=110)
        assert PatientInfoAttributes(with_clearance)._screening_egfr is None
        assert PatientInfoAttributes(with_clearance).renal_adequacy_status is False

    @pytest.mark.django_db
    def test_an_egfr_only_trial_is_unknown_and_stays_in_search(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_60'])
        surface = _cleared_pair_surface()
        assert verdict(t, surface) == 'unknown'
        assert t.id in search_ids(surface)

    @pytest.mark.django_db
    def test_the_promop_row_builder_keeps_the_clear_too(self):
        from trials.services.patient_info.promop_adapter import (
            build_patient_info_from_promop_row,
        )

        pi = build_patient_info_from_promop_row({
            'disease': 'Multiple Myeloma',
            'patient_age': 60,
            'gender': 'M',
            'serum_creatinine_level': None,
            'serum_creatinine_level_units': None,
            'serum_creatinine_mg_dl': 1.0,
        })
        assert not any(c.startswith('egfr_') for c in codes(pi))
        # The canonical column still feeds the scr_* arm (CB parity).
        assert 'scr_mg_dl_lte_1_2' in codes(pi)

    @pytest.mark.django_db
    def test_the_row_builder_normalises_si_spellings(self):
        from trials.services.patient_info.promop_adapter import (
            build_patient_info_from_promop_row,
        )

        pi = build_patient_info_from_promop_row({
            'disease': 'Multiple Myeloma',
            'patient_age': 40,
            'gender': 'F',
            'serum_creatinine_level': 101.1,
            'serum_creatinine_level_units': 'UMOL/L',
        })
        assert pi.estimated_glomerular_filtration_rate == 62.19

    @pytest.mark.django_db
    def test_an_explicit_null_unit_beside_a_reading_is_unknown(self):
        from trials.services.patient_info.promop_adapter import (
            build_patient_info_from_promop_row,
        )

        pi = build_patient_info_from_promop_row({
            'disease': 'Multiple Myeloma',
            'patient_age': 60,
            'gender': 'M',
            'serum_creatinine_level': 1.0,
            'serum_creatinine_level_units': None,
        })
        assert pi.estimated_glomerular_filtration_rate is None

    @pytest.mark.django_db
    def test_building_the_same_row_twice_keeps_the_clear(self):
        from trials.services.patient_info.promop_adapter import (
            build_patient_info_from_promop_row,
        )

        row = {
            'disease': 'Multiple Myeloma',
            'patient_age': 60,
            'gender': 'M',
            'serum_creatinine_level': None,
            'serum_creatinine_level_units': None,
            'serum_creatinine_mg_dl': 1.0,
        }
        first = build_patient_info_from_promop_row(row)
        second = build_patient_info_from_promop_row(row)
        assert first.estimated_glomerular_filtration_rate is None
        assert second.estimated_glomerular_filtration_rate is None

    def test_inline_metadata_cannot_forge_a_clear(self):
        from trials.services.patient_info.resolve import _build_in_memory

        base = {
            'disease': 'Multiple Myeloma',
            'patient_age': 60,
            'gender': 'M',
            'serum_creatinine_level': 3.0,
            'serum_creatinine_level_units': 'MG/DL',
            'estimated_glomerular_filtration_rate': 90,
        }
        # A string 'false' is not provenance.
        pi = _build_in_memory({**base, '_creatinine_pair_cleared': 'false'})
        assert pi.estimated_glomerular_filtration_rate < 30
        # A literal true without the canonical source cannot claim a clear.
        pi = _build_in_memory({**base, '_creatinine_pair_cleared': True})
        assert pi.estimated_glomerular_filtration_rate < 30

    @pytest.mark.django_db
    def test_a_fresh_reading_after_a_clear_is_derived(self):
        """A row that later stores 3 mg/dL must be re-derived, not trusted."""
        from trials.services.patient_info.promop_adapter import normalize_promop_row
        from trials.services.patient_info.resolve import _build_in_memory

        row = normalize_promop_row({
            'disease': 'Multiple Myeloma',
            'patient_age': 60,
            'gender': 'M',
            'serum_creatinine_level': None,
            'serum_creatinine_level_units': None,
            'serum_creatinine_mg_dl': 1.0,
        })
        # The adapter keeps the pair null and the canonical column separate.
        assert row.get('serum_creatinine_level') is None
        # The patient later records a fresh, much worse reading.
        row.update({
            'serum_creatinine_level': 3.0,
            'serum_creatinine_level_units': 'MG/DL',
            'estimated_glomerular_filtration_rate': 90,
        })
        pi = _build_in_memory(row)
        assert 'egfr_gte_60' not in codes(pi)
        assert 'egfr_gte_30' not in codes(pi)
        # The builder must reach the same answer from the same row.
        from trials.services.patient_info.promop_adapter import (
            build_patient_info_from_promop_row,
        )
        built = build_patient_info_from_promop_row(dict(row))
        assert 'egfr_gte_60' not in codes(built)
        assert 'egfr_gte_30' not in codes(built)

    @pytest.mark.parametrize('unit', [' MICROMOLES/L ', 'MICROMOL/L'])
    def test_both_read_paths_normalise_the_same_si_spellings(self, unit):
        from trials.services.patient_info.promop_adapter import (
            build_patient_info_from_promop_row,
        )

        built = build_patient_info_from_promop_row({
            'disease': 'Multiple Myeloma',
            'patient_age': 40,
            'gender': 'F',
            'serum_creatinine_level': 101.1,
            'serum_creatinine_level_units': unit,
        })
        surface = _BoundSurface(_Record(
            disease='Multiple Myeloma',
            person=SimpleNamespace(year_of_birth=1986),
            patient_age=40,
            gender='F',
            serum_creatinine_level=101.1,
            serum_creatinine_level_units=unit,
        ))
        assert built.estimated_glomerular_filtration_rate == 62.19
        assert surface.estimated_glomerular_filtration_rate == 62.19

    def test_the_inline_builder_normalises_an_si_unit(self):
        from trials.services.patient_info.resolve import _build_in_memory

        pi = _build_in_memory({
            'disease': 'Multiple Myeloma',
            'patient_age': 60,
            'gender': 'M',
            'serum_creatinine_level': 265.26,
            'serum_creatinine_level_units': 'UMOL/L',
            'estimated_glomerular_filtration_rate': 90,
            'creatinine_clearance_rate': 110,
        }, strict=True)
        assert 'egfr_gte_60' not in codes(pi)

    def test_the_shared_clean_row_keeps_an_explicit_null_unit(self):
        from trials.management.commands.fetch_exact_for_patients import _clean_row
        from trials.services.patient_info.resolve import _build_in_memory

        cleaned = _clean_row({
            'disease': 'Multiple Myeloma',
            'patient_age': 60,
            'gender': 'M',
            'serum_creatinine_level': 1.0,
            'serum_creatinine_level_units': None,
        })
        assert cleaned.get('serum_creatinine_level_units') == ''
        pi = _build_in_memory(cleaned, strict=True)
        assert not any(c.startswith('egfr_') for c in codes(pi))

    @pytest.mark.django_db
    def test_the_normalized_inline_row_keeps_the_clear(self):
        """The clear survives the normalize -> inline round trip as data."""
        from trials.services.patient_info.promop_adapter import normalize_promop_row
        from trials.services.patient_info.resolve import _build_in_memory

        normalized = normalize_promop_row({
            'disease': 'Multiple Myeloma',
            'patient_age': 60,
            'gender': 'M',
            'serum_creatinine_level': None,
            'serum_creatinine_level_units': None,
            'serum_creatinine_mg_dl': 1.0,
        })
        assert normalized.get('serum_creatinine_level') is None
        pi = _build_in_memory(normalized, strict=True)
        assert not any(c.startswith('egfr_') for c in codes(pi))
        assert 'scr_mg_dl_lte_1_2' in codes(pi)

    @pytest.mark.django_db
    def test_sql_and_matcher_agree_for_a_cleared_pair(self):
        trial(renal_adequacy_criteria_required=['egfr_gte_60'])
        trial(renal_adequacy_criteria_required=['crcl_gte_60'])
        surface = _cleared_pair_surface()
        assert se.compare(Trial.objects.all(), surface) == []


# ---------------------------------------------------------------------------
# Search filter
# ---------------------------------------------------------------------------

class TestRenalAdequacySearch:
    @pytest.mark.django_db
    def test_or_match_includes_trial(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_60', 'crcl_gte_60'])
        pi = make_patient(creatinine_clearance_rate=65)
        assert t.id in search_ids(pi)

    @pytest.mark.django_db
    def test_confirmed_failure_excludes_trial(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_60'])
        pi = make_patient(estimated_glomerular_filtration_rate=20)
        assert t.id not in search_ids(pi)

    @pytest.mark.django_db
    def test_undeterminable_arm_keeps_trial_in_scope(self):
        t = trial(renal_adequacy_criteria_required=['crcl_gte_60'])
        pi = make_patient(estimated_glomerular_filtration_rate=65)
        assert t.id in search_ids(pi)

    @pytest.mark.django_db
    def test_yes_only_trial_stays_a_candidate(self):
        t = trial(renal_adequacy_criteria_required=['yes'])
        pi = make_patient(estimated_glomerular_filtration_rate=20)
        assert t.id in search_ids(pi)

    @pytest.mark.django_db
    def test_empty_list_is_unconstrained(self):
        empty = trial()
        pi = make_patient(estimated_glomerular_filtration_rate=20)
        assert empty.id in search_ids(pi)

    @pytest.mark.django_db
    def test_no_inputs_skips_the_filter(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_60'])
        pi = make_patient()
        assert t.id in search_ids(pi)

    @pytest.mark.django_db
    @pytest.mark.parametrize('labs', [
        {'estimated_glomerular_filtration_rate': 65},
        {'estimated_glomerular_filtration_rate': 20},
        {'creatinine_clearance_rate': 55},
        {},
    ])
    def test_sql_and_matcher_agree(self, labs):
        trial(renal_adequacy_criteria_required=['egfr_gte_60', 'crcl_gte_60'])
        trial(renal_adequacy_criteria_required=['yes'])
        trial()
        pi = make_patient(**labs)
        assert se.compare(Trial.objects.all(), pi) == []


# ---------------------------------------------------------------------------
# Potential counts and fill-in rows
# ---------------------------------------------------------------------------

class TestRenalAdequacyPresentation:
    @pytest.mark.django_db
    def test_empty_list_is_not_potential_but_a_gated_list_is(self):
        unmatched = trial(renal_adequacy_criteria_required=['egfr_gte_60'])
        empty = trial()
        pi = make_patient(estimated_glomerular_filtration_rate=20)
        rows = {
            t.id: t
            for t in Trial.objects.filter(id__in=[unmatched.id, empty.id])
            .with_potential_attrs_count(pi)
        }
        assert rows[empty.id].potential_attrs_count == 0
        assert rows[unmatched.id].potential_attrs_count == 1

    def test_counts_only_sql_reads_an_empty_list_as_no_constraint(self):
        res = UserToTrialAttrsMapper().potential_attrs_to_check(
            patient_info=None, counts={'renal_adequacy_criteria': 1},
        )
        sql = res['renal_adequacy_criteria']
        assert "renal_adequacy_criteria_required = '[]'::jsonb" in sql

    @pytest.mark.django_db
    def test_yes_only_trial_does_not_advertise_labs_as_fill_in(self):
        t = trial(renal_adequacy_criteria_required=['yes'])
        attrs = UserToTrialAttrsMapper().potential_attrs_for_trial(
            t, {'renal_adequacy_criteria': 1},
        )
        assert attrs == []

    @pytest.mark.django_db
    def test_numeric_trial_offers_the_editable_labs(self):
        t = trial(renal_adequacy_criteria_required=['egfr_gte_60'])
        attrs = UserToTrialAttrsMapper().potential_attrs_for_trial(
            t, {'renal_adequacy_criteria': 1},
        )
        assert {item['userAttributeName'] for item in attrs} == {
            'serumCreatinineLevel', 'creatinineClearanceRate', 'ethnicity', 'gender',
        }
