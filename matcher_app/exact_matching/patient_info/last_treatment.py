"""Confirmed latest-line end date for washout matching (cb#5652).

`last_treatment` is the confirmed end date of the latest completed therapy
line. A legacy fallback to an earlier line or to a line's start date is not a
confirmed duration and must read as Unknown. The derivation itself belongs to
the patient data surface (PROMOP `PatientRecord`); this module only validates a
legacy native `PatientInfo` and extracts the confirmed date from a PROMOP-backed
surface, so the matcher never derives it.
"""
import ast
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from math import isfinite


_NUMERIC_DECIMAL_STRING = re.compile(
    r'^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$'
)
_NONFINITE_NUMBER_STRINGS = frozenset({
    'inf', '+inf', '-inf', 'infinity', '+infinity', '-infinity',
    'nan', '+nan', '-nan',
})


#: PROMOP's split start/end line-date columns. They are not columns of EXACT's
#: native `PatientInfo`, but a PROMOP row carries them and the surface must not
#: substitute a start date for a missing end date.
PROMOP_LINE_DATE_FIELDS = (
    'first_line_start_date',
    'first_line_end_date',
    'second_line_start_date',
    'second_line_end_date',
    'later_start_date',
    'later_end_date',
)

#: PROMOP-only line columns (not on EXACT's native PatientInfo) that still
#: prove the line exists. Their presence marks an inline payload as
#: PROMOP-shaped so the confirmed-end guard runs.
PROMOP_ONLY_LINE_FIELDS = (
    'first_line_therapy_id', 'first_line_component_ids',
    'first_line_therapy_type_ids', 'first_line_progression_date',
    'second_line_therapy_id', 'second_line_component_ids',
    'second_line_therapy_type_ids', 'second_line_progression_date',
    'later_therapy_ids', 'later_component_ids',
    'later_therapy_type_ids', 'later_progression_date',
)

#: Line evidence preserved before EXACT's out-of-range cleanup clears fields
#: for a reduced prior-therapy label. Mirrors PROMOP's line columns (its
#: `_derive_last_treatment` ignores only intent/discontinuation metadata).
PROMOP_LINE_EVIDENCE_FIELDS = PROMOP_LINE_DATE_FIELDS + (
    'first_line_therapy', 'first_line_date',
    'first_line_outcome', 'first_line_mrd_status',
    'second_line_therapy', 'second_line_date',
    'second_line_outcome', 'second_line_mrd_status',
    'later_therapy', 'later_date', 'later_outcome', 'later_mrd_status',
) + PROMOP_ONLY_LINE_FIELDS


