"""Ionized and albumin-corrected serum calcium helpers (#6282).

The corrected value uses the reported corrected result when one exists.
Otherwise it is calculated from total calcium and albumin that belong to the
same profile/collection event:

    corrected (mg/dL) = total (mg/dL) + 0.8 * (4 - albumin (g/dL))

Missing inputs stay Unknown; there is deliberately no fallback to uncorrected
total calcium.
"""
import re
from decimal import Decimal, InvalidOperation, Overflow, ROUND_HALF_UP

from exact_matching.patient_info.convertors.serum_calcium_convertor import (
    SerumCalciumConvertor,
)

CORRECTED_PAIR_FIELD = 'albumin_corrected_serum_calcium_level'
CORRECTED_UNIT_FIELD = 'albumin_corrected_serum_calcium_level_units'
IONIZED_FIELD = 'ionized_calcium_level'
IONIZED_UNIT_FIELD = 'ionized_calcium_level_units'
TOTAL_FIELD = 'serum_calcium_level'
TOTAL_UNIT_FIELD = 'serum_calcium_level_units'
ALBUMIN_FIELD = 'albumin_level'
ALBUMIN_UNIT_FIELD = 'albumin_level_units'

_QUANTUM = Decimal('0.01')
_MAX_MAGNITUDE = Decimal('1e15')
_SUPPORTED_UNITS = {'mg/dl', 'mmol/l', 'micromoles/l'}
COMBINED_BOUND_KEYS = (
    ('corrected', 'albumin_corrected_serum_calcium_level', 'Corrected'),
    ('ionized', 'ionized_calcium_level', 'Ionized'),
)
SANE_RANGE_BY_TYPE = {
    'corrected': (Decimal('6'), Decimal('20')),
    'ionized': (Decimal('0.5'), Decimal('20')),
}
_NUMERIC_PATTERN = (
    r'[+-]?([0-9]{1,12}([.][0-9]{1,12})?|[.][0-9]{1,12})'
    r'([eE][+-]?[0-9]{1,2})?'
)
_NUMERIC_RE = re.compile(rf'^{_NUMERIC_PATTERN}$')
_NUMERIC_SQL = rf'^{_NUMERIC_PATTERN}$'
BOUND_KEY_ALIASES = {
    'corrected': (
        'corrected', 'albumin_corrected',
        'albumin_corrected_serum_calcium',
        'albumin_corrected_serum_calcium_mg_dl',
    ),
    'ionized': ('ionized', 'ionized_calcium', 'ionized_calcium_mg_dl'),
}


def _decimal(value, *, bound=False):
    if value is None or isinstance(value, bool):
        return None
    if bound:
        text = value if isinstance(value, str) else str(value)
        if not text or not _NUMERIC_RE.fullmatch(text):
            return None
        value = text
    elif isinstance(value, str):
        text = value.strip()
        if not text or not _NUMERIC_RE.fullmatch(text):
            return None
        value = text
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    try:
        if not number.is_finite() or abs(number) > _MAX_MAGNITUDE:
            return None
    except (InvalidOperation, Overflow, ArithmeticError):
        return None
    return number


def _bound_decimal(value):
    return _decimal(value, bound=True)


def calcium_mg_dl(value, unit):
    """Convert a calcium value to mg/dL, or None when unusable."""
    number = _decimal(value)
    if number is None or number <= 0:
        return None
    token = str(unit or '').strip().lower().replace(' ', '')
    if token == '':
        # CB/PROMOP unqualified imports use the conventional mg/dL scale.
        return number
    if token not in _SUPPORTED_UNITS:
        # Never guess a scale for an unsupported unit (e.g. mg/L).
        return None
    if token == 'mg/dl':
        return number
    # `micromoles/l` is the legacy spelling of the same mmol/L scale (#4842).
    converted = SerumCalciumConvertor.call(
        value=number, from_unit='mmol/L', to_unit='mg/dL')
    return _decimal(converted)


