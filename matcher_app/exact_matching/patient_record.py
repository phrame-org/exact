"""PROMOP `PatientRecord` presented through the matcher's `PatientInfo` surface (#5523).

The trial matcher / queryset duck-types a `PatientInfo`-shaped object: it reads the clinical
fields by name, reads `patient.geo_point` (distance is a HARD eligibility filter), and classifies
field types via `patient.__class__._meta.get_field(attr)` / marks derived fields read-only via
`patient.__class__.DERIVED_FIELDS_IN_SAVE`.

This is the package-owned half of that surface, extracted from CB's
`trials/matching/promop_surface.py` (CB #4606) so that the PROMOP-to-matcher field mapping
is owned by EXACT rather than by the host (#5523). The host supplies the two things that are
genuinely its own:

- **Schema** (`_meta`, `DERIVED_FIELDS_IN_SAVE`): the matcher's field vocabulary, a class
  attribute of the *host's* `PatientInfo`. Subclass `PatientRecordSurface` and set them; they
  are read as `patient.__class__.<attr>`, so they cannot be constructor arguments.
- **Geography**: `geo_point` is passed in. The record has no geometry column, and resolving
  country/postal to coordinates is a host catalog lookup (`derive_geo_point` in CB), not a
  patient-field mapping.

Everything else — field aliases, unit rescales, cytogenetic vocabulary translation, the
derived-property routing, the therapy-unknown filter and the pre-existing-condition cache
seeding — lives here and is covered by this package's tests.

`attributes_factory` defaults to this package's own `PatientInfoAttributes`, the copy the
matcher itself uses. A host may inject its own engine during migration; the parity gate must
prove the two agree before the injection is removed.

It never persists anything and lives for one request.
"""
from decimal import Decimal, DecimalException
from math import isfinite

from django.core.exceptions import ObjectDoesNotExist

#: PROMOP's unknown date-of-birth sentinel. `patient_age` derived from it is not
#: an age (#4887). Kept as a module constant rather than injected: it is a
#: PROMOP data convention, not host configuration, and a host that disagreed
#: about it would be reading a different patient anyway.
UNKNOWN_YEAR_OF_BIRTH = 1900