def _is_json_value(value, depth=0):
    """A JSON-safe value, rejecting tuples/complex/non-finite numbers."""
    if depth > 32:
        return False
    if value is None or isinstance(value, (bool, str, int)):
        return True
    if isinstance(value, float):
        return isfinite(value)
    if isinstance(value, list):
        return all(_is_json_value(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _is_json_value(item, depth + 1)
            for key, item in value.items()
        )
    return False


def decode_later_therapies(value):
    """Decode a structured later_therapies value for the washout guard.

    Accepts JSON and CB's Python-repr encoding when the result is JSON-safe,
    treats whitespace as absent, and keeps an unreadable/non-JSON-safe nonblank
    value as evidence (so it resolves to Unknown and survives a JSON round trip).
    """
    if not isinstance(value, str):
        return value
    if not value.strip():
        return None
    try:
        decoded = json.loads(value)
    except (ValueError, TypeError, RecursionError):
        try:
            decoded = ast.literal_eval(value)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            return value
    if not _is_json_value(decoded):
        return value
    return decoded


def _episode_number(raw_number, fallback):
    """Parse a therapy-line episode number; malformed/non-integral is invalid.

    Returns `(ok, number)`. Missing/blank and purely non-numeric strings keep
    the caller's unnumbered fallback; fractional, non-finite and boolean numbers
    are rejected so they cannot merge into or displace a real line.
    """
    if raw_number in (None, ''):
        return True, fallback
    if isinstance(raw_number, bool):
        return False, None
    if isinstance(raw_number, str):
        text = raw_number.strip()
        if not text:
            return True, fallback
        try:
            return True, int(text)
        except (ValueError, OverflowError):
            pass
        if text.lower() in _NONFINITE_NUMBER_STRINGS:
            return False, None
        if not _NUMERIC_DECIMAL_STRING.fullmatch(text):
            return True, fallback
        try:
            decimal = Decimal(text)
        except InvalidOperation:
            return False, None
        if not decimal.is_finite() or decimal != decimal.to_integral_value():
            return False, None
        # PROMOP's derivation uses int(number) and falls back to positional
        # numbering for decimal strings such as '3.0'; preserve that fallback.
        return True, fallback
    if isinstance(raw_number, float):
        if not isfinite(raw_number) or not raw_number.is_integer():
            return False, None
        return True, int(raw_number)
    try:
        number = int(raw_number)
    except (TypeError, ValueError, OverflowError):
        return False, None
    if number != raw_number:
        return False, None
    return True, number


def parse_date(value):
    """A date, a datetime narrowed to its date, or a complete ISO date string."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            pass
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    return None


def _has_value(value):
    if isinstance(value, str):
        return bool(value.strip())
    return value not in (None, [], {})


_CONCEPT_FIELD_SUFFIXES = (
    '_therapy_id', '_therapy_ids', '_component_ids', '_therapy_type_ids',
)


def _is_concept_field(name):
    return name.endswith(_CONCEPT_FIELD_SUFFIXES)


def _empty_concept(value):
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, str):
        return value.strip() in ('', '0')
    if isinstance(value, (int, float)):
        return value == 0
    return False


_CONCEPT_EVIDENCE_MAX_DEPTH = 32


def _has_concept_evidence(value):
    """Whether a concept field holds a non-sentinel id; malformed/deep = yes.

    Traversal is iterative and depth-bounded: source-only PROMOP concept fields
    can carry arbitrary containers, and a deeply nested value must resolve to
    Unknown, never escape as RecursionError.
    """
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > _CONCEPT_EVIDENCE_MAX_DEPTH:
            return True
        if isinstance(item, str):
            text = item.strip()
            if text[:1] in ('[', '{'):
                try:
                    decoded = json.loads(text)
                except (ValueError, TypeError, RecursionError):
                    return True
                stack.append((decoded, depth + 1))
            elif not _empty_concept(text):
                return True
            continue
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in item.values())
            continue
        if isinstance(item, (list, tuple, set, frozenset)):
            stack.extend((child, depth + 1) for child in item)
            continue
        if not _empty_concept(item):
            return True
    return False


def _has_line_evidence(name, value):
    if _is_concept_field(name):
        return _has_concept_evidence(value)
    return _has_value(value)


def is_promop_shaped(patient_info):
    """Whether the surface carries PROMOP's split line start/end dates."""
    if getattr(patient_info, '_record', None) is not None:
        return True
    if getattr(patient_info, '_promop_backed', False):
        return True
    if isinstance(getattr(patient_info, '_promop_line_dates', None), dict):
        return True
    instance_dict = getattr(patient_info, '__dict__', {})
    return any(
        name in instance_dict
        for name in PROMOP_LINE_DATE_FIELDS + PROMOP_ONLY_LINE_FIELDS
    )


def _source_get(source, name):
    dates = getattr(source, '_promop_line_dates', None)
    if isinstance(dates, dict) and name in dates:
        return dates[name]
    try:
        return getattr(source, name)
    except AttributeError:
        return None


def legacy_last_treatment_is_known(patient_info):
    """cb#5652 legacy guard: stored date must be the latest line's date.

    Legacy `PatientInfo` has one date per line slot and its normalizer/presave
    falls back to an earlier line when the newest line has no date. That
    fallback is not a confirmed duration for the newest line.
    """
    stored = parse_date(getattr(patient_info, 'last_treatment', None))
    if stored is None:
        return False

    def has_value(value):
        if value is None:
            return False
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, (list, tuple, dict)):
            return bool(value)
        return True

    prior = getattr(patient_info, 'prior_therapy', None)
    expected_line = {
        'One line': 1,
        'Two lines': 2,
        'More than two lines of therapy': 3,
    }.get(prior, 0)
    detected_line = 0
    if any(has_value(getattr(patient_info, name, None)) for name in (
            'first_line_therapy', 'first_line_date', 'first_line_outcome',
            'first_line_mrd_status')):
        detected_line = max(detected_line, 1)
    if any(has_value(getattr(patient_info, name, None)) for name in (
            'second_line_therapy', 'second_line_date', 'second_line_outcome',
            'second_line_mrd_status')):
        detected_line = max(detected_line, 2)

    later_rows = getattr(patient_info, 'later_therapies', None)
    if not isinstance(later_rows, list):
        later_rows = []
    normalized_later_rows = []
    for row in later_rows:
        if isinstance(row, str):
            if row.strip():
                normalized_later_rows.append({'therapy': row, 'date': None})
        elif isinstance(row, dict):
            therapy = row.get('therapy')
            has_therapy = (
                (isinstance(therapy, str) and bool(therapy.strip()))
                or (therapy not in (None, '', [], {})
                    and not isinstance(therapy, str))
            )

            def row_has_value(value):
                if isinstance(value, str):
                    return bool(value.strip())
                return value not in (None, [], {})

            has_date = any(
                row_has_value(row.get(key))
                for key in ('date', 'endDate', 'end_date', 'startDate', 'start_date')
            )
            if has_therapy or has_date:
                normalized_later_rows.append(row)
    later_rows = normalized_later_rows
    has_later = bool(later_rows) or any(
        has_value(getattr(patient_info, name, None))
        for name in ('later_therapy', 'later_date', 'later_outcome', 'later_mrd_status')
    )
    if has_later:
        detected_line = max(detected_line, 3)

    latest_line = max(expected_line, detected_line)
    confirmed = None
    if latest_line >= 3:
        scalar_later = parse_date(getattr(patient_info, 'later_date', None))
        if later_rows:
            latest_row = None
            latest_number = None
            for row in later_rows:
                ok, number = _episode_number(
                    row.get('lineNumber', row.get('line_number')), None)
                if not ok:
                    return False
                if latest_number is None or (
                    number is not None and number >= latest_number
                ):
                    latest_number = number
                    latest_row = row
            # `date` is the legacy CB row date; startDate is a start, not
            # confirmed end evidence. A real newer row without an end is
            # unresolved, never filled from the older scalar slot.
            confirmed = parse_date(
                latest_row.get('endDate')
                or latest_row.get('end_date')
                or latest_row.get('date')
            )
        elif scalar_later is not None:
            confirmed = scalar_later
    elif latest_line == 2:
        confirmed = parse_date(getattr(patient_info, 'second_line_date', None))
    elif latest_line == 1:
        confirmed = parse_date(getattr(patient_info, 'first_line_date', None))
    else:
        return True
    # A stored fallback date from an earlier line is not the confirmed
    # latest-line date, and vice versa.
    return confirmed is not None and stored == confirmed