def albumin_g_dl(value, unit):
    """Convert albumin to g/dL; handles CB enum codes and display units."""
    number = _decimal(value)
    if number is None or number <= 0:
        return None
    token = (str(unit or '').strip().lower().replace(' ', '')
             .replace('µ', 'u').replace('μ', 'u'))
    if token in ('', 'g/dl'):
        return number
    if token in ('g/l', 'gm/dl', 'g/100ml'):
        return number / Decimal('10') if token == 'g/l' else number
    return None


def corrected_calcium_mg_dl(total_value, total_unit, albumin_value, albumin_unit):
    total = calcium_mg_dl(total_value, total_unit)
    albumin = albumin_g_dl(albumin_value, albumin_unit)
    if total is None or albumin is None:
        return None
    try:
        corrected = total + Decimal('0.8') * (Decimal('4') - albumin)
        return corrected.quantize(_QUANTUM, rounding=ROUND_HALF_UP)
    except (InvalidOperation, Overflow, ArithmeticError):
        return None


def effective_corrected_calcium_mg_dl(patient_info):
    """Reported corrected calcium converted to mg/dL, else calculated."""
    corrected_value = getattr(patient_info, CORRECTED_PAIR_FIELD, None)
    if corrected_value is not None:
        reported = calcium_mg_dl(
            corrected_value, getattr(patient_info, CORRECTED_UNIT_FIELD, None))
        if reported is not None:
            return reported
        if isinstance(corrected_value, str) and not corrected_value.strip():
            pass  # blank is absent; fall through to the formula below
        else:
            number = _decimal(corrected_value)
            if number is None or number != 0:
                # A present reading with an unsupported unit/malformed value
                # stays unknown; only a stored zero is "not entered".
                return None
    # A PROMOP-backed surface projects the total calcium and albumin chosen
    # independently by PROMOP's lab extraction; without their collection
    # provenance they cannot be paired here. PROMOP's own derivation supplies
    # the same-day calculated value on the corrected field after the pin bump.
    if (getattr(patient_info, '_record', None) is not None
            or getattr(patient_info, '_promop_backed', False)):
        return None
    return corrected_calcium_mg_dl(
        getattr(patient_info, TOTAL_FIELD, None),
        getattr(patient_info, TOTAL_UNIT_FIELD, None),
        getattr(patient_info, ALBUMIN_FIELD, None),
        getattr(patient_info, ALBUMIN_UNIT_FIELD, None),
    )


def ionized_calcium_mg_dl(patient_info):
    return calcium_mg_dl(
        getattr(patient_info, IONIZED_FIELD, None),
        getattr(patient_info, IONIZED_UNIT_FIELD, None),
    )


def combined_calcium_values(patient_info):
    """The two patient measurements the combined OR criterion reads.

    Returns None when neither measurement is known, otherwise a dict with
    either key possibly None. Never a single scalar.
    """
    corrected = effective_corrected_calcium_mg_dl(patient_info)
    ionized = ionized_calcium_mg_dl(patient_info)
    if corrected is None and ionized is None:
        return None
    return {'corrected': corrected, 'ionized': ionized}


def _bound(value, sane_range=None):
    if value is None or value == '':
        return None
    number = _bound_decimal(value)
    if number is None:
        return None
    if sane_range is not None and not (sane_range[0] <= number <= sane_range[1]):
        return None
    return number


def _malformed_bound(bounds, key, sane_range=None):
    for alias in BOUND_KEY_ALIASES[key]:
        if alias not in bounds:
            continue
        value = bounds[alias]
        if value is None:
            continue
        number = _bound_decimal(value)
        if number is None:
            return True
        if sane_range is not None and not (sane_range[0] <= number <= sane_range[1]):
            return True
    return False


