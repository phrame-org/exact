"""Canonical spellings for a serum-creatinine measurement unit.

PROMOP carries the SI unit as ``UMOL/L``/``MICROMOL/L`` and may pad it; the
matcher's two stored forms are ``mg/dl`` and ``micromoles/l``. Both EXACT
read boundaries (the record surface and the PROMOP row adapter) normalise
through this one function so the same row cannot produce two eGFR results.
"""

#: Spellings that mean micromoles per litre.
_SI_ALIASES = frozenset({
    'umol/l', 'µmol/l', 'μmol/l', 'micromol/l', 'micromole/l', 'micromoles/l',
})

#: Spellings that mean milligrams per decilitre.
_MG_DL_ALIASES = frozenset({'mg/dl', 'mgdl', 'mg/dl.'})

SUPPORTED = frozenset({'mg/dl', 'micromoles/l'})


def canonical_creatinine_unit(value):
    """The matcher's unit spelling, or None when the value is not a unit.

    None is the unknown answer: the caller must not fall back to mg/dL, or a
    micromolar reading would be divided by 88.42.
    """
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if normalized in _SI_ALIASES:
        return 'micromoles/l'
    if normalized in _MG_DL_ALIASES:
        return 'mg/dl'
    return normalized if normalized in SUPPORTED else None
