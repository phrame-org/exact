import math

from glom import glom


#: The five supported disease titles -> their short codes. Single source of
#: truth for the matcher, PatientInfoAttributes and the trial-scoped disease
#: gate (ported from CB's disease_utils #4323/#6045).
DISEASE_TITLE_TO_CODE = {
    'multiple myeloma': 'MM',
    'follicular lymphoma': 'FL',
    'breast cancer': 'BC',
    'chronic lymphocytic leukemia': 'CLL',
    'mantle cell lymphoma': 'MCL',
}
DISEASE_TITLE_BY_CODE = {
    code: title for title, code in DISEASE_TITLE_TO_CODE.items()
}


def disease_code_for(disease_title) -> str | None:
    """Map a disease title to its short code, ignoring case/whitespace."""
    if not isinstance(disease_title, str):
        return None
    return DISEASE_TITLE_TO_CODE.get(disease_title.strip().lower())


def disease_attr_applies(attr_disease, patient_disease) -> bool:
    """True if a mapping entry's `disease` restriction includes the patient.

    `attr_disease` is the `disease` value from a `USER_TO_TRIAL_ATTRS_MAPPING`
    entry — a single disease code (str) or a collection of codes. Replaces
    the inline `disease_code in trial_attr_meta["disease"]` checks at the
    matcher, queryset, mapper, trial-detail, and explainer call sites (#43),
    which silently substring-match when `attr_disease` is a string
    (`'M' in 'MM'` is True), so adding a new disease code that's a
    substring of an existing one would have caused subtle cross-disease
    pollution.
    """
    if isinstance(attr_disease, (list, tuple, set)):
        return patient_disease in attr_disease
    return attr_disease == patient_disease


def glom_or_none(data, key):
    try:
        return glom(data, key)
    except KeyError:
        return None


def to_date(value):
    if not value:
        return None
    parts = value.split('-')
    if len(parts) == 2:
        parts.append('01')
        return '-'.join(parts)
    else:
        return value


def normalize_goodness_weights(benefit, patient_burden, risk, distance_penalty):
    """Clamp goodness-score weights to a safe, non-degenerate set.

    Weights come from query params, so negative values, an all-zero set, and
    non-finite floats (inf/nan via `float('inf')`) are all attacker-reachable.
    A zero sum divides the score by zero, and inf/nan propagate to a NaN score
    that raises when cast to IntegerField in Postgres — both 500 the search
    endpoint. Guard here: drop non-finite values, clamp negatives to 0, and if
    nothing positive remains fall back to equal weights (25/25/25/25).
    Returns the four weights as floats.
    """
    weights = []
    for w in (benefit, patient_burden, risk, distance_penalty):
        f = float(w)
        weights.append(max(0.0, f) if math.isfinite(f) else 0.0)
    if sum(weights) <= 0:
        weights = [25.0, 25.0, 25.0, 25.0]
    return tuple(weights)


def get_overlap(a, b):
    def list_of_str(values):
        return [str(x) for x in values]

    return list(set(list_of_str(a)) & set(list_of_str(b)))