def _type_status(value, min_value, max_value, sane_range=None,
                 malformed=False):
    """Pass/fail/unknown for one calcium type's min+max pair together."""
    if malformed:
        return 'unknown'
    low = _bound(min_value, sane_range)
    high = _bound(max_value, sane_range)
    if low is None and high is None:
        return None
    if value is None:
        return 'unknown'
    number = _decimal(value)
    if number is None:
        return 'unknown'
    if low is not None and number < low:
        return 'not_matched'
    if high is not None and number > high:
        return 'not_matched'
    return 'matched'


def _bound_for(bounds, key, sane_range=None):
    for alias in BOUND_KEY_ALIASES[key]:
        if alias in bounds:
            value = bounds[alias]
            if _bound(value, sane_range) is not None:
                return value
    return None


def combined_or_status(corrected_value, ionized_value, min_bounds, max_bounds,
                      sane_ranges=None):
    """Three-valued OR over corrected and ionized calcium thresholds.

    Each calcium type must satisfy both its minimum and its maximum when both
    are authored. The two types are ORed; missing patient data for one type
    never proves a mismatch, so it leaves the trial unknown instead. Only the
    canonical ``corrected`` / ``ionized`` bound keys (and the aliases stored
    rows may still carry) are read, the same keys the search SQL extracts. An
    authored malformed threshold stays unknown rather than turning into an
    unconstrained match.
    """
    min_bounds = min_bounds if isinstance(min_bounds, dict) else {}
    max_bounds = max_bounds if isinstance(max_bounds, dict) else {}
    ranges = sane_ranges or SANE_RANGE_BY_TYPE
    corrected_range = ranges.get('corrected')
    ionized_range = ranges.get('ionized')
    statuses = [
        _type_status(
            corrected_value,
            _bound_for(min_bounds, 'corrected', corrected_range),
            _bound_for(max_bounds, 'corrected', corrected_range),
            sane_range=corrected_range,
            malformed=(
                _malformed_bound(min_bounds, 'corrected', corrected_range)
                or _malformed_bound(max_bounds, 'corrected', corrected_range)
            ),
        ),
        _type_status(
            ionized_value,
            _bound_for(min_bounds, 'ionized', ionized_range),
            _bound_for(max_bounds, 'ionized', ionized_range),
            sane_range=ionized_range,
            malformed=(
                _malformed_bound(min_bounds, 'ionized', ionized_range)
                or _malformed_bound(max_bounds, 'ionized', ionized_range)
            ),
        ),
    ]
    statuses = [status for status in statuses if status is not None]
    if not statuses:
        return 'matched'
    if 'matched' in statuses:
        return 'matched'
    if 'unknown' in statuses:
        return 'unknown'
    return 'not_matched'


def bound_sql(column, key, sane_range=None):
    """Safe numeric extraction of one JSON bound key for SQL annotations.

    Invalid JSON, a non-object, a missing key or a non-numeric value (including
    an empty string or arbitrary text persisted by an extractor) becomes NULL,
    matching ``_bound``'s absent treatment instead of aborting the query with
    a cast error. The numeric cast is bounded by the bounded decimal/escalation
    regex and a numeric range before any double-precision cast. An out-of-band
    threshold is ignored just like the standalone lab attributes' ``sane_range``
    guard. Aliases previously accepted for stored rows are coalesced in order.
    """
    low, high = sane_range or (Decimal('-1e15'), Decimal('1e15'))
    low_sql, high_sql = format(low, 'f'), format(high, 'f')
    parts = []
    for alias in BOUND_KEY_ALIASES[key]:
        raw = f"({column} ->> '{alias}')"
        parts.append(
            f"(CASE WHEN jsonb_typeof({column}) = 'object' "
            f"AND {raw} ~ '{_NUMERIC_SQL}' "
            f"THEN (CASE WHEN ({raw})::numeric BETWEEN {low_sql} AND {high_sql} "
            f"THEN ({raw})::numeric::double precision END) END)"
        )
    return f"COALESCE({', '.join(parts)})"


