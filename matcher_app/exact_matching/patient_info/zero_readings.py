"""Which stored zeros are recorded readings, not "not entered" (cb#5986, #786).

`is_attr_blank` treats a numeric 0 as unanswered — the legacy agreement that a
`create_missing_info` seed must not exclude a patient from an authored minimum.
Three blood counts are the exception: an agranulocytic ANC, a platelet count at
zero and a haemoglobin at zero are worst-case *measurements*. CB decides that
with `zero_is_confirmed_answer` (a value-bound `user_confirmed_fields` entry, a
PROMOP record edit, or a populated PROMOP source column), and its queryset
narrows for such a patient before the package body.

EXACT holds no clinical record, so the package cannot make that call: the HOST
decides which of the patient's zeros are recorded answers and supplies the
answer as a marker on the patient object it passes in. Absent a marker no zero
is a reading, which is the pre-#5986 behaviour a host that has not adopted the
contract keeps.

The marker is a plain collection of field names (the keys, when a mapping is
given). CB's own provenance predicate produces exactly such a set; EXACT's
PROMOP adapter derives it from the row's populated source columns.

A host that still decides provenance ITSELF (CB's `zero_is_confirmed_answer`
over `user_confirmed_fields` / the PROMOP record) must set this marker on the
patient it hands in. Until it does, a confirmed zero reads as Unknown — the
legacy behaviour, and the safe direction — so CB has to set it in the same
change that deletes its `_narrow_for_zero_readings` pre-filter.
"""

from collections.abc import Mapping

#: Attribute the host sets on the patient object. A frozenset/set/list/tuple of
#: field names, or a mapping whose keys are the names. Missing or falsy ⇒ no
#: zero is a recorded reading.
MARKER = '_confirmed_zero_readings'


def as_field_names(value):
    """Coerce a host marker to a set of field names, never raising.

    The marker arrives from a caller payload, so it can be any JSON: a bare
    string is one name and not a collection (`'abc' in marker` would answer on
    substrings), a mapping contributes its keys, and anything else that cannot
    be read as names is ignored. A rejected marker means "no zero is a
    reading" — the legacy behaviour — which is the safe direction when the
    provenance cannot be read.
    """
    if not value:
        return frozenset()
    if isinstance(value, str):
        return frozenset()
    names = value.keys() if isinstance(value, Mapping) else value
    try:
        names = frozenset(names)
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
    `zero_is_a_reading` (a 0 on e.g. ECOG stays "not entered"), and the host
    must have proven the specific value is an answer.
    """
    return (
        attr_meta.get('zero_is_a_reading') is True
        and zero_is_confirmed_answer(patient_info, name)
    )
