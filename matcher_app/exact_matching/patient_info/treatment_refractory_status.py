"""Overall treatment-refractory status derived from the per-line outcomes.

Ported from CancerBot (cancerbot#5650, cancerbot PRs #6094 and #6153), where it
is the single copy of the formula. Here ``normalize.py`` and
``PatientInfoAttributes`` call it; port CB changes to this module verbatim.

cancerbot#5650 (SME answer, 2026-11-05): MRD negativity is not a refractory outcome and
does not by itself establish a line's response; the conventional response is
needed before the overall classification can be determined (her example:
1L SD, 2L MRD), and unknown must never be read as not refractory. So any line
whose outcome is MRD makes the overall status unknown (None).

cancerbot#6151 (SME 2026-12-03 point 2): MRD moves out of the treatment-response
dropdown into a separate per-line attribute. Its polarity (negative/positive)
does not participate in refractory classification; a recorded MRD status only
counts as evidence that its line was received, so the line still needs a
conventional response before the overall status is known. Legacy rows may still
hold the retired MRD outcome code or its old display label until the data
migration / cleanup runs; both keep reading as "no conventional response"
(Unknown).

cancerbot#5650 (SME, 2026-12-08, the "Proposed" column of
https://github.com/cancerbot-org/cancerbot/issues/5650#issuecomment-7526674455):
a line the patient received whose outcome is not entered also makes the overall
status unknown -- "1L CR, 2L outcome not entered" and "1L PD, 2L outcome not
entered" are both unknown, not notRefractory / primaryRefractory. A line counts
as received when ``prior_therapy`` declares at least that many lines, when the
line itself records anything (therapy, date or outcome), or when a later line
is received (lines are sequential). An explicit "no prior
therapy" (``prior_therapy == 'None'``) stays notRefractory: the SME confirmed
that a treatment-naive patient must not match a trial requiring refractory
disease.

Otherwise only SD and PD count, and the line counting itself is unchanged until
the disease-specific rules in cancerbot#5650 are decided. Outcomes are compared as codes;
a stored display label (e.g. "Stable Disease (SD)") is not recognised (cancerbot#6091).

cancerbot#6152 (cancerbot#5684 point 8, SME 2026-12-03): Multi-Refractory describes
a different aspect of the disease (refractoriness to multiple drugs/classes, a
separate attribute family) and is not a mutually exclusive value of the overall
status. The line-count mapping is otherwise unchanged: one refractory line is
Primary, two or more is Secondary; three or more stays Secondary rather than
moving to the removed Multi-Refractory value.

cancerbot#6150: Minimal Response (MR) is a response, not a refractory outcome.
It stays out of ``REFRACTORY_OUTCOMES`` and out of ``NO_RESPONSE_OUTCOMES``;
under the current counting it is a non-refractory conventional response, and
the #5650 per-line rules decide its final role.
"""

from exact_matching.patient_info.therapy_line_fields import THERAPY_LINES
from exact_matching.patient_info.therapy_rows import normalize_therapy_rows

REFRACTORY_OUTCOMES = frozenset({'SD', 'PD'})

#: Retired MRD outcome spellings still found in legacy rows. They record no
#: conventional response for the line; any of them leaves the overall status
#: undetermined. New answers live in the per-line ``*_mrd_status`` fields.
LEGACY_MRD_OUTCOMES = frozenset({
    'MRD',
    'Minimal Residual Disease (MRD) Negativity',
})

# Outcomes that record no conventional response for the line; any of them
# leaves the overall status undetermined.
NO_RESPONSE_OUTCOMES = LEGACY_MRD_OUTCOMES

REFRACTORY_STATUS_LEVELS = (
    'notRefractory',        # "Not Refractory (progression halted)"
    'primaryRefractory',    # "Primary Refractory"
    'secondaryRefractory',  # "Secondary Refractory"
)

#: The stored "not refractory" spellings. The stage/level is a closed domain but
#: legacy rows still carry the display labels, so both forms answer the same.
#: Ported from CancerBot (cb#6083).
NOT_REFRACTORY_STATUSES = frozenset({
    'notRefractory',
    'Not Refractory (progression halted)',
})


