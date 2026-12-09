"""Renal adequacy criteria (#5987).

A trial's renal requirement is a list of criteria that are alternatives (OR):
a patient satisfies the trial when they meet at least one of them. Explicit
AND statements stay in the individual renal attributes (creatinine clearance,
serum creatinine absolute/ULN), so this list is only for OR wording.

The codes are a closed vocabulary. The same mapping drives the trial-side
value options, the patient-side derived set, the matcher's unknown-codes
report and extraction normalization; do not duplicate the list anywhere.

`normalize_uln_ratio` (patient_info_attributes) is used for the ULN-ratio
comparisons, so a boundary such as 2.10 / 1.4 (float 1.5000000000000002)
compares as 1.5 and satisfies ``scr_uln_lte_1_5``.
"""
from decimal import Decimal

# Kinds map to one patient source each. `yes` is qualitative and has no
# source: a patient cannot be shown to satisfy it from laboratory values, so
# it is always reported as unknown (issue decision A).
EGFR = 'egfr'
CRCL = 'crcl'
SCR_MG_DL = 'scr_mg_dl'
SCR_ULN = 'scr_uln'
QUALITATIVE = 'yes'

# Ordered: this order is the option order in the UI and the derived-code order.
RENAL_ADEQUACY_CRITERIA = {
    'egfr_gte_90': {'label': 'eGFR ≥90 mL/min/1.73 m²', 'kind': EGFR, 'threshold': Decimal('90')},
    'egfr_gte_70': {'label': 'eGFR ≥70 mL/min/1.73 m²', 'kind': EGFR, 'threshold': Decimal('70')},
    'egfr_gte_60': {'label': 'eGFR ≥60 mL/min/1.73 m²', 'kind': EGFR, 'threshold': Decimal('60')},
    'egfr_gte_50': {'label': 'eGFR ≥50 mL/min/1.73 m²', 'kind': EGFR, 'threshold': Decimal('50')},
    'egfr_gte_45': {'label': 'eGFR ≥45 mL/min/1.73 m²', 'kind': EGFR, 'threshold': Decimal('45')},
    'egfr_gte_40': {'label': 'eGFR ≥40 mL/min/1.73 m²', 'kind': EGFR, 'threshold': Decimal('40')},
    'egfr_gte_30': {'label': 'eGFR ≥30 mL/min/1.73 m²', 'kind': EGFR, 'threshold': Decimal('30')},
    'crcl_gte_60': {'label': 'Creatinine clearance ≥60 mL/min', 'kind': CRCL, 'threshold': Decimal('60')},
    'crcl_gte_55': {'label': 'Creatinine clearance ≥55 mL/min', 'kind': CRCL, 'threshold': Decimal('55')},
    'crcl_gte_50': {'label': 'Creatinine clearance ≥50 mL/min', 'kind': CRCL, 'threshold': Decimal('50')},
    'crcl_gte_45': {'label': 'Creatinine clearance ≥45 mL/min', 'kind': CRCL, 'threshold': Decimal('45')},
    'crcl_gte_40': {'label': 'Creatinine clearance ≥40 mL/min', 'kind': CRCL, 'threshold': Decimal('40')},
    'crcl_gte_30': {'label': 'Creatinine clearance ≥30 mL/min', 'kind': CRCL, 'threshold': Decimal('30')},
    'crcl_gte_25': {'label': 'Creatinine clearance ≥25 mL/min', 'kind': CRCL, 'threshold': Decimal('25')},
    'crcl_gte_20': {'label': 'Creatinine clearance ≥20 mL/min', 'kind': CRCL, 'threshold': Decimal('20')},
    'scr_uln_lte_1_0': {'label': 'Serum creatinine ≤1.0 × ULN', 'kind': SCR_ULN, 'threshold': Decimal('1.0')},
    'scr_uln_lte_1_5': {'label': 'Serum creatinine ≤1.5 × ULN', 'kind': SCR_ULN, 'threshold': Decimal('1.5')},
    'scr_uln_lte_2_0': {'label': 'Serum creatinine ≤2.0 × ULN', 'kind': SCR_ULN, 'threshold': Decimal('2.0')},
    'scr_uln_lte_2_5': {'label': 'Serum creatinine ≤2.5 × ULN', 'kind': SCR_ULN, 'threshold': Decimal('2.5')},
    'scr_mg_dl_lte_1_2': {'label': 'Serum creatinine ≤1.2 mg/dL', 'kind': SCR_MG_DL, 'threshold': Decimal('1.2')},
    'scr_mg_dl_lte_1_4': {'label': 'Serum creatinine ≤1.4 mg/dL', 'kind': SCR_MG_DL, 'threshold': Decimal('1.4')},
    'scr_mg_dl_lte_1_5': {'label': 'Serum creatinine ≤1.5 mg/dL', 'kind': SCR_MG_DL, 'threshold': Decimal('1.5')},
    'scr_mg_dl_lte_1_6': {'label': 'Serum creatinine ≤1.6 mg/dL', 'kind': SCR_MG_DL, 'threshold': Decimal('1.6')},
    'scr_mg_dl_lte_1_8': {'label': 'Serum creatinine ≤1.8 mg/dL', 'kind': SCR_MG_DL, 'threshold': Decimal('1.8')},
    'scr_mg_dl_lte_2_0': {'label': 'Serum creatinine ≤2.0 mg/dL', 'kind': SCR_MG_DL, 'threshold': Decimal('2.0')},
    'scr_mg_dl_lte_2_5': {'label': 'Serum creatinine ≤2.5 mg/dL', 'kind': SCR_MG_DL, 'threshold': Decimal('2.5')},
    'scr_mg_dl_lte_3_0': {'label': 'Serum creatinine ≤3.0 mg/dL', 'kind': SCR_MG_DL, 'threshold': Decimal('3.0')},
    'yes': {'label': 'Yes', 'kind': QUALITATIVE, 'threshold': None},
}

ALL_CODES = frozenset(RENAL_ADEQUACY_CRITERIA)

# Codes per patient source, in option order. Used for the unknown-codes set.
CODES_BY_KIND = {
    kind: tuple(code for code, spec in RENAL_ADEQUACY_CRITERIA.items() if spec['kind'] == kind)
    for kind in (EGFR, CRCL, SCR_MG_DL, SCR_ULN, QUALITATIVE)
}

# Serum creatinine units the patient form can store. A blank/unknown unit
# leaves the raw number unconverted, which would be read as mg/dL; treat that
# as an unusable measurement, not a value.
SCR_UNITS = ('MG/DL', 'MICROMOLES/L')


def options():
    """ValueOptions-compatible ``{code: label}`` mapping."""
    return {code: spec['label'] for code, spec in RENAL_ADEQUACY_CRITERIA.items()}


def normalize_codes(value):
    """Return ``(codes, rejected)`` for a JSON-ish trial/extraction value.

    Accepts a list of code strings or ``{"code": ...}`` objects (the
    extraction payload's multiselect shape). ``None``/``""`` normalize to an
    empty list. Duplicates are removed in first-seen order. A non-list raises
    ``ValueError``; callers decide whether that is a 400 or a dropped
    extraction field.
    """
    if value in (None, ''):
        return [], []
    if not isinstance(value, list):
        raise ValueError('Expected a list of renal adequacy criteria.')

    codes = []
    rejected = []
    for item in value:
        code = item.get('code') if isinstance(item, dict) else item
        if not isinstance(code, str):
            rejected.append(str(item))
            continue
        code = code.strip()
        if not code:
            continue
        if code not in ALL_CODES:
            rejected.append(code)
        elif code not in codes:
            codes.append(code)
    return codes, rejected