def _normalize_numeric_reading(value):
    """Coerce a numeric wire string to a number; malformed values are None.

    Booleans, blanks, non-finite and unparseable strings are malformed wire
    data, never numeric readings; numeric strings (e.g. '0.0') become Decimal
    so comparisons never multiply/concatenate the string (#6045).
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text or '_' in text:
            return None
        try:
            value = Decimal(text)
        except (DecimalException, ValueError):
            return None
    if not isinstance(value, (int, float, Decimal)):
        return None
    try:
        if isinstance(value, Decimal) and not value.is_finite():
            return None
        if not isfinite(value):
            return None
    except (DecimalException, ValueError, TypeError, ArithmeticError):
        return None
    return value


def _scaled(value, factor):
    """Multiply a numeric value by a unit-scale factor, preserving None (= unknown)."""
    value = _normalize_numeric_reading(value)
    if value is None:
        return None
    try:
        result = value * factor
    except (DecimalException, OverflowError, TypeError, ValueError):
        return None
    if hasattr(result, 'is_finite') and not result.is_finite():
        return None
    return result


def _usable_direct(record, field):
    """The direct column value, or None when absent/malformed boolean."""
    return _normalize_numeric_reading(getattr(record, field, None))


def _normalize_zero_reading(value):
    """Normalize a measured zero (including untyped string zeros) to numeric 0."""
    if isinstance(value, bool):
        return None
    from exact_matching.patient_info.zero_readings import is_measured_zero
    if is_measured_zero(value):
        return 0
    return _normalize_numeric_reading(value)


def _prefer_direct(record, field, otherwise):
    """The direct CB-parity value if PROMOP populated it (post pin-bump #4800 dev derives several
    directly), else the fallback conversion. Keeps the maps non-throwaway across the bump."""
    direct = getattr(record, field, None)
    return direct if direct is not None else otherwise


def _prefer_direct_zero_lab(record, field, otherwise):
    """`_prefer_direct` for the zero-reading labs (#6045): ignore malformed booleans."""
    direct = _usable_direct(record, field)
    if direct is not None:
        return direct
    return _normalize_numeric_reading(otherwise)


def _prefer_direct_numeric(record, field, otherwise):
    """`_prefer_direct` with numeric wire strings normalized (#509)."""
    direct = _usable_direct(record, field)
    if direct is not None:
        return direct
    return _normalize_numeric_reading(otherwise)


def _calcium_pair_value(record, pair_field, canonical_field):
    """The direct calcium pair value, else PROMOP's canonical mg/dL read-model."""
    direct = _normalize_numeric_reading(getattr(record, pair_field, None))
    if direct is not None and direct > 0:
        return direct
    canonical = _normalize_numeric_reading(getattr(record, canonical_field, None))
    return canonical if canonical is not None and canonical > 0 else None


def _calcium_pair_units(record, pair_field, canonical_field):
    """The unit paired with `_calcium_pair_value`."""
    direct = _normalize_numeric_reading(getattr(record, pair_field, None))
    if direct is not None and direct > 0:
        return getattr(record, f'{pair_field}_units', None) or 'mg/dL'
    if getattr(record, canonical_field, None) is not None:
        return 'mg/dL'
    return 'mg/dL'


def _canonical_first_lab(record, source, field):
    """Prefer a populated canonical column over its unreliable mirror (#557)."""
    canonical = getattr(record, source, None)
    if canonical is not None and not (isinstance(canonical, str) and not canonical.strip()):
        return _normalize_numeric_reading(canonical)
    return _usable_direct(record, field)


def _canonical_or_confirmed_direct_zero(canonical, direct, factor):
    """Canonical source wins; when absent only a measured direct zero is a reading.

    WBC, ALC and ANC document their direct columns as unreliable copies, so a
    nonzero direct value must never override the canonical column (#628/#4825).
    For #6045 the direct column is itself a confirmed-zero source; a measurable
    0 there is surfaced when the canonical column is absent or malformed
    boolean (scaling 0 keeps 0). Booleans never become numeric zero.
    """
    if canonical is not None and not isinstance(canonical, bool):
        return _scaled(canonical, factor)
    from exact_matching.patient_info.zero_readings import is_measured_zero
    if is_measured_zero(direct):
        # The direct source may be untyped JSON ('0.0'); a measured zero is
        # numeric zero, never a string repetition.
        return 0
    return None


#: PROMOP's canonical cytogenetic markers -> CB's `CytogenicMarker.code`. The two
#: vocabularies only overlap on `hyperdiploidy`; CB's matcher and its
#: `cytogenic_markers_required/excluded` trial codes speak CB's codes, so a raw
#: PROMOP string would never match. `del13q` has no CB code; CB's
#: `complexKaryotype`/`complexKaryotypeExcludingT1114` have no PROMOP value yet, so
#: those criteria stay unknown instead of being guessed (#5483).
CYTOGENETIC_MARKERS_TO_CB = {
    'del17p': 'del17p13',
    't(4;14)': 't414',
    't(11;14)': 't1114',
    't(14;16)': 't1416',
    '1q_gain': '1q21Amplification',
    '1q_amp': '1q21Amplification',
    'hyperdiploidy': 'hyperdiploidy',
    'MYC rearrangement': 'mycRearrangements',
}


def _cytogenetic_value(record):
    """PROMOP's marker summary under either column name.

    The pin CB runs today still calls it `cytogenic_markers`; the newer PROMOP line
    (migration 0222) renamed it to `cytogenetic_markers`. Read the new name first so a
    re-pin needs no change here, and fall back for the current pin.
    """
    value = getattr(record, 'cytogenetic_markers', None)
    return value if value is not None else getattr(record, 'cytogenic_markers', None)


def _cytogenetic_markers(value):
    """PROMOP's marker string in CB's vocabulary, comma-separated as CB expects.

    PROMOP stores `', '.join(canonical)` and a canonical value can itself carry a
    comma (`t(4;14)`), so split on the separator rather than on every comma. A value
    with no CB counterpart (an unrecognised import, or `del13q`) is dropped: CB has
    no code for it, and the rest of the set stays exact. A wholly unrecognised value
    returns '' so the criterion reads unknown rather than "no markers".
    """
    if not value:
        return ''
    codes = []
    for raw in str(value).split(', '):
        code = CYTOGENETIC_MARKERS_TO_CB.get(raw.strip())
        if code and code not in codes:
            codes.append(code)
    return ','.join(codes)



def _creatinine_unit(record):
    """The record's creatinine unit in the matcher's canonical spelling.

    Used for every surface read (eGFR and the scr_* arm), so the same record
    cannot produce two answers. An unknown token is returned unchanged: the
    calculator and the criteria gate both read it as unknown.
    """
    from exact_matching.patient_info.creatinine_units import canonical_creatinine_unit
    if _usable_direct(record, 'serum_creatinine_level') is None:
        return 'mg/dL'
    raw = getattr(record, 'serum_creatinine_level_units', None)
    return canonical_creatinine_unit(raw) or raw


def _age_unless_sentinel(record):
    """`patient_age`, or None when it was derived from PROMOP's unknown-DOB sentinel (#4887).

    Resolves the Person to read `year_of_birth` directly. If the Person cannot be reached at all the
    age's provenance is unknown, so it is reported as unknown rather than trusted — the sentinel is
    precisely the case that would otherwise leak through.
    """
    try:
        year_of_birth = record.person.year_of_birth
    except (AttributeError, ObjectDoesNotExist):
        return None
    return None if year_of_birth == UNKNOWN_YEAR_OF_BIRTH else record.patient_age


#: PROMOP's progression column stores the display label (`Active`, `Smoldering`).
#: EXACT's `value_domain` is the lowercase code, and membership is exact on
#: purpose, so the label reads as "not answered" (#5550). Other PROMOP states
#: (`Stable Disease`, `Relapsed`) are different concepts, not spelling variants,
#: and stay untouched — the domain then reports them as unknown, which is honest.
PROGRESSION_CODES = {'active': 'active', 'smoldering': 'smoldering'}


def progression_code(value):
    """PROMOP progression label → EXACT code; unknown labels pass through unchanged.

    Known labels are compared case- and whitespace-insensitively. Unknown values —
    including a non-string, which the inline JSON path can produce — are returned
    as-is: the exact `value_domain` membership then rejects them, which is the
    honest "unanswered", not a guess.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return value
    return PROGRESSION_CODES.get(text.casefold(), value)


#: PROMOP's receptor vocabulary is the LOINC answer list (`Positive`, `Negative`,
#: `Equivocal` — promop migrations 0196/0197). The matcher compares CB's
#: `*_plus` / `*_minus` codes, so the label is not an answer. `Positive` maps to
#: the generic parent only: the label carries no expression level, and inventing
#: `*_with_hi_exp` would be clinical detail PROMOP did not record. `Equivocal`
#: establishes neither direction and is **not** `her2_low`; it stays unknown
#: (#5553). A CB-authored record can already hold the code (`er_plus`,
#: `hr_plus_with_hi_exp`, …); those pass through unchanged.
_RECEPTOR_FIELDS = {
    'estrogen_receptor_status': 'er',
    'progesterone_receptor_status': 'pr',
    'her2_status': 'her2',
    'hr_status': 'hr',
}

_RECEPTOR_LABEL_CODES = {
    'er': {'positive': 'er_plus', 'negative': 'er_minus'},
    'pr': {'positive': 'pr_plus', 'negative': 'pr_minus'},
    'her2': {'positive': 'her2_plus', 'negative': 'her2_minus', 'her2 low': 'her2_low'},
    'hr': {
        'positive': 'hr_plus', 'hr+': 'hr_plus',
        'negative': 'hr_minus', 'hr-': 'hr_minus',
    },
}

_RECEPTOR_CODES_BY_KIND = {
    'er': frozenset({
        'er_minus', 'er_plus', 'er_plus_with_low_exp', 'er_plus_with_hi_exp',
    }),
    'pr': frozenset({
        'pr_minus', 'pr_plus', 'pr_plus_with_low_exp', 'pr_plus_with_hi_exp',
    }),
    'her2': frozenset({'her2_plus', 'her2_minus', 'her2_low'}),
    'hr': frozenset({
        'hr_minus', 'hr_plus', 'hr_plus_with_low_exp', 'hr_plus_with_hi_exp',
    }),
}


def receptor_status_code(value, kind):
    """PROMOP receptor label → CB/EXACT code, or None when it establishes none.

    A known code passes through (a CB-authored record). A label maps only when
    it is unambiguous; everything else — `Equivocal`, free text, an unknown
    subtype — becomes None rather than a clinical guess.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    folded = text.casefold()
    # Only this field's own codes pass: a wrong-axis value (`pr_plus` in the ER
    # column) is corrupt data, not an answer.
    if folded in _RECEPTOR_CODES_BY_KIND.get(kind, ()):
        return folded
    return _RECEPTOR_LABEL_CODES.get(kind, {}).get(folded)


#: EXACT's staging options are the loader's lower-case codes (`t2`, `n1`,
#: `m0(i_plus)`); the loader writes the display title with the code as its
#: prefix. CB's own writes store the code, imported OMOP facts carry either the
#: title or the staging concept's description, so all three are accepted and
#: anything outside the list stays unknown (#5553).
TNM_STAGE_CODES = {
    'tumor_stage': frozenset({
        'tx', 't0', 'tis', 't1', 't1mi', 't1a', 't1b', 't1c',
        't2', 't3', 't4', 't4a', 't4b', 't4c', 't4d',
    }),
    'nodes_stage': frozenset({
        'nx', 'n0', 'n1', 'n1mi', 'n1a', 'n1b', 'n1c',
        'n2', 'n2a', 'n2b', 'n3', 'n3a', 'n3b', 'n3c',
    }),
    'distant_metastasis_stage': frozenset({'m0', 'm0(i_plus)', 'm1'}),
}

#: Imported OMOP facts store the staging *concept's* description, not the
#: loader's code (`American Joint Committee on Cancer cT4 (qualifier value)` for
#: the `t4` option). The description is stripped of that concept decoration
#: before the lookup.
#:
#: The `c` (clinical) / `p` (pathological) prefix is a staging axis EXACT's
#: option code does not carry, so it is removed. For the nodal field the axes
#: are not interchangeable at the letter level: the loader's letters are mostly
#: counts (`n2a` is "4–9 axillary nodes") while `cN2a` is "fixed or matted
#: axillary nodes", and `pN3b` can be one positive node. So a clinical
#: description resolves to its bare category (`cN2` → `n2`), to its letter for
#: the subcategories whose option states the same anatomy
#: (`_CLINICAL_NODE_ANATOMICAL_CODES`), and otherwise stays unknown (`cN2a`,
#: `cN3b`) — neither a count-bearing subcategory nor a categorical claim about
#: one. A pathological letter is the loader's own definition and keeps its
#: precision, except `_PATHOLOGICAL_NODE_CATEGORY_ONLY`. A letter the vocabulary
#: has no option for is unreadable rather than its category. A bare code or
#: loader title round-trips exactly, including a subcategory a CB author selected.
#:
#: The value emitted is ONE code. `stage_hierarchy` carries the parent/child
#: relation for matching, so a criterion authored on the category matches a
#: subcategory record, a criterion on a subcategory is potential for a
#: category-only record, and a not-assessed code answers no ordinary criterion
#: (#6026). The surface must not widen the value to its parent: that leaked into
#: the patient-facing selector and made sibling subcategories look possible.
#:
#: `yp` (post-neoadjuvant) is deliberately NOT stripped: EXACT models that
#: modality as a separate option axis, and collapsing it onto the plain code
#: would assert a T/N category the description qualifies.
#:
#: A description that still names a qualifier the vocabulary lacks (`cN0(i-)`,
#: the stage group `Stage IIA`) stays unknown: no option asserts it. Only the
#: exact FSN form is accepted (no `AJCC` abbreviation, no trailing period); a
#: paraphrase reads as unknown rather than being guessed.
_AJCC_CONCEPT_PREFIX = 'american joint committee on cancer'
_AJCC_QUALIFIER_SUFFIX = ' (qualifier value)'


#: AJCC pathological node categories whose definition does not reduce to one
#: node count: pN3b is "pN1a or pN2a with cN2b, or pN2a with pN1b", so it can be
#: one positive node while the loader's `n3b` option means 4–9. It keeps its
#: category only.
_PATHOLOGICAL_NODE_CATEGORY_ONLY = frozenset({'n3b'})

#: The node codes AJCC defines on the clinical axis: the bare categories, the
#: sentinel-node micrometastasis, and the lettered subcategories whose option
#: states the same anatomical finding (internal mammary only, infraclavicular,
#: supraclavicular). The remaining clinical letters (`cN2a`, `cN3b`, …) describe
#: fixation and level, which no option can express, so they stay unknown rather
#: than being read as a count-bearing subcategory or as a claim about an
#: exclusion the count would settle.
_CLINICAL_NODE_ANATOMICAL_CODES = frozenset({'n2b', 'n3a', 'n3c'})
_CLINICAL_NODE_CODES = (
    frozenset({'nx', 'n0', 'n1', 'n2', 'n3', 'n1mi'})
    | _CLINICAL_NODE_ANATOMICAL_CODES
)

#: A pathological M0 does not exist in AJCC breast staging (absence of distant
#: metastasis is a clinical assessment), so a `p` axis on the M0 codes is not a
#: readable value.
_UNSTAGED_AXIS_CODES = frozenset({'m0', 'm0(i_plus)'})


def _stage_token(text):
    """The value's code-shaped token, whether it named an axis, and the axis.

    A decorated value is an imported AJCC concept description or a value that
    spelled out its clinical/pathological axis; a bare code or loader title is
    not, and round-trips exactly.
    """
    text = ' '.join(text.split())
    folded = text.casefold()
    named_axis = (
        folded.startswith(_AJCC_CONCEPT_PREFIX + ' ')
        or (len(folded) > 2 and folded[0] in 'cp' and folded[1] in 'tnm')
    )
    # The loader's display title carries the code before a colon
    # (`T2: Invasive Tumor …`); a description that already named its axis is
    # free text we must not truncate (`cT4: not confirmed`).
    if ':' in text and not named_axis:
        # A loader display title: the code before the colon, and nothing else.
        # Concept decoration is not stripped off a truncated token, so
        # `T4 (qualifier value): not confirmed` stays unknown.
        code = text.split(':', 1)[0].strip().casefold().replace('+', '_plus')
        return code, False, None
    decorated = False
    axis = None
    if folded.endswith(_AJCC_QUALIFIER_SUFFIX):
        folded = folded[:-len(_AJCC_QUALIFIER_SUFFIX)].strip()
        decorated = True
    if folded.startswith(_AJCC_CONCEPT_PREFIX + ' '):
        folded = folded[len(_AJCC_CONCEPT_PREFIX):].strip()
        decorated = True
    code = folded.replace('+', '_plus')
    if len(code) > 2 and code[0] in 'cp' and code[1] in 'tnm':
        axis = code[0]
        code = code[1:]
        decorated = True
    return code, decorated, axis


def _lettered(code):
    """`n2a` / `t4d`: a category followed by one subcategory letter."""
    return len(code) > 2 and code[-1] in 'abcd' and code[1:-1].isdigit()


def _lettered_letters(generic, options):
    """The subcategory letters the vocabulary has for `generic`."""
    return {
        option[-1] for option in options
        if len(option) == len(generic) + 1
        and option.startswith(generic) and option[-1] in 'abcd'
    }


def _described_node_code(code, axis, options):
    """The node code an imported description establishes, or None.

    A clinical description establishes its bare category (`n2`); the lettered
    clinical subcategories stay unknown unless the option states the same
    anatomical finding, because the letter describes fixation and level. A
    pathological letter is the loader's own definition, except
    `_PATHOLOGICAL_NODE_CATEGORY_ONLY`. The parent category is no longer emitted
    with the code: `stage_hierarchy` matches a category criterion for a
    subcategory record (#6026).
    """
    if axis == 'c':
        if code not in _CLINICAL_NODE_CODES:
            return None
        return code
    if not _lettered(code):
        return code
    generic, letter = code[:-1], code[-1]
    if generic not in options or letter not in _lettered_letters(generic, options):
        return None
    if code in _PATHOLOGICAL_NODE_CATEGORY_ONLY:
        return generic
    return code


def _is_canonical_pair(parent, child, options):
    """Whether `parent,child` is a pair an earlier release normalized to.

    Kept as input support only: the surface emits a single code now, but a row
    normalized before the change must not lose its value on a second pass.
    """
    from exact_matching.stage_hierarchy import PARENTS

    return (
        parent in options and child in options
        and PARENTS.get(child) == parent
        # Never a pair this coder emitted: a pathological node code whose
        # definition spans counts was collapsed to its category instead.
        and child not in _PATHOLOGICAL_NODE_CATEGORY_ONLY
    )


def tnm_stage_code(field, value):
    """PROMOP's T/N/M value → EXACT's option code, or None.

    Reads the token before the first colon (`T2: Invasive Tumor …` → `t2`),
    strips the AJCC concept decoration and the clinical/pathological prefix
    (`American Joint Committee on Cancer cT4 (qualifier value)` → `t4`), and
    normalises `+` to `_plus` so the `M0(i+)` title lands on the loader's
    `m0(i_plus)` code. The surface emits a single code: `stage_hierarchy` matches
    a category criterion for a subcategory record (#6026). A bare code or loader
    title still round-trips to its exact option. Anything unrecognised is
    unknown, never passed through.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    options = TNM_STAGE_CODES[field]
    if ',' in text and ':' not in text and ' ' not in text:
        # A pair normalized by an earlier release (only `parent,child` forms this
        # coder emitted then). The surface emits a single code now (#6026), so a
        # second pass must not lose such a stored value; an arbitrary
        # combination (`m0,m1`) is a contradiction, not a value.
        parts = [part.casefold() for part in text.split(',')]
        if len(parts) == 2 and _is_canonical_pair(parts[0], parts[1], options):
            return ','.join(parts)
        return None
    code, decorated, axis = _stage_token(text)
    if axis == 'p' and field == 'distant_metastasis_stage' and code in _UNSTAGED_AXIS_CODES:
        return None
    if decorated and field == 'nodes_stage':
        code = _described_node_code(code, axis, options)
        if code is None:
            return None
    return code if code in options else None


#: FL grade vocabulary: PROMOP normalises to `1`/`2`/`3`/`3A`/`3B` (and can
#: emit them from a stored title), EXACT's option codes are numeric (#5553).
TUMOR_GRADE_CODES = {
    '1': '10', '2': '20', '3': '30', '3a': '31', '3b': '32',
    '10': '10', '20': '20', '30': '30', '31': '31', '32': '32',
}


def tumor_grade_code(value):
    """PROMOP grade → EXACT's numeric code, or None when it is not a grade."""
    if value is None:
        return None
    text = str(value).strip().casefold()
    if not text:
        return None
    if text.startswith('grade'):
        text = text[len('grade'):].strip()
    return TUMOR_GRADE_CODES.get(text)


#: BC histology: PROMOP stores the OMOP/FHIR description, EXACT compares the
#: loader's code. Titles are the exact `LoadBcOptions.load_histologic_types`
#: labels plus the OMOP descriptions the same subtype is imported under
#: (case/whitespace-insensitive); a code already passes through.
HISTOLOGIC_TYPE_CODES = {
    'infiltrating ductal carcinoma (idc)': 'infiltrating_ductal_carcinoma',
    'ductal carcinoma in situ (dcis)': 'dcis',
    'infiltrating lobular carcinoma (ilc)': 'infiltrating_lobular_carcinoma',
    'lobular carcinoma in situ (lcis)': 'lcis',
    'mixed ductal and lobular carcinoma': 'mixed_ductal_and_lobular_carcinoma',
    'mucinous (colloid) carcinoma': 'mucinous_colloid_carcinoma',
    'tubular carcinoma': 'tubular_carcinoma',
    'medullary carcinoma': 'medullary_carcinoma',
    'papillary carcinoma': 'papillary_carcinoma',
    'metaplastic carcinoma': 'metaplastic_carcinoma',
    'paget disease of the nipple': 'paget_disease_of_the_nipple',
    'inflammatory carcinoma': 'inflammatory_carcinoma',
    # The OMOP breast-cancer descriptions name the same subtypes. "Of breast" is
    # the site, not a different code, so the description lands on the generic
    # EXACT option instead of the clinical suffix becoming an invented code
    # (#5553). The audited SNOMED displays PROMOP's own field-curation export
    # records for these options (`omop_core/data/field_curation_v1.json`) are
    # the same defect under another name; they are exact keys, not fuzzy rules.
    # `Breast carcinoma, NOS` is deliberately absent: NOS says the subtype was
    # not recorded, so no option asserts it.
    'invasive ductal carcinoma of breast': 'infiltrating_ductal_carcinoma',
    'invasive lobular carcinoma of breast': 'infiltrating_lobular_carcinoma',
    'infiltrating duct carcinoma': 'infiltrating_ductal_carcinoma',
    'ductal carcinoma in situ': 'dcis',
    'infiltrating lobular carcinoma': 'infiltrating_lobular_carcinoma',
    'lobular carcinoma in situ': 'lcis',
    'mucinous adenocarcinoma': 'mucinous_colloid_carcinoma',
    'tubular adenocarcinoma': 'tubular_carcinoma',
    'paget disease of breast': 'paget_disease_of_the_nipple',
    'inflammatory carcinoma of breast': 'inflammatory_carcinoma',
}

_HISTOLOGIC_TYPE_CODE_VALUES = frozenset(HISTOLOGIC_TYPE_CODES.values())


def histologic_type_code(value):
    """PROMOP histology description → EXACT's code, or None when unmatched.

    A description EXACT has no option for (a non-BC histology, a local variant)
    stays unknown; mapping it loosely would assert a subtype the trial did not
    select.
    """
    if value is None:
        return None
    text = ' '.join(str(value).split())
    if not text:
        return None
    folded = text.casefold()
    if folded in _HISTOLOGIC_TYPE_CODE_VALUES:
        return folded
    return HISTOLOGIC_TYPE_CODES.get(folded)


#: EXACT has two menopausal codes. PROMOP stores a free-text label
#: (`Pre-menopausal`); separators are normalised before the exact lookup, so
#: `peri-menopausal` and any other state remain unresolved rather than being
#: forced into pre/post (#5553).
_MENOPAUSAL_STATUS_CODES = {
    'premenopausal': 'pre_menopausal',
    'postmenopausal': 'post_menopausal',
}


def menopausal_status_code(value):
    """PROMOP menopausal label → EXACT's code, or None for any other state."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    normalised = ''.join(ch for ch in text.casefold() if ch not in ' -_')
    return _MENOPAUSAL_STATUS_CODES.get(normalised)


#: Fields whose PROMOP storage vocabulary differs from the matcher's. Both the
#: packaged surface and a host that still owns its adapter dispatch through this
#: map, so the crosswalk cannot drift between them (#5553). `staging_modalities`
#: is deliberately not here: the row adapter normalizes its
#: `c → Clinical` label and the surface does not, a pre-existing gap that needs
#: its own decision rather than being folded into this one.
CATEGORICAL_CODES = {
    **{
        field: (lambda value, kind=kind: receptor_status_code(value, kind))
        for field, kind in _RECEPTOR_FIELDS.items()
    },
    **{
        field: (lambda value, field=field: tnm_stage_code(field, value))
        for field in TNM_STAGE_CODES
    },
    'tumor_grade': tumor_grade_code,
    'histologic_type': histologic_type_code,
    'menopausal_status': menopausal_status_code,
}


def _derive_progression(surface):
    """Replicate CB's `PatientInfo.save` progression rule from meets_crab / meets_slim (both PROMOP-
    derived). 'active' if either CRAB/SLiM is met, 'smoldering' if both are explicitly not met, else
    None (unknown) — matching CB's `is True` / `is False` guards, so an unknown input stays unknown."""
    meets_crab, meets_slim = surface.meets_crab, surface.meets_slim
    if meets_crab is True or meets_slim is True:
        return 'active'
    if meets_crab is False and meets_slim is False:
        return 'smoldering'
    return None


