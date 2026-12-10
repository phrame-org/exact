"""ExactMatcher — the EXACT-published implementation of CB's MatcherBackend (E1.4).

CB installs the ``exact_matching`` package and flips
``MATCHER_BACKEND = "exact_matching.backend.ExactMatcher"`` (A2). This class
implements the same interface as CB's ``trials.matching.local.LocalMatcher``, but
its filter/scoring logic is the package's own ``TrialQuerySet`` (extracted in
E1.1–E1.3), so CB and EXACT run one matching codebase instead of two drifting
copies.

Host-agnostic by contract — it never imports CB (no circular dep):
- ``patient`` / ``prefs`` are consumed **duck-typed** (CB passes its
  ``ResolvedPatient`` / ``StudyPrefs``; EXACT tests pass equivalents).
- ``trials`` is whatever the host's ``Trial`` manager produces; both hosts use
  this package's ``TrialQuerySet``, so ``filtered_trials`` / ``with_*_optimized``
  resolve identically.

Scoring seam (decision B): the package's ``with_goodness_score_optimized`` is
**userless** — it takes four explicit weight floats, not a ``UserProfile`` (EXACT
has no User model). So the goodness weights are read as explicit fields off
``prefs`` (``benefit_weight`` etc.); the host resolves them from its own profile
BEFORE calling. Missing fields default to 25.0 each = equal weighting, matching
the queryset's own defaults, so a host that hasn't populated them yet still gets
a well-defined (uniform) score rather than a crash.
"""
from __future__ import annotations
import inspect

from django.conf import settings
from django.db.models import QuerySet

from exact_matching import __version__


def _has_qualitative_answers(patient_info):
    """Whether the host's schema stores the answers (cb#5986), not lab verdicts.

    Pre-0460 CB models keep `BooleanField(default=False)` for these names, so a
    counts-only fallback must not read that lab verdict as an answered No.
    """
    try:
        field = patient_info.__class__._meta.get_field('hepatic_adequacy_status')
    except Exception:
        return False
    return getattr(field, 'default', object()) is None


def _accepts_patient_info(method):
    """Whether a host's `Trial.attrs_to_fill_in` takes the cb#6025 argument."""
    try:
        parameters = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        parameter.name == 'patient_info'
        or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )

#: goodness-score weight fields read off `prefs`, in the queryset's positional order.
_WEIGHT_FIELDS = (
    "benefit_weight",
    "patient_burden_weight",
    "risk_weight",
    "distance_penalty_weight",
)


class ExactMatcher:
    version = f"exact-{__version__}"

    def __init__(self, *, evaluation=None):
        # Optional host-internal per-request session. No client payload or global
        # flag can create authenticated evidence here; #662 owns that boundary.
        self._evaluation = evaluation

    def _require_patient_binding(self, patient):
        if self._evaluation is not None and not self._evaluation.is_bound_to(patient.as_patient_info()):
            from exact_matching.contracts import ContractError
            raise ContractError('request_patient_binding')

    def search(self, trials: QuerySet, patient, prefs) -> QuerySet:
        pi = patient.as_patient_info()
        self._require_patient_binding(patient)
        if self._evaluation is not None:
            pi = self._evaluation.patient_info
        geo_point = pi.geo_point if self._evaluation is not None else patient.geo_point
        select = trials.candidate_trials if self._evaluation is not None else trials.filtered_trials
        qs, _traces = select(
            search_options=prefs.query_params,
            study_info=prefs.study_info,
            patient_info=pi,
            add_traces=getattr(settings, "ADD_SEARCH_TRIALS_TRACES", False),
            search_type=prefs.search_type,
        )
        if "distance" not in qs.query.annotations:
            qs = qs.with_distance_optimized(
                geo_point,
                recruitment_status=prefs.recruitment_status,
            )
        weights = {f: getattr(prefs, f, 25.0) for f in _WEIGHT_FIELDS}
        qs = qs.with_goodness_score_optimized(
            **weights,
            geo_point=geo_point,
            recruitment_status=prefs.recruitment_status,
        )
        if self._evaluation is not None:
            from exact_matching.request_evaluation import EvaluatedTrials
            finalized = EvaluatedTrials(qs, self._evaluation, search_type=prefs.search_type)
            return finalized.ordered(lambda trial: self._evaluation.result_for(trial.pk).score, reverse=True)
        return qs

    # --- per-trial explain: documented contract, NOT view-wired yet (P0 follow-up). ---
    # Host-signature convergence (same bucket as decision B): the package is
    # userless, so match_status calls Trial.matching_type with patient_info by
    # KEYWORD. That is exact for EXACT's `matching_type(self, patient_info)`. CB's
    # current signature is `matching_type(user, patient_info=...)` with a required
    # `user`, so THIS CALL WILL NOT WORK IN CB until CB converges it (drop/default
    # `user`) — the CB companion, tracked with the StudyPrefs-weights change. The
    # keyword form is deliberate: in CB it fails loudly on the missing `user`
    # rather than silently binding patient_info into `user`. Nothing routes here
    # today, so there is no live break. high_risk_breakdown runs the package's own
    # matcher, so it is host-uniform already.
    def match_status(self, trial, patient):
        if self._evaluation is not None:
            self._require_patient_binding(patient)
            return self._evaluation.evaluate([trial])[0].status
        return trial.matching_type(patient_info=patient.as_patient_info())

    def attrs_to_fill_in(self, trial, patient, counts: dict):
        if self._evaluation is not None:
            self._require_patient_binding(patient)
            result = self._evaluation.evaluate([trial])[0]
            # The result records the actionable set against the evaluation's
            # patient snapshot, so an answer cleared on the live source after
            # evaluation cannot re-open the question.
            return list(result.missing_attributes)
        # CB's Trial.attrs_to_fill_in grew the optional patient_info in cb#6025
        # (an answered qualitative adequacy No is not a fill-in). CB `dev` has
        # it; CB `promop` (and any host older than cb#6025) still takes counts
        # only, so pass the patient only when the signature accepts it.
        patient_info = patient.as_patient_info() if patient is not None else None
        # cb#6155: an investigator-assessed attribute is never a fill-in. A host
        # older than cb#6155 would still offer it, so drop it here on both paths.
        from exact_matching.patient_info.configs import USER_TO_TRIAL_ATTRS_MAPPING
        counts = {name: value for name, value in counts.items()
                  if not USER_TO_TRIAL_ATTRS_MAPPING.get(name, {}).get('investigator_assessed')}
        if _accepts_patient_info(trial.attrs_to_fill_in):
            return trial.attrs_to_fill_in(counts, patient_info=patient_info)
        # A counts-only host cannot see the answer, so drop the keys whose
        # qualitative answer is already No (cb#5986); Unknown stays a question.
        if patient_info is not None and _has_qualitative_answers(patient_info):
            from exact_matching.user_to_trial_attrs_mapper import answered_false_is_not_missing
            keep = set(answered_false_is_not_missing(list(counts), patient_info))
            counts = {name: value for name, value in counts.items() if name in keep}
        return trial.attrs_to_fill_in(counts)

    def high_risk_breakdown(self, trial, patient):
        if self._evaluation is not None:
            self._require_patient_binding(patient)
            self._evaluation.evaluate([trial])
            return self._evaluation.high_risk_breakdown(trial.pk)
        from exact_matching.matcher import UserToTrialAttrMatcher
        return UserToTrialAttrMatcher(
            trial, patient.as_patient_info()
        ).high_risk_mcl_criteria_breakdown()
