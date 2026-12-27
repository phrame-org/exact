"""Which stored zeros are recorded readings, not "not entered" (cb#5986/#6045, #786/#509).

`is_attr_blank` treats a numeric 0 as unanswered — the legacy agreement that a
`create_missing_info` seed must not exclude a patient from an authored minimum.
The opt-in is explicit per field via `zero_is_a_reading`: the blood counts
(ANC, platelets, haemoglobin, WBC, ALC, clonal plasma cells), FLIPI and the
renal/liver labs (eGFR, CrCl, total and direct bilirubin). Their confirmed 0 is
a real measurement (a worst-case renal/count reading or a sub-detection-limit
bilirubin), while every other numeric field keeps the legacy "0 means not
entered" rule. CB decides that for its fields with
`zero_is_confirmed_answer` (a value-bound `user_confirmed_fields` entry, a
PROMOP record edit, or a populated PROMOP source column), and its queryset
narrows for such a patient before the package body.

EXACT holds no clinical record, so the package cannot make that call: the HOST
decides which of the patient's zeros are recorded answers and supplies the
answer as a marker on the patient object it passes in. Absent a marker no zero
is a reading, which is the pre-#5986 behaviour a host that has not adopted the
contract keeps.

The marker is an iterable of field NAMES — a set/frozenset/list/tuple. Not a
mapping: CB's `user_confirmed_fields` binds each receipt to the value the patient
saw (`_same_answer`), and a key alone would let a stale receipt, or a different
value's, confirm a zero. A host forwarding that dict must reduce it to the names
whose receipt still holds 0. EXACT's PROMOP adapter and the package's own record
surface derive the names from the record's populated source columns or an edit.

A host that still decides provenance ITSELF (CB's `zero_is_confirmed_answer`
over `user_confirmed_fields` / the PROMOP record) must set this marker on the
patient it hands in. Until it does, a confirmed zero reads as Unknown — the
legacy behaviour, and the safe direction — so CB has to set it in the same
change that deletes its `_narrow_for_zero_readings` pre-filter.
"""

#: Attribute the host sets on the patient object. A frozenset/set/list/tuple of
#: field names. Missing or falsy ⇒ no zero is a recorded reading.
MARKER = '_confirmed_zero_readings'

#: PROMOP source columns for every `zero_is_a_reading` field, per CB's
#: `PROMOP_ZERO_SOURCES` (cb#5986/#6045) plus the #509 renal/liver fields.
#: A populated source holding 0 is a measurement, not "not entered"; CB's
#: `create_missing_info` seed never wrote a PROMOP row. `user_edited_fields`
#: (when the record carries it) marks the same answer even before the projection
#: catches up.
PROMOP_ZERO_SOURCES = {
    'absolute_neutrophile_count': ('anc_thousand_per_ul', 'absolute_neutrophile_count'),
    'platelet_count': ('platelet_count_thousand_per_ul', 'platelet_count'),
    'hemoglobin_level': ('hemoglobin_g_dl', 'hemoglobin_level'),
    # cb#6045: WBC, ALC and clonal plasma cells also carry meaningful zeros.
    'white_blood_cell_count': ('wbc_count_thousand_per_ul', 'white_blood_cell_count'),
    'absolute_lymphocyte_count': ('alc_thousand_per_ul', 'absolute_lymphocyte_count'),
    'clonal_plasma_cells': ('clonal_plasma_cells',),
    # #509: renal/liver-confirmed zeros; the destination names are the direct
    # CB-parity fields, the first name is PROMOP's canonical source column.
    'creatinine_clearance_rate': (
        'creatinine_clearance_ml_min', 'creatinine_clearance_rate'),
    'estimated_glomerular_filtration_rate': (
        'egfr_ml_min_173m2', 'estimated_glomerular_filtration_rate'),
    'serum_bilirubin_level_total': (
        'bilirubin_total_mg_dl', 'serum_bilirubin_level_total'),
    # PROMOP has no direct-bilirubin canonical source; an edit/row naming the
    # direct field is still valid host evidence when one is supplied.
    'serum_bilirubin_level_direct': ('serum_bilirubin_level_direct',),
    # A computed FLIPI 0 is a Low-risk score, not the retired
    # create_missing_info seed (#3124). A populated record column proves it.
    'flipi_score': ('flipi_score',),
}