#: §6 conversion table (#4803): CB-parity matcher field ← its PROMOP source, for fields that PROMOP
#: derives under a differently-named or differently-scaled column (semantic-gap §3/§4.1). Each entry
#: is a full override function of the PatientRecord that already embeds **prefer-direct-else-convert**.
#:
#: **Unit coupling (important):** the matcher's `get_value()` converts the CBC counts using their
#: `*_units` field, so a value in cells/µL MUST be paired with a `CELLS/UL` unit — PROMOP defaults the
#: unit to `CELLS/L`, which would make the matcher rescale 7500 → 0.0075. So for a *mapped* count the
#: `*_units` field is forced to `CELLS/UL`; when the direct CB-parity value is used instead, the unit
#: tracks PROMOP's (value+unit stay self-consistent).
#:
#: Deliberately NOT here yet (later #4803 slices): `red_blood_cell_count` (a genuine meaning-differs —
#: CB unit CELLS/L + DecimalField overflow; delegated → None/unknown for now, no unit hazard since the
#: matcher does not convert a None value); `supportive_therapies` (Text→list). (Group N is a no-op —
#: the matcher coerces None→False for bool_restriction. The five Group-D re-derivations are handled
#: separately via `_DERIVED_VIA_ATTRIBUTES` + `progression` below, not through _FIELD_MAPS.)