def is_refractory_status(status) -> bool:
    """Whether an answered refractory status means refractory disease.

    The refractory matcher has always read every answered value other than the
    "not refractory" spellings as refractory. Keep that rule in one place so
    the derived combined criterion cannot drift from the narrower verdict.
    Ported from CancerBot (cb#6083).
    """
    text = str(status or '').strip()
    return bool(text) and text not in NOT_REFRACTORY_STATUSES

#: Lines a ``prior_therapy`` answer declares; 'More than two lines of therapy'
#: means the "later" line slot was used too.
DECLARED_LINE_COUNTS = {
    'One line': 1,
    'Two lines': 2,
    'More than two lines of therapy': 3,
}


def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def compute_treatment_refractory_status(prior_therapy, first_line_outcome, second_line_outcome, later_outcome,
                                        *, lines_recorded):
    """The overall status from the three line slots (first, second, later).

    ``lines_recorded`` says, per slot, whether the line records a therapy or a
    date. It is keyword-only and required so that no caller can silently fall
    back to reading only the outcomes.
    """
    if prior_therapy == 'None':
        return 'notRefractory'

    outcomes = (first_line_outcome, second_line_outcome, later_outcome)
    declared = DECLARED_LINE_COUNTS.get(prior_therapy, 0)
    evidenced = [
        index < declared or bool(recorded) or not _is_blank(outcome)
        for index, (outcome, recorded) in enumerate(zip(outcomes, lines_recorded, strict=True))
    ]
    # Lines are sequential: a received later line means every earlier one was
    # received too, whether or not anything was recorded for it.
    last = max((index for index, flag in enumerate(evidenced) if flag), default=-1)
    received = [index <= last for index in range(len(outcomes))]
    if not any(received):
        return None
    if any(line_received and _is_blank(outcome) for line_received, outcome in zip(received, outcomes)):
        # A received line with no outcome: its response, and so the overall
        # classification, is unknown.
        return None
    recorded_outcomes = [outcome for outcome in outcomes if not _is_blank(outcome)]
    if any(outcome in NO_RESPONSE_OUTCOMES for outcome in recorded_outcomes):
        return None

    level = sum(1 for outcome in recorded_outcomes if outcome in REFRACTORY_OUTCOMES)
    # cancerbot#6152: three or more refractory lines stays Secondary (no
    # Multi-Refractory level); the count-to-level mapping below Secondary is
    # unchanged.
    return REFRACTORY_STATUS_LEVELS[min(level, len(REFRACTORY_STATUS_LEVELS) - 1)]


def lines_recorded_for(patient_info):
    """Whether each line slot records a therapy, a date or an MRD status.

    Outcomes are still read separately by the formula. ``*_mrd_status`` is
    only line-received evidence: it never decides refractory status by itself,
    but clearing a legacy MRD outcome in the migration must not erase the fact
    that the line existed.
    """
    return (
        not _is_blank(patient_info.first_line_therapy)
        or patient_info.first_line_date is not None
        or not _is_blank(getattr(patient_info, 'first_line_mrd_status', None)),
        not _is_blank(patient_info.second_line_therapy)
        or patient_info.second_line_date is not None
        or not _is_blank(getattr(patient_info, 'second_line_mrd_status', None)),
        (
            not _is_blank(patient_info.later_therapy)
            or bool(normalize_therapy_rows(patient_info.later_therapies))
            or patient_info.later_date is not None
            or not _is_blank(getattr(patient_info, 'later_mrd_status', None))
        ),
    )


def lines_in_use(patient_info):
    """The line slots that record anything, the old outcome included (cb#5684)."""
    return [
        line for line, recorded in zip(THERAPY_LINES, lines_recorded_for(patient_info), strict=True)
        if recorded or not _is_blank(getattr(patient_info, f'{line}_outcome', None))
    ]


def treatment_refractory_status_for(patient_info):
    return compute_treatment_refractory_status(
        patient_info.prior_therapy,
        patient_info.first_line_outcome,
        patient_info.second_line_outcome,
        patient_info.later_outcome,
        lines_recorded=lines_recorded_for(patient_info),
    )