def as_field_names(value):
    """Coerce a host marker to a set of field names, never raising.

    The marker arrives from a caller payload, so it can be any JSON: a bare
    string is one name and not a collection (`'abc' in marker` would answer on
    substrings), a mapping's KEYS do not prove a zero (see the module note), and
    anything else that cannot be read as names is ignored. A rejected marker
    means "no zero is a reading" — the legacy behaviour — which is the safe
    direction when the provenance cannot be read.
    """
    if not value:
        return frozenset()
    if isinstance(value, str) or hasattr(value, 'keys'):
        # A bare string, and any mapping: neither is a collection of names that
        # proves a zero.
        return frozenset()
    try:
        names = frozenset(value)
    except TypeError:
        # Not iterable, or holds an unhashable element.
        return frozenset()
    return frozenset(name for name in names if isinstance(name, str))


def confirmed_zero_readings(patient_info):
    """The field names the host marked as recorded-zero answers, as a set."""
    return as_field_names(getattr(patient_info, MARKER, None))


def zero_is_confirmed_answer(patient_info, name):
    """Whether this patient's stored 0 for `name` is a recorded answer."""
    return name in confirmed_zero_readings(patient_info)


def is_zero_reading(attr_meta, patient_info, name):
    """A flagged blood count whose host-marked 0 is a real reading.

    Both halves are required: the attribute must opt in through
    `zero_is_a_reading` (a 0 on e.g. red_blood_cell_count stays "not entered"),
    and the host must have proven the specific value is an answer.
    """
    return (
        attr_meta.get('zero_is_a_reading') is True
        and zero_is_confirmed_answer(patient_info, name)
    )


def is_measured_zero(value):
    """True for a zero that arrived as a reading, not "no value".

    Rows and records are untyped JSON: a canonical column routinely arrives as
    the decimal STRING `"0.0"` (the PROMOP adapter parses it a little later),
    so the proof must not depend on the wire spelling. Booleans, blanks,
    non-finite and unparseable values are not readings.
    """
    from decimal import Decimal, DecimalException

    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float, Decimal)):
        return value == 0
    if isinstance(value, str):
        text = value.strip()
        if not text or '_' in text:
            return False
        try:
            number = Decimal(text)
        except (DecimalException, ValueError):
            return False
        return number.is_finite() and number == 0
    return False


def edited_field_names(edited):
    """`user_edited_fields` as a set of field names, tolerating any shape.

    It is untyped JSON: a malformed value must not raise out of a read path
    (a 500 on a row whose labs are perfectly usable), and a non-string entry
    cannot name a source column.
    """
    return as_field_names(edited)


def confirmed_zero_readings_for_sources(value_for_source, edited_fields):
    """Shared PROMOP zero-proof rule over a source-column value accessor.

    A measured zero in any mapped source column proves the reading even beside
    a malformed boolean alias. Otherwise a `user_edited_fields` edit naming a
    source proves it, unless the source value is a malformed boolean (#6045).
    """
    edited = edited_field_names(edited_fields)
    confirmed = set()
    for name, sources in PROMOP_ZERO_SOURCES.items():
        values = [value_for_source(source) for source in sources]
        if any(is_measured_zero(value) for value in values):
            confirmed.add(name)
            continue
        if edited & set(sources):
            if not any(isinstance(value, bool) for value in values):
                confirmed.add(name)
    return frozenset(confirmed)


def record_confirmed_zero_readings(record):
    """Which blood-count zeros a PROMOP-shaped record proves are answers.

    The same rule as CB's `zero_is_confirmed_answer` record branch: an edit in
    `user_edited_fields`, or a populated source column, is evidence. Used by
    the package's `PatientRecordSurface`, so the default host path honours the
    guard without the host setting the marker itself.
    """
    if record is None:
        return frozenset()
    return confirmed_zero_readings_for_sources(
        lambda source: getattr(record, source, None),
        getattr(record, 'user_edited_fields', None),
    )
