"""Overall treatment-refractory status derived from the per-line outcomes.

Ported from CancerBot (cancerbot#5650, cancerbot PR #6094), where it is the
single copy of the formula. Here ``normalize.py`` and ``PatientInfoAttributes``
call it; port CB changes to this module verbatim.

cancerbot#5650 (SME answer, 2026-11-05): MRD negativity is not a refractory outcome and
does not by itself establish a line's response; the conventional response is
needed before the overall classification can be determined (her example:
1L SD, 2L MRD), and unknown must never be read as not refractory. So any line
whose outcome is MRD makes the overall status unknown (None). Otherwise only SD
and PD count; the line counting itself is unchanged until the disease-specific
rules in cancerbot#5650 are decided.

Not covered here: a line whose outcome is missing (None or '') is skipped, as
before, so two lines with outcomes (CR, missing) still read notRefractory.
Without MRD, the status is unknown only when no line has an outcome. Outcomes are compared as
codes; a stored display label (e.g. "Stable Disease (SD)") is not recognised.
"""

REFRACTORY_OUTCOMES = frozenset({'SD', 'PD'})

# Outcomes that record no conventional response for the line; any of them
# leaves the overall status undetermined.
NO_RESPONSE_OUTCOMES = frozenset({'MRD'})

REFRACTORY_STATUS_LEVELS = (
    'notRefractory',        # "Not Refractory (progression halted)"
    'primaryRefractory',    # "Primary Refractory"
    'secondaryRefractory',  # "Secondary Refractory"
    'multiRefractory',      # "Multi-Refractory"
)


def compute_treatment_refractory_status(prior_therapy, first_line_outcome, second_line_outcome, later_outcome):
    if prior_therapy == 'None':
        return 'notRefractory'

    outcomes = [
        outcome
        for outcome in (first_line_outcome, second_line_outcome, later_outcome)
        # The API accepts '' for a cleared outcome; treat it like a missing one.
        if outcome not in (None, '')
    ]
    if not outcomes or any(outcome in NO_RESPONSE_OUTCOMES for outcome in outcomes):
        return None

    level = sum(1 for outcome in outcomes if outcome in REFRACTORY_OUTCOMES)
    return REFRACTORY_STATUS_LEVELS[level]


def treatment_refractory_status_for(patient_info):
    return compute_treatment_refractory_status(
        patient_info.prior_therapy,
        patient_info.first_line_outcome,
        patient_info.second_line_outcome,
        patient_info.later_outcome,
    )