def promop_confirmed_last_treatment(source):
    """Return ``(has_line_date_evidence, confirmed_end_date)`` for a PROMOP surface.

    Confirmed means the end date of the latest therapy line, never a start
    date or an earlier line's end. When the surface carries no line date
    evidence at all, the caller keeps the supplied ``last_treatment`` value
    unchanged (it came from PROMOP's own derivation).
    """
    def _line_field_names(prefix):
        names = {
            f'{prefix}_therapy', f'{prefix}_date',
            f'{prefix}_start_date', f'{prefix}_end_date',
            f'{prefix}_outcome', f'{prefix}_mrd_status',
        }
        metadata = getattr(source, '_promop_line_dates', None)
        if isinstance(metadata, dict):
            names.update(metadata.keys())
        instance_dict = getattr(source, '__dict__', None)
        if isinstance(instance_dict, dict):
            names.update(instance_dict.keys())
        meta = getattr(source, '_meta', None)
        get_fields = getattr(meta, 'get_fields', None)
        if callable(get_fields):
            try:
                names.update(field.name for field in get_fields()
                             if isinstance(getattr(field, 'name', None), str))
            except Exception:
                pass
        return {
            name for name in names
            if isinstance(name, str) and name.startswith(f'{prefix}_')
            and not name.endswith(('_intent', '_discontinuation_reason'))
            and name != 'later_therapies'
        }

    def present(prefix):
        return any(
            _has_line_evidence(name, _source_get(source, name))
            for name in _line_field_names(prefix)
        )

    raw_lines = []

    def add_line(number, start_raw, end_raw):
        raw_lines.append((number, start_raw, end_raw))

    first_present = present('first_line')
    second_present = present('second_line')
    if first_present:
        add_line(
            1,
            _source_get(source, 'first_line_start_date')
            or _source_get(source, 'first_line_date'),
            _source_get(source, 'first_line_end_date'),
        )
    if second_present:
        add_line(
            2,
            _source_get(source, 'second_line_start_date')
            or _source_get(source, 'second_line_date'),
            _source_get(source, 'second_line_end_date'),
        )

    later_entries = _source_get(source, 'later_therapies')
    has_structured_later = False
    if later_entries not in (None, '', []):
        if not isinstance(later_entries, list):
            return True, None
        has_structured_later = True
        for index, entry in enumerate(later_entries):
            if not isinstance(entry, dict):
                return True, None
            ok, number = _episode_number(
                entry.get('lineNumber', entry.get('line_number')), 3 + index)
            if not ok or number <= 0:
                return True, None
            add_line(
                number,
                entry.get('startDate') or entry.get('start_date') or entry.get('date'),
                entry.get('endDate') or entry.get('end_date') or entry.get('end'),
            )

    later_flat_present = any(
        _has_line_evidence(name, _source_get(source, name))
        for name in _line_field_names('later')
    )
    if not has_structured_later and later_flat_present:
        add_line(
            3,
            _source_get(source, 'later_start_date')
            or _source_get(source, 'later_date'),
            _source_get(source, 'later_end_date'),
        )

    if not (raw_lines or has_structured_later or later_flat_present):
        # No line fields to contradict the supplied value (e.g. a minimal
        # record or an older PROMOP payload): leave it to the caller.
        return False, None

    prior = _source_get(source, 'prior_therapy')
    prior_exact = {
        'None': 0,
        'One line': 1,
        'Two lines': 2,
    }.get(prior)
    prior_minimum = 3 if prior == 'More than two lines of therapy' else 0
    count_raw = _source_get(source, 'therapy_lines_count')
    count_exact = None
    if not isinstance(count_raw, bool) and count_raw not in (None, ''):
        try:
            count_exact = max(0, int(count_raw))
        except (TypeError, ValueError, OverflowError):
            count_exact = None
    if (prior_exact is not None and count_exact is not None
            and prior_exact != count_exact):
        return True, None
    exact_count = count_exact if count_exact is not None else prior_exact

    def parse_line_date(raw):
        if not _has_value(raw):
            return True, None
        parsed = parse_date(raw)
        return (parsed is not None), parsed

    lines = {}
    for number, start_raw, end_raw in raw_lines:
        start_ok, start = parse_line_date(start_raw)
        end_ok, end = parse_line_date(end_raw)
        if not start_ok or not end_ok:
            return True, None
        if number in lines:
            existing = lines[number]
            for key, value in (('start', start), ('end', end)):
                current = existing[key]
                if current is not None and value is not None and current != value:
                    return True, None
                if current is None and value is not None:
                    existing[key] = value
        else:
            lines[number] = {'start': start, 'end': end}

    if exact_count is not None:
        # The claim is a count of lines, not a maximum episode number:
        # PROMOP counts distinct episodes and can keep non-contiguous line
        # numbers (e.g. 1 and 3 for two lines). Extra or missing recorded
        # lines are unresolved, never a confirmed latest-line duration.
        if len(lines) != exact_count:
            return True, None
    if prior_minimum and len(lines) < prior_minimum:
        # The patient's recorded history claims more lines than the dated
        # rows establish — not a confirmed latest-line duration.
        return True, None
    if not lines:
        return True, None

    latest_number = max(lines)
    if lines[latest_number]['end'] is None:
        return True, None

    # Validate in LOT order like PROMOP's derivation: dates cannot go
    # backwards across lines or end before their own start; overlaps are
    # allowed and missing older dates are never invented.
    previous_start = None
    previous_end = None
    end_dates = []
    for _number, line in sorted(lines.items()):
        start, end = line['start'], line['end']
        if start is not None and end is not None and end < start:
            return True, None
        if start is not None:
            if previous_start is not None and start < previous_start:
                return True, None
        if end is not None:
            if previous_end is not None and end < previous_end:
                return True, None
            if previous_start is not None and end < previous_start:
                return True, None
        if start is not None:
            previous_start = start
        if end is not None:
            previous_end = end
            end_dates.append(end)
    return True, (max(end_dates) if end_dates else None)
