"""The parent/child structure of the staging vocabularies (#6026, cb#6026).

Ported from CancerBot, which owns the matcher. The flat comparison is wrong in
one direction: a trial authored on a subcategory (`T4a`, `N2a`) is a **definite**
non-match for a record that only establishes the parent (`T4`, `N2`), although
the record does not settle it. The reverse direction is right — a `T4a` patient
does have T4 disease — and is expressed by the same relation.

This module owns that relation and nothing else. The three consumers share it so
the hard filter, the potential count and the per-trial verdict cannot disagree:

* `ancestors(codes)` — the codes plus everything above them. A criterion here is
  **definitely** satisfied by the patient (required) or hit (excluded).
* `descendants(codes)` — the codes plus everything below them. A criterion here
  is only **possible**: the patient's record does not settle it.
* `related(codes)` — both closures. The hard filter keeps a trial whose required
  list intersects this, so a possibly-unmet criterion stays in the candidate set
  and is counted as potential instead of being dropped.

`NOT_ASSESSED` holds `TX`/`NX`: they answer no ordinary criterion, and decide
only a criterion that names the code itself.
"""
from __future__ import annotations

#: child code -> its parent. Two levels only, matching the loader's options.
PARENTS = {
    't1mi': 't1', 't1a': 't1', 't1b': 't1', 't1c': 't1',
    't4a': 't4', 't4b': 't4', 't4c': 't4', 't4d': 't4',
    'n1mi': 'n1', 'n1a': 'n1', 'n1b': 'n1', 'n1c': 'n1',
    'n2a': 'n2', 'n2b': 'n2',
    'n3a': 'n3', 'n3b': 'n3', 'n3c': 'n3',
    'm0(i_plus)': 'm0',
}

#: The matcher fields this relation applies to (and their trial columns).
STAGE_FIELDS = {
    'tumor_stage': ('tumor_stages_required', 'tumor_stages_excluded'),
    'nodes_stage': ('nodes_stages_required', 'nodes_stages_excluded'),
    'distant_metastasis_stage': (
        'distant_metastasis_stages_required',
        'distant_metastasis_stages_excluded',
    ),
}

#: trial column -> its patient field (the matcher only sees the column name).
FIELD_BY_TRIAL_ATTR = {
    column: field for field, columns in STAGE_FIELDS.items() for column in columns
}

#: Codes that say "not assessed" rather than naming a category (#6026).
NOT_ASSESSED = frozenset({'tx', 'nx'})

_CHILDREN: dict[str, set[str]] = {}
for _child, _parent in PARENTS.items():
    _CHILDREN.setdefault(_parent, set()).add(_child)


def codes(value) -> list[str]:
    """The stage codes in a stored patient value, in order, deduplicated."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        parts = [str(part) for part in value]
    else:
        parts = str(value).split(',')
    out = []
    for part in parts:
        code = part.strip().lower()
        if code and code not in out:
            out.append(code)
    # A pair stored by an earlier release (`t4,t4a`) names one finding; keep the
    # most specific code, so the record is not widened back to its siblings
    # (`descendants('t4')` would make every `t4x` "possible").
    return [code for code in out if code not in {PARENTS.get(other) for other in out}]


def ancestors(codes_: list[str]) -> list[str]:
    """The codes plus every code above them (`n1a` -> `n1a`, `n1`)."""
    out = []
    for code in codes_:
        for candidate in (code, PARENTS.get(code)):
            if candidate and candidate not in out:
                out.append(candidate)
    return out


def descendants(codes_: list[str]) -> list[str]:
    """The codes plus every code below them (`t4` -> `t4`, `t4a`..`t4d`)."""
    out = []
    for code in codes_:
        for candidate in [code, *_CHILDREN.get(code, ())]:
            if candidate not in out:
                out.append(candidate)
    return out


def related(codes_: list[str]) -> list[str]:
    """Every code the patient's value bears a parent/child relation to."""
    out = ancestors(codes_) + descendants(codes_)
    return list(dict.fromkeys(out))


def not_assessed(codes_: list[str]) -> bool:
    """Whether the record answered "not assessed" and nothing else (#6026)."""
    return bool(codes_) and set(codes_) <= NOT_ASSESSED


def verdict(patient_codes, criteria, is_exclude):
    """The matcher verdict for one required or excluded criterion list.

    Required: `matched` when a criterion is the patient's code or above it,
    `unknown` when a criterion is below the patient's code or the record
    answered "not assessed", `not_matched` otherwise. Excluded: the same
    relation with the verdicts swapped.
    """
    if not criteria:
        return 'matched'
    patient = set(codes(patient_codes))
    if not patient:
        return 'unknown'
    # A trial column is contracted to be a list, but a malformed scalar must not
    # crash a request (a string would otherwise be compared character by
    # character): the matcher wraps scalars the same way (cb#6026).
    if not isinstance(criteria, (list, tuple, set, frozenset)):
        criteria = [criteria]
    criteria = {str(criterion) for criterion in criteria if criterion is not None}
    definite = bool(criteria & set(ancestors(list(patient))))
    possible = bool(criteria & set(descendants(list(patient))))
    undecided = not_assessed(list(patient))
    if is_exclude:
        if definite:
            return 'not_matched'
        return 'unknown' if possible or undecided else 'matched'
    if definite:
        return 'matched'
    return 'unknown' if possible or undecided else 'not_matched'
