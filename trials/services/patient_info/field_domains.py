"""Closed value domains for PatientInfo fields, declared once.

Ported from CancerBot ``trials/services/patient_info/field_domains.py`` for the
steady-state deltas. Deliberately dependency-free so anything can import it.
"""

#: cancerbot#6151: MRD negativity/positivity moved out of the per-line treatment
#: response enum into its own per-line attribute. The value is the observed
#: MRD status, not a conventional treatment response; empty/NULL = Unknown.
MRD_STATUS = {
    'negative': 'Negative',
    'positive': 'Positive',
}

MRD_STATUS_FIELDS = (
    'first_line_mrd_status',
    'second_line_mrd_status',
    'later_mrd_status',
)

#: field -> {code: label}. Keep the table shape of CB's FIELD_LABELS so the
#: per-line fields share one declaration here too.
FIELD_LABELS = {
    **{field: MRD_STATUS for field in MRD_STATUS_FIELDS},
}

#: PROMOP stores display labels on some rows; accept those at the adapter
#: boundary and map them to the closed-domain codes. Anything else is Unknown.
_MRD_STATUS_CODES = {
    code.casefold(): code for code in MRD_STATUS
} | {
    label.casefold(): code for code, label in MRD_STATUS.items()
}


def mrd_status_code(value) -> str | None:
    if not isinstance(value, str):
        return None
    key = value.strip().casefold()
    if not key:
        return None
    return _MRD_STATUS_CODES.get(key)


def choices_for(field: str, unknown_label: str = 'Unknown') -> list[tuple[str, str]]:
    """Django/DRF choices for `field`, including the empty "unanswered" option."""
    return [('', unknown_label)] + list(FIELD_LABELS[field].items())