#: PROMOP writes the *label* for refractory status; EXACT compares codes, and its
#: matcher treats **any** other non-empty value as refractory
#: (`matcher.py:756-775`). So an unrecognised label is not a harmless
#: pass-through: `Unknown` and `Not Refractory` both currently read as
#: "refractory". Unknown labels become None (unknown) rather than a clinical
#: assertion (#5552).
REFRACTORY_STATUS_TO_CB = {
    'not refractory': 'notRefractory',
    'not refractory (progression halted)': 'notRefractory',
    'notrefractory': 'notRefractory',
    'primary refractory': 'primaryRefractory',
    'primaryrefractory': 'primaryRefractory',
    'secondary refractory': 'secondaryRefractory',
    'secondaryrefractory': 'secondaryRefractory',
    'multi-refractory': 'multiRefractory',
    'multi refractory': 'multiRefractory',
    'multirefractory': 'multiRefractory',
    # A bare `Refractory` has no code in EXACT's option list; mapping it to a
    # subtype would invent one, and passing it through relies on the matcher's
    # "any other value is refractory" fallback. It stays unknown until a generic
    # refractory code is agreed.
    'refractory': None,
    'unknown': None,
    '': None,
}


def refractory_status_code(value):
    """PROMOP's refractory label → EXACT's code, or None for "unknown".

    Already-canonical codes pass through. Anything unrecognised is treated as
    unknown on purpose: the matcher's fallback turns an arbitrary string into a
    positive refractory assertion.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    mapped = REFRACTORY_STATUS_TO_CB.get(text.casefold())
    if mapped is not None or text.casefold() in ('unknown', ''):
        return mapped
    if text in REFRACTORY_STATUS_TO_CB.values():
        return text
    return None


_FIELD_MAPS = {
    # SCT is already an OMOP-derived date on the pinned projection. Keep it
    # PROMOP-owned; the host attribute service derives days and handles future
    # dates as unknown. No stored verdict or CB date fallback crosses this seam.
    'stem_cell_transplant_date': lambda r: r.sct_date,
    # PROMOP stores the label (`Not Refractory`, `Unknown`); EXACT expects the
    # code and otherwise treats any non-empty value as refractory (#5552).
    'treatment_refractory_status': lambda r: refractory_status_code(getattr(r, 'treatment_refractory_status', None)),
    # Group U — unit ×scale (10³/µL → cells/µL), value + its canonical unit as a coherent pair.
    #
    # WBC and ANC convert ALWAYS from the canonical `*_thousand_per_ul` column (×1000 → cells/µL) and
    # NEVER _prefer_direct, because after the promop `cb`←`dev` back-merge (#2omop-federated-UI) the
    # derivation populates their direct legacy columns with the 10³/µL value UNSCALED, not cells/µL:
    #   • `white_blood_cell_count`      = canonical WBC (10³/µL), with `_units` = canonical_wbc_unit()
    #     (a 10³/µL unit, NOT 'CELLS/UL') — patient_record_service `_LOINC_LAB_FIELDS` 6690-2 block.
    #     WBC's canonical is unit-normalized by `wbc_to_canonical`, so it is reliably 10³/µL.
    #   • `absolute_neutrophile_count`  = `anc_thousand_per_ul` copied verbatim via `_LAB_FIELD_ALIASES`
    #     (#471); the direct column is nothing but a co-populated copy of the canonical (no independent
    #     value), so _prefer_direct would read the same 10³/µL number 1000× low.
    # Preferring those direct columns (as the pre-back-merge maps did) reads 1000× low — the same failure
    # ALC (#4825) documents below. The canonical column is derived from the same fact and is always
    # co-populated, so always-convert loses no data; the paired `*_units` is therefore UNCONDITIONALLY
    # 'CELLS/UL' (matches the ×1000 value; the matcher's get_value convertor then reads it as identity).
    # CAVEAT (ANC): unlike WBC, `anc_thousand_per_ul` is a raw `value_as_number` copy with NO ingest unit
    # normalization, so an externally-imported ANC fact in cells/µL would be mis-scaled ×1000. The unit is
    # discarded upstream (the canonical column carries no companion unit), so the seam cannot recover it —
    # the real fix is upstream ingest normalization, tracked as promop#640 (same class as ALC #4825). The
    # CB write path (which this round-trip covers) always stores 10³/µL, so this is correct for the
    # integration's own writes; prefer-direct is NOT an alternative (it reads the co-populated 10³/µL alias
    # 1000× low and breaks the CB round-trip).
    'white_blood_cell_count':
        lambda r: _canonical_or_confirmed_direct_zero(
            r.wbc_count_thousand_per_ul,
            getattr(r, 'white_blood_cell_count', None), 1000),
    'white_blood_cell_count_units':
        lambda r: 'CELLS/UL',
    'absolute_neutrophile_count':
        lambda r: _canonical_or_confirmed_direct_zero(
            r.anc_thousand_per_ul,
            getattr(r, 'absolute_neutrophile_count', None), 1000),
    'absolute_neutrophile_count_units':
        lambda r: 'CELLS/UL',
    # platelet_count — KEEPS _prefer_direct (unlike WBC/ANC). Its direct `platelet_count` column is NOT
    # the 1000×-low alias copy: `_LEGACY_LAB_CONCEPT_FIELDS` ('platelet count' → 'platelet_count',
    # patient_record_service ~L477) fills it from the raw source `value_as_number` WITH its own paired
    # unit, and it is NOT co-populated with `platelet_count_thousand_per_ul` (a SNOMED-coded platelet
    # count populates only the direct column). Always-scaling from the canonical would silently drop
    # that value to None. So prefer the direct value (correct value+unit) and fall back to the ×1000
    # canonical (#4764: CB's canonical is now cells/µL) when only the LOINC/source-value path populated it.
    'platelet_count':
        lambda r: _prefer_direct_zero_lab(
            r, 'platelet_count', _scaled(r.platelet_count_thousand_per_ul, 1000)),
    'platelet_count_units':
        lambda r: r.platelet_count_units
        if _usable_direct(r, 'platelet_count') is not None else 'CELLS/UL',
    # RBC. PROMOP's canonical column is million/µL (`rbc_million_per_ul`); the
    # legacy `red_blood_cell_count` column is the same number copied by
    # `_LAB_FIELD_ALIASES`, but its unit defaults to CELLS/L. Pairing the number
    # with that unit is a scale mismatch (#5555). The trial thresholds are
    # authored on the million/µL scale (`10*12/L`), and CB's convertor treats
    # `10*6/uL` as identity with it.
    # Prefer the direct/legacy column: PROMOP preserves pending user edits there
    # while the canonical column still holds the pre-edit value. Fall back to the
    # canonical column when the direct one is empty. Both hold million/µL.
    'red_blood_cell_count':
        lambda r: _prefer_direct_numeric(
            r, 'red_blood_cell_count', r.rbc_million_per_ul),
    'red_blood_cell_count_units':
        lambda r: '10*6/uL'
        if (r.red_blood_cell_count is not None or r.rbc_million_per_ul is not None)
        else r.red_blood_cell_count_units,
    # absolute_lymphocyte_count (MCL/CLL lymphocytosis, cells/µL) — ×1000 from the 10³/µL source, no
    # *_units field. Deliberately NOT _prefer_direct here (#4825): the PROMOP `absolute_lymphocyte_count`
    # column is unreliable — `_get_cll_data` (patient_record_service, LOINC 731-0) copies the Measurement's
    # 10³/µL value straight into this cells/µL parity field WITHOUT the ×1000, and it runs unconditionally
    # (not just for CLL), so for ANY patient with an ALC fact the direct column reads 1000× low.
    # `alc_thousand_per_ul` is derived from the SAME 731-0 fact by the general CBC map and is correctly
    # 10³/µL. Whenever the direct column is populated `alc_thousand_per_ul` is too (same fact), so no data
    # is lost by ignoring the direct column; and `alc_thousand_per_ul` can be populated when the direct
    # column is NOT (a source-value-only ALC fact), where the direct column would be untrustworthy anyway —
    # so always converting from `alc_thousand_per_ul` is strictly the safer source.
    # (Root cause is PROMOP-side; tracked as a promop derivation issue. This defends the matcher meanwhile.)
    'absolute_lymphocyte_count':
        lambda r: _canonical_or_confirmed_direct_zero(
            r.alc_thousand_per_ul,
            getattr(r, 'absolute_lymphocyte_count', None), 1000),
    'clonal_plasma_cells':
        lambda r: _normalize_zero_reading(
            getattr(r, 'clonal_plasma_cells', None)),
    'flipi_score':
        lambda r: _normalize_numeric_reading(
            getattr(r, 'flipi_score', None)),
    # Demographics (#4887). PROMOP's derivation speaks its own dialect for both of these, so the
    # surface converts them back into the vocabulary the matcher's configs are written against.
    #
    # gender: the derivation emits 'M' / 'F' / 'U' (patient_record_service), but CB's GenderChoices are
    # 'M' / 'F' / 'UN' / ''. Only 'U' differs, and left alone it reaches the matcher as a code that
    # exists in no CB option list.
    'gender': lambda r: 'UN' if r.gender == 'U' else r.gender,
    # patient_age: `ensure_person_linked` seeds a placeholder Person with year_of_birth=1900 (PROMOP's
    # own unknown-DOB convention), and the derivation subtracts it blind — so a CB-originated patient
    # with no age surfaced as `today.year - 1900`, i.e. 126 in 2026. That is not "unknown", it is a
    # confident wrong number driving every age criterion.
    #
    # Test the SOURCE, not the arithmetic. `PatientRecord.patient_age` is materialised by
    # `refresh_patient_record` and is not in `_OMOP_DERIVED_FIELDS`, so it is only recomputed when some
    # signalled write happens — a row derived in 2025 still stores 125. Comparing against
    # `today.year - 1900` would therefore stop recognising the sentinel every New Year, and would also
    # suppress a stale 126 that legitimately came from year_of_birth 1899. Reading `year_of_birth` is
    # exact and year-independent instead. It does discard the age of someone genuinely born in 1900 —
    # unavoidable while the sentinel IS a real year — but no other outlier.
    #
    # Fails SAFE. `RelatedObjectDoesNotExist` subclasses `AttributeError`, so a plain `getattr(...,
    # None)` default would swallow exactly the case where the guard cannot do its job and hand the
    # matcher the raw 126 back. Unknown provenance ⇒ unknown age.
    'patient_age': _age_unless_sentinel,
    # Group R — rename, same unit (no *_units conversion applies to these).
    # Read only the upstream SCT date projection. Missing/future dates remain
    # unknown in PatientInfoAttributes; never substitute the native CB date.
    # This is a read adapter, not evidence of host source-write support.
    'stem_cell_transplant_date': lambda r: r.sct_date,
    'lactate_dehydrogenase_level':
        lambda r: _canonical_first_lab(
            r, 'ldh_u_l', 'lactate_dehydrogenase_level'),
    'liver_enzyme_levels_alt':
        lambda r: _prefer_direct_numeric(
            r, 'liver_enzyme_levels_alt', r.alt_u_l),
    'liver_enzyme_levels_ast':
        lambda r: _prefer_direct_numeric(
            r, 'liver_enzyme_levels_ast', r.ast_u_l),
    'liver_enzyme_levels_alp':
        lambda r: _prefer_direct_numeric(
            r, 'liver_enzyme_levels_alp', r.alkaline_phosphatase_u_l),
    'creatinine_clearance_rate':
        lambda r: _prefer_direct_zero_lab(
            r, 'creatinine_clearance_rate', r.creatinine_clearance_ml_min),
    'pd_l1_tumor_cels':
        lambda r: _normalize_numeric_reading(
            getattr(r, 'pd_l1_tumor_cells', None)),  # CB field name is a typo of the PROMOP column
    'cytogenic_markers': lambda r: r.cytogenetic_markers,  # PROMOP corrected the legacy spelling
    # Organ-function labs (#4827): the matcher reads the CB-parity name, but the RELIABLE PROMOP source
    # is a differently-named LOINC-coded column. `_get_laboratory_data` also fills the direct CB-parity
    # column via concept-NAME substring matching (with the correct paired unit) — but eGFR has NO legacy
    # name mapping (its direct column is ALWAYS NULL), and the name match is fragile for the others. So
    # prefer the direct value (right unit, paired) when present, else fall back to the canonical
    # LOINC-coded column (SAME unit). Unlike ALC (#4825), the direct columns here carry the correct unit,
    # so _prefer_direct is safe. Pair each *_units to the field's default_unit so get_value's convertor
    # (which reads the *_units attr) is identity when the canonical fallback is used.
    # KNOWN upstream P3 (pre-existing, unchanged by this map): `_get_laboratory_data` fills each direct
    # column by loose concept-NAME substring — 'hemoglobin' also matches "Hemoglobin A1c", 'calcium'
    # matches ionized, 'creatinine' matches "creatinine clearance", 'bilirubin' matches "direct
    # bilirubin" — so a direct column can hold a clinically wrong analyte/scale that then wins here. Root
    # fix is a tighter PROMOP name match (promop#545); this map only ADDS the canonical LOINC fallback.
    # Also (promop#545, unit dimension): the canonical *_g_dl/*_mg_dl columns are `value_as_number` copied
    # WITHOUT converting `unit_source_value`, so they assume the source lab is already in the named unit;
    # a lab ingested in SI units (e.g. hemoglobin g/L) would read 10× off. PROMOP must normalize on ingest;
    # the surface can't (the canonical column doesn't carry its unit). Common case (US/LOINC default unit)
    # is correct, and this is strictly better than the pre-fix read-gap (unknown), so it does not block.

    'hemoglobin_level':
        lambda r: _prefer_direct_zero_lab(r, 'hemoglobin_level', r.hemoglobin_g_dl),
    'hemoglobin_level_units':
        lambda r: r.hemoglobin_level_units
        if _usable_direct(r, 'hemoglobin_level') is not None else 'g/dL',
    # albumin — canonical `albumin_g_dl`; the legacy `albumin_level` column is
    # filled only by the loose concept-name map, so prefer it when present and
    # fall back to the LOINC-coded canonical column, same unit (#5555).
    'albumin_level':
        lambda r: _prefer_direct_numeric(
            r, 'albumin_level', r.albumin_g_dl),
    'albumin_level_units':
        lambda r: r.albumin_level_units
        if _usable_direct(r, 'albumin_level') is not None else 'g/dL',
    'serum_calcium_level':
        lambda r: _prefer_direct_numeric(
            r, 'serum_calcium_level', r.serum_calcium_mg_dl),
    'serum_calcium_level_units':
        lambda r: r.serum_calcium_level_units
        if _usable_direct(r, 'serum_calcium_level') is not None else 'mg/dL',
    'ionized_calcium_level':
        lambda r: _calcium_pair_value(
            r, 'ionized_calcium_level', 'ionized_calcium_mg_dl'),
    'ionized_calcium_level_units':
        lambda r: _calcium_pair_units(
            r, 'ionized_calcium_level', 'ionized_calcium_mg_dl'),
    'albumin_corrected_serum_calcium_level':
        lambda r: _calcium_pair_value(
            r, 'albumin_corrected_serum_calcium_level',
            'albumin_corrected_serum_calcium_mg_dl'),
    'albumin_corrected_serum_calcium_level_units':
        lambda r: _calcium_pair_units(
            r, 'albumin_corrected_serum_calcium_level',
            'albumin_corrected_serum_calcium_mg_dl'),
    # serum_creatinine / total-bilirubin — same Group-R pattern (rename, no scale; SimpleCToSiConvertor
    # cf 88.42/17.1 is identity when from==to, so the paired 'mg/dL' unit keeps the canonical fallback
    # un-rescaled). This enables the ABSOLUTE-threshold match (trial *_abs_min/max, read via the mapping
    # key here). The ULN-RATIO paths (get_uln_value → Scr/BiliT UlnCalculator) key on race/ethnicity
    # vocab and stay a KNOWN-INTERIM miss→None (promop#526) — unaffected here.
    'serum_creatinine_level':
        lambda r: _prefer_direct_numeric(
            r, 'serum_creatinine_level', r.serum_creatinine_mg_dl),
    'serum_creatinine_level_units': _creatinine_unit,
    'serum_bilirubin_level_total':
        lambda r: _prefer_direct_zero_lab(
            r, 'serum_bilirubin_level_total', r.bilirubin_total_mg_dl),
    'serum_bilirubin_level_total_units':
        lambda r: r.serum_bilirubin_level_total_units
        if _usable_direct(r, 'serum_bilirubin_level_total') is not None else 'mg/dL',
    # PROMOP has no canonical direct-bilirubin column; if a host record carries
    # the CB-parity field directly, normalize it like the other zero-reading labs.
    'serum_bilirubin_level_direct':
        lambda r: _normalize_numeric_reading(
            getattr(r, 'serum_bilirubin_level_direct', None)),
    # cytogenic_markers — PROMOP renamed the column (`cytogenic` -> `cytogenetic`) and
    # owns its own canonical vocabulary, so translate to CB's codes on the way in
    # (#5483, W6). Without this the field reads None for every PROMOP patient and the
    # MCL high-risk criteria derived from it stay unknown.
    'cytogenic_markers':
        lambda r: _cytogenetic_markers(_cytogenetic_value(r)),
    # lactate_dehydrogenase_level_uln — MIPI reads the patient/lab-specific LDH upper
    # limit of normal and falls back to a fixed 250 when it is unset. PROMOP stores it
    # under its own name on the line CB is moving to; on the current pin the column is
    # absent and this reads None (the documented fallback), so the map takes effect with
    # the re-pin (#5483). `getattr`, not attribute access: the pin transition is exactly
    # when the column is missing.
    'lactate_dehydrogenase_level_uln':
        lambda r: _normalize_numeric_reading(
            getattr(r, 'ldh_upper_limit_normal', None)),
    # NOTE: PROMOP has no canonical direct-bilirubin source column. The self-named host field above
    # is only normalized when a record actually carries it; no total-bilirubin substitution is made.
}


#: §6 Group D (#4803): CB-derived matcher fields that PROMOP does NOT derive (no column, or a NULL
#: column) even on `dev`. Rather than re-implement CB's derivation formulas (MIPI scoring) and risk
#: divergence, the surface re-runs **CB's own** `PatientInfoAttributes` over itself — the derivations
#: read only input fields (age/ECOG/WBC/LDH/…), which the surface supplies (with the §6 Group U/R maps
#: applied), and none read the derived field itself, so there is no recursion. `progression` is not on
#: `PatientInfoAttributes` (CB computes it in `PatientInfo.save`) and is handled explicitly below.
#:
#: Hepatic and haematological adequacy are NOT derived since cb#5986: they are qualitative patient
#: answers stored on the PatientRecord (PROMOP #2957), read directly through `__getattr__`.
_DERIVED_VIA_ATTRIBUTES = frozenset({
    'mipi_risk', 'mipi_c_risk',
    # cb#5987 / cb#6083: derived from other answers; PROMOP carries no column
    # for either, so the surface must re-run CB's derivation when asked.
    'renal_adequacy_criteria', 'relapsed_or_refractory',
})

#: PROMOP's marker for an asserted line whose composition it cannot name (#1924).
#: The line is real — `therapy_lines_count` counts it — but its regimen is unknown, so the
#: matcher must see no therapy evidence rather than a therapy called "Unknown" (#5485).
#: Read literally, the sentinel compares against `therapies_required`, misses, and excludes
#: every trial that requires a regimen the patient may well have had.
_UNKNOWN_THERAPY_MARKERS = frozenset({'unknown'})

#: Columns that hold a line's name as a plain string (the `later_therapies` list holds them
#: as `therapy` keys instead — see `without_unknown_lines`).
_THERAPY_LINE_NAME_FIELDS = frozenset({
    'first_line_therapy', 'second_line_therapy', 'later_therapy',
})


def _is_unknown_therapy(value):
    return isinstance(value, str) and value.strip().casefold() in _UNKNOWN_THERAPY_MARKERS


def without_unknown_lines(rows):
    """`later_therapies` rows with the unknown-composition marker removed.

    `therapy_codes()` ignores a row whose `therapy` is None, so the line keeps its date and
    line number in the payload but contributes no regimen to the match.
    """
    if not isinstance(rows, list):
        return rows
    return [
        {**row, 'therapy': None}
        if isinstance(row, dict) and _is_unknown_therapy(row.get('therapy'))
        else row
        for row in rows
    ]


#: Concept ids PROMOP writes for "no concept" (the EXACT PROMOP adapter reads the same set).
_EMPTY_CONCEPT_IDS = (None, '', 0, '0')


def _line_identity(name, concept_id):
    """One line for the OMOP regimen match: its concept_id when PROMOP resolved one, else its name.

    An unknown-composition line is no evidence (#5485), even with a concept. A line with a name
    and no concept keeps the name: it still counts as a line, and `resolve_regimens` (which reads
    only digit strings under OMOP) gives it no regimen.
    """
    if _is_unknown_therapy(name):
        return None
    if concept_id not in _EMPTY_CONCEPT_IDS:
        return str(concept_id)
    return name or None


def _later_line_identities(record):
    """The 3L+ lines' identities, read from each of the `later_therapies` shapes PROMOP has stored.

    Current rows carry their own `concept_id` (an absent key and None both mean unresolved).
    Older rows carry none; their ids are in `later_therapy_ids` and line up by position only when
    the counts agree. When they do not, no id can be pinned to a row, but each is still a regimen
    the patient received: the ids are offered as a set beside every row's name. The oldest
    records have no list, only `later_therapy_ids`. A record with neither has only the flat
    `later_therapy` name. These are the shapes PROMOP's own reader handles
    (`omop_core/services/patient_matching.py`, `_iter_release_lines`); that reader needs each
    line's resolution, so it drops unaligned ids, while a regimen set does not need the line.
    """
    rows = [row for row in (getattr(record, 'later_therapies', None) or []) if isinstance(row, dict)]
    ids = list(getattr(record, 'later_therapy_ids', None) or [])
    if rows:
        if any('concept_id' in row for row in rows):
            concept_ids = [row.get('concept_id') for row in rows]
        elif len(ids) == len(rows):
            concept_ids = ids
        else:
            return ([str(cid) for cid in ids if cid not in _EMPTY_CONCEPT_IDS]
                    + [_line_identity(row.get('therapy'), None) for row in rows])
        return [_line_identity(row.get('therapy'), cid) for row, cid in zip(rows, concept_ids)]
    if ids:
        return [str(cid) for cid in ids if cid not in _EMPTY_CONCEPT_IDS]
    return [_line_identity(getattr(record, 'later_therapy', None), None)]


def condition_codes(patient_record):
    """The record's condition codes, or [] for a malformed non-list column.

    JSONB can hold a scalar or an object; that is not a list of criteria.
    Iterating it char-splits a string, turns an object into its keys, and raises
    on a number/boolean — all shapes the SQL array-only overlap ignores. The
    matcher must read the same "unanswered".
    """
    value = getattr(patient_record, 'preexisting_conditions', None)
    if not isinstance(value, (list, tuple)):
        return []
    return [str(code).strip() for code in value if str(code).strip()]


class PatientRecordSurface:
    #: Fields this surface NAMES but derives itself. A null derivation then means
    #: "unknown", not "the caller never supplied it" (#5483, via
    #: `explicitly_unknown`). Hepatic/haematological adequacy left this set in
    #: cb#5986: they are record columns now, so a null is the patient's Unknown
    #: answer, not a failed derivation.
    _provided_fields = frozenset()

    #: Class-level schema the matcher reads as `patient.__class__.<attr>`. It is the matcher's
    #: field vocabulary (every classified attribute, including the ones `PatientRecord` does not
    #: carry), so the host owns it: subclass this surface and set `_meta` / `DERIVED_FIELDS_IN_SAVE`
    #: from its `PatientInfo`. They cannot be constructor arguments because the matcher reads them
    #: off the class. `None` / `()` fail loudly in `hasattr`-style probes rather than passing a
    #: surface that silently loses its schema.
    _meta = None
    DERIVED_FIELDS_IN_SAVE = ()

    #: Fields whose PatientRecord storage type is incompatible with what the matcher expects from
    #: CB's schema, so the raw value would crash the matcher — return None ("unknown") until a real
    #: conversion is defined. `supportive_therapies` is CB `JSONField` (a list of therapy dicts the
    #: matcher iterates and `.get()`s) but PatientRecord `TextField` (a string) — handing the matcher
    #: the string makes it iterate characters and call `str.get`. This set is the seam where §6
    #: conversion-table rows (Text→structured, unit rescales) get implemented as the feed matures.
    _TYPE_INCOMPATIBLE_FIELDS = frozenset({'supportive_therapies'})

    def __init__(self, patient_record, geo_point=None, attributes_factory=None):
        object.__setattr__(self, '_record', patient_record)
        # Derived once per request by the host (the matcher reads `geo_point` for the hard
        # distance filter). Passing it in keeps the geocoding catalog — country/state lookups —
        # out of the package, and keeps this surface free of host model imports.
        object.__setattr__(self, '_geo_point', geo_point)
        # Defaults to this package's own engine: the copy the matcher already uses. A host may
        # inject its own during migration; the parity gate removes the injection.
        object.__setattr__(self, '_attributes_factory', attributes_factory)
        # `pre_existing_condition_categories` is NOT a plain value on CB PatientInfo — it is a related
        # manager the matcher reads via `.values_list('category__code', ...)` (patient_info_attributes
        # `get_value`). PatientRecord has no such manager, so a bare `__getattr__ -> None` would make
        # the matcher call `None.values_list(...)` and crash on every match. PROMOP already carries the
        # equivalent as the flat `preexisting_conditions` code list, so pre-seed the matcher's
        # request-scoped memo (`_pre_existing_condition_codes_cache`) with it — `get_value` then uses
        # the memo and never dereferences the absent manager. Empty on the current pin (the derivation
        # is a pending promop-ask, #525) → the matcher reads it as blank/unknown; real codes flow once
        # PROMOP derives `preexisting_conditions`. (This is the Option-B read path, #4747/#4803.)
        # `condition_codes` keeps a malformed (non-list) column unanswered instead of iterating it.
        object.__setattr__(self, '_pre_existing_condition_codes_cache',
                           condition_codes(patient_record))

    @property
    def pregnancy_answer(self):
        """The pregnancy/breastfeeding tri-state, or None when unanswered.

        promop#3055 moved the answer out of `preexisting_conditions` into its own
        column; a male record with no stored answer is the "not pregnant" default
        the matcher has always applied.
        """
        record = object.__getattribute__(self, '_record')
        value = getattr(record, 'no_pregnancy_or_lactation_status', None)
        if isinstance(value, bool):
            return value
        if getattr(record, 'gender', None) == 'M':
            return True
        return None

    @property
    def geo_point(self):
        return object.__getattribute__(self, '_geo_point')

    @property
    def last_treatment(self):
        """Confirmed end date of the latest completed therapy line (cb#5652).

        PROMOP derives this on the record; the surface validates it against
        the split line start/end dates when present, so a legacy fallback to a
        start date or an earlier line reads as Unknown. A record with no
        line-date evidence keeps its supplied value.
        """
        from exact_matching.patient_info.last_treatment import (
            parse_date,
            promop_confirmed_last_treatment,
        )
        record = object.__getattribute__(self, '_record')
        evidence, confirmed = promop_confirmed_last_treatment(record)
        if evidence:
            return confirmed
        return parse_date(getattr(record, 'last_treatment', None))

    def last_treatment_is_known(self):
        return self.last_treatment is not None

    @property
    def albumin_corrected_or_ionized_calcium(self):
        from exact_matching.patient_info.calcium import combined_calcium_values
        return combined_calcium_values(self)

    @property
    def no_pre_existing_conditions(self):
        """Recorded categories take precedence over a contradictory legacy flag (#5501).

        Both matcher implementations and ProfileReadProjection read this answer.
        Mask the stale "none" assertion, not the categories, without changing the
        persisted record. Empty categories still require an explicit True: absence
        of evidence never becomes a negative answer here.
        """
        if object.__getattribute__(self, '_pre_existing_condition_codes_cache'):
            return None
        return getattr(object.__getattribute__(self, '_record'),
                       'no_pre_existing_conditions', None)

    def _egfr_from_creatinine_pair(self):
        """CKD-EPI from this record's own creatinine pair, or None (#811).

        Reads the record columns directly, not `self.serum_creatinine_level`:
        that mapping substitutes the canonical mg/dL column when the pair is
        cleared, which would resurrect a stale answer after a deliberate clear.
        """
        from types import SimpleNamespace

        from exact_matching.patient_info.convertors.egfr_calculator import EgfrCalculator
        from exact_matching.patient_info.creatinine_units import (
            canonical_creatinine_unit,
        )

        record = object.__getattribute__(self, '_record')
        value = _normalize_numeric_reading(
            getattr(record, 'serum_creatinine_level', None))
        units_l = canonical_creatinine_unit(
            getattr(record, 'serum_creatinine_level_units', None))
        if value is None or units_l is None:
            # Only a unit the converter understands may compute. A missing or
            # unknown unit is not "mg/dL": `SimpleCToSiConvertor` returns the raw
            # number for '', and divides anything else by cf.
            return None
        return EgfrCalculator.call(SimpleNamespace(
            serum_creatinine_level=value,
            serum_creatinine_level_units=units_l,
            patient_age=self.patient_age,
            gender=self.gender,
        ))

    @property
    def estimated_glomerular_filtration_rate(self):
        """The stored eGFR answer first, then CKD-EPI from the creatinine pair.

        A valid stored answer — direct `estimated_glomerular_filtration_rate`
        before canonical `egfr_ml_min_173m2` — is the published value,
        including a stored 0 (a confirmed reading, #509/#811). Malformed stored
        values fall through to the next source. The creatinine pair is only
        the fallback when no stored answer is usable; it still feeds the
        conservative renal-adequacy screen, which takes the worse of the
        supplied and pair-derived values (`PatientInfoAttributes`). Both this
        surface and the PROMOP row builder use this precedence.
        """
        record = object.__getattribute__(self, '_record')
        for name in ('estimated_glomerular_filtration_rate', 'egfr_ml_min_173m2'):
            stored = _normalize_numeric_reading(getattr(record, name, None))
            if stored is not None:
                return stored
        return self._egfr_from_creatinine_pair()

    def _provenance_value(self, name):
        """The record's own value, for provenance checks — never re-derives.

        ``explicitly_unknown`` asks whether the surface named the field as null;
        calling ``getattr(self, name)`` here would re-enter the derivation that
        is asking, so it reads the record directly.
        """
        return getattr(object.__getattribute__(self, '_record'), name, None)

    @property
    def _confirmed_zero_readings(self):
        """Which blood-count zeros this record proves are answers (#786).

        The host-supplied marker, derived here instead of by a host: the surface
        was handed the PROMOP record, and that record carries exactly the
        evidence CB's `zero_is_confirmed_answer` accepts — a `user_edited_fields`
        edit or a populated source column. Without this, a host using the
        package's own surface (rather than setting the marker itself) would keep
        the pre-#5986 "a 0 is not entered" reading on this default path.
        """
        from exact_matching.patient_info.zero_readings import (
            record_confirmed_zero_readings,
        )

        return record_confirmed_zero_readings(
            object.__getattribute__(self, '_record'))

    @property
    def _unread_therapy_columns(self):
        """See `refractory_exposure`: supportive therapies are hidden from the matcher (cb#5684).

        The record holds them as text (`_TYPE_INCOMPATIBLE_FIELDS`), so a recorded one must
        not read as "no supportive therapy was given".
        """
        record = object.__getattribute__(self, '_record')
        return tuple(
            name for name in sorted(self._TYPE_INCOMPATIBLE_FIELDS)
            if str(getattr(record, name, None) or '').strip())

    def omop_regimen_identities(self):
        """The patient's therapy lines as the OMOP regimen match reads them (cb#5554).

        PROMOP names a line by its regimen name ("RVD") and keeps the resolved regimen concept
        beside it. Under ``EXACT_OMOP_THERAPY`` the matcher resolves regimens by concept_id, so
        `PatientInfoAttributes.get_user_therapies` takes the lines from here instead of from the
        name attributes. The attributes stay names because CB's patient views read them too.
        """
        record = object.__getattribute__(self, '_record')
        identities = [
            _line_identity(getattr(record, 'first_line_therapy', None),
                           getattr(record, 'first_line_therapy_id', None)),
            _line_identity(getattr(record, 'second_line_therapy', None),
                           getattr(record, 'second_line_therapy_id', None)),
            *_later_line_identities(record),
        ]
        return [identity for identity in identities if identity]

    def __getattr__(self, name):
        # Reached only for names not found on the wrapper/class (so not geo_point / _meta /
        # DERIVED_FIELDS_IN_SAVE / _record / _geo_point / memo caches). Delegate to the record.
        if name in PatientRecordSurface._TYPE_INCOMPATIBLE_FIELDS:
            return None  # raw PatientRecord type would crash the matcher — see the set's docstring
        record = object.__getattribute__(self, '_record')
        if name in _THERAPY_LINE_NAME_FIELDS:
            # Unknown composition is no evidence, not a regimen named "Unknown" (#5485).
            value = getattr(record, name, None)
            return None if _is_unknown_therapy(value) else value
        if name == 'later_therapies':
            return without_unknown_lines(getattr(record, name, None))
        if name in _FIELD_MAPS:
            # §6 conversion (each map embeds prefer-direct-else-convert + unit coherence).
            return _FIELD_MAPS[name](record)
        if name in _DERIVED_VIA_ATTRIBUTES:
            # Group D: re-run CB's own derivation over this surface (prefer a directly-populated value
            # if PROMOP ever adds one). These MIPI fields have no PatientRecord column → None →
            # compute. No recursion: the derivations read input fields, never the derived field itself.
            direct = getattr(record, name, None)
            return direct if direct is not None else getattr(self._attributes_service(), name)
        if name in CATEGORICAL_CODES:
            # PROMOP stores labels/titles; the matcher compares codes (#5553).
            return CATEGORICAL_CODES[name](getattr(record, name, None))
        if name == 'progression':
            # CB computes progression in PatientInfo.save (not attributes_service); PROMOP has the
            # column but leaves it NULL. Prefer a populated value, else replicate CB's save logic.
            # A populated value is PROMOP's display label; map the two codes EXACT knows (#5550).
            direct = getattr(record, 'progression', None)
            return progression_code(direct) if direct is not None else _derive_progression(self)
        try:
            return getattr(record, name)
        except AttributeError:
            # A field the matcher's vocabulary (CB PatientInfo) knows but PatientRecord does not
            # carry (a CB-only field) reads as None = "unknown" — the interim-unknown semantics the
            # matcher already handles for a blank field. A missing PRIVATE name (`_...`) re-raises,
            # so the matcher's `hasattr(patient, '_cache')` memo probes stay honest.
            if name.startswith('_'):
                raise
            return None

    def _attributes_service(self):
        # CB's derivation engine, run over THIS surface (its input reads resolve to the record + §6
        # maps). Memoized per request so MIPI/adequacy compute once. Built lazily via __dict__ (not
        # getattr) to avoid re-entering __getattr__.
        svc = self.__dict__.get('_attrs_svc')
        if svc is None:
            factory = object.__getattribute__(self, '_attributes_factory')
            if factory is None:
                from exact_matching.patient_info.patient_info_attributes import PatientInfoAttributes
                factory = PatientInfoAttributes
            svc = factory(self)
            object.__setattr__(self, '_attrs_svc', svc)
        return svc

    def __setattr__(self, name, value):
        # The matcher memoizes private caches on the patient object; keep them on this transient
        # wrapper rather than mutating the underlying PatientRecord.
        object.__setattr__(self, name, value)

    def __repr__(self):
        return f'<PatientRecordSurface person_id={getattr(self._record, "person_id", None)!r}>'