def bound_malformed_sql(column, key, sane_range=None):
    """SQL boolean: the JSON object authors ``key`` as unusable.

    Non-numeric values are malformed; when a sane range is supplied, numeric
    thresholds outside it are unusable too (unknown rather than unconstrained).
    """
    conditions = []
    for alias in BOUND_KEY_ALIASES[key]:
        raw = f"({column} ->> '{alias}')"
        if sane_range is None:
            invalid = f"NOT ({raw} ~ '{_NUMERIC_SQL}')"
        else:
            low, high = sane_range
            low_sql, high_sql = format(low, 'f'), format(high, 'f')
            out_of_range = (
                f"(CASE WHEN {raw} ~ '{_NUMERIC_SQL}' "
                f"THEN (({raw})::numeric NOT BETWEEN {low_sql} AND {high_sql}) "
                f"ELSE FALSE END)"
            )
            invalid = f"(NOT ({raw} ~ '{_NUMERIC_SQL}') OR {out_of_range})"
        conditions.append(
            f"(({column} ? '{alias}') AND {raw} IS NOT NULL AND {invalid})"
        )
    return (
        f"({column} IS NOT NULL AND jsonb_typeof({column}) = 'object' "
        f"AND ({' OR '.join(conditions)}))"
    )


def combined_malformed_sql(min_attr, max_attr, sane_ranges=None):
    ranges = sane_ranges or SANE_RANGE_BY_TYPE
    parts = [
        bound_malformed_sql(column, key, ranges.get(key))
        for column in (min_attr, max_attr)
        for key, _, _ in COMBINED_BOUND_KEYS
    ]
    return ' OR '.join(parts)


def combined_bounds_absent_sql(min_attr, max_attr, sane_ranges=None):
    ranges = sane_ranges or SANE_RANGE_BY_TYPE
    bounds = [
        bound_sql(min_attr, key, ranges.get(key)) for key, _, _ in COMBINED_BOUND_KEYS
    ] + [
        bound_sql(max_attr, key, ranges.get(key)) for key, _, _ in COMBINED_BOUND_KEYS
    ]
    absent = ' AND '.join(f'({bound}) IS NULL' for bound in bounds)
    malformed = combined_malformed_sql(min_attr, max_attr, ranges)
    return f'(({absent}) AND NOT ({malformed}))'


def _sql_number(value):
    return format(value, 'f')


def combined_count_fragments(patient_values, min_attr, max_attr, sane_ranges=None):
    """SQL fragments for the potential and eligible counts of combined calcium.

    A trial is eligible only when one authoring calcium alternative passes all
    of its own bounds. When no alternative passes but a bounded alternative is
    missing from the patient, the verdict is unknown and the trial is
    potential. A definite mismatch is count-neutral (the hard filter excludes
    it), and a trial with no bounds is neutral. Result: ``(potential, eligible)``
    raw SQL strings for ``num_nonnulls``.
    """
    values = patient_values if isinstance(patient_values, dict) else {}
    corrected = _decimal(values.get('corrected'))
    ionized = _decimal(values.get('ionized'))
    ranges = sane_ranges or SANE_RANGE_BY_TYPE
    bounds = {
        (kind, key): bound_sql(column, key, ranges.get(key))
        for kind, column in (('min', min_attr), ('max', max_attr))
        for key, _, _ in COMBINED_BOUND_KEYS
    }

    def has_bounds(key):
        return (f"(({bounds[('min', key)]}) IS NOT NULL "
                f"OR ({bounds[('max', key)]}) IS NOT NULL)")

    def malformed(key):
        return (
            f"({bound_malformed_sql(min_attr, key, ranges.get(key))} "
            f"OR {bound_malformed_sql(max_attr, key, ranges.get(key))})"
        )

    def matched(key, patient_value):
        if patient_value is None:
            return 'FALSE'
        literal = _sql_number(patient_value)
        low = bounds[('min', key)]
        high = bounds[('max', key)]
        return (
            f"(NOT {malformed(key)} AND {has_bounds(key)} "
            f"AND ({low} IS NULL OR {low} <= {literal}) "
            f"AND ({high} IS NULL OR {high} >= {literal}))"
        )

    has_corrected = has_bounds('corrected')
    has_ionized = has_bounds('ionized')
    malformed_corrected = malformed('corrected')
    malformed_ionized = malformed('ionized')
    c_matched = matched('corrected', corrected)
    i_matched = matched('ionized', ionized)
    matched_sql = f"({c_matched} OR {i_matched})"
    missing_sql = (
        f"(({has_corrected} AND {'TRUE' if corrected is None else 'FALSE'}) "
        f"OR ({has_ionized} AND {'TRUE' if ionized is None else 'FALSE'}))"
    )
    malformed_any = f"({malformed_corrected} OR {malformed_ionized})"
    any_bounds = (
        f"({has_corrected} OR {has_ionized} OR {malformed_corrected} "
        f"OR {malformed_ionized})"
    )
    unknown_sql = (
        f"({any_bounds} AND NOT {matched_sql} "
        f"AND ({missing_sql} OR {malformed_any}))"
    )
    return (
        f"(CASE WHEN {unknown_sql} THEN 1 END)",
        f"(CASE WHEN {matched_sql} THEN 1 END)",
    )


def _format_number(value):
    try:
        text = format(value.normalize(), 'f')
    except (InvalidOperation, Overflow, ValueError):
        return None
    return text.rstrip('0').rstrip('.') if '.' in text else text


def format_combined_calcium_values(values):
    if not isinstance(values, dict):
        return None
    parts = []
    for key, _, label in COMBINED_BOUND_KEYS:
        value = _decimal(values.get(key))
        formatted = _format_number(value) if value is not None else None
        if formatted is not None:
            parts.append(f'{label}: {formatted} mg/dL')
    return ' OR '.join(parts) or None


def format_combined_calcium_bounds(bounds, kind, sane_ranges=None):
    if not isinstance(bounds, dict):
        return None
    ranges = sane_ranges or SANE_RANGE_BY_TYPE
    symbol = '>=' if kind == 'min' else '<='
    parts = []
    for key, _, label in COMBINED_BOUND_KEYS:
        sane_range = ranges.get(key)
        if _malformed_bound(bounds, key, sane_range):
            parts.append(f'{label}: invalid threshold')
            continue
        raw = _bound_for(bounds, key, sane_range)
        if raw is None:
            continue
        value = _bound(raw, sane_range)
        formatted = _format_number(value) if value is not None else None
        if formatted is not None:
            parts.append(f'{label}: {symbol}{formatted} mg/dL')
    return ' OR '.join(parts) or None


def normalize_combined_bounds(value):
    """Validate and normalise a combined calcium bound JSON payload.

    Accepts only the canonical ``corrected``/``ionized`` keys with finite,
    positive mg/dL numbers inside the attribute's sane range; null means not
    specified. Raises ValueError otherwise so API writers cannot store a shape
    the matcher and SQL would disagree on.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError('Calcium thresholds must be an object.')
    out = {}
    for key, raw in value.items():
        if key not in SANE_RANGE_BY_TYPE:
            raise ValueError(f'Unknown calcium threshold key: {key}.')
        if raw is None:
            continue
        if isinstance(raw, bool) or raw == '':
            raise ValueError(f'Invalid value for {key}: {raw!r}.')
        number = _bound_decimal(raw)
        if number is None or number <= 0:
            raise ValueError(f'Invalid value for {key}: {raw!r}.')
        low, high = SANE_RANGE_BY_TYPE[key]
        if not (low <= number <= high):
            raise ValueError(f'Out-of-range value for {key}: {raw!r}.')
        stored = float(number)
        persisted = _bound_decimal(stored)
        if persisted is None or not (low <= persisted <= high):
            raise ValueError(f'Invalid value for {key}: {raw!r}.')
        out[key] = stored
    return out or None
