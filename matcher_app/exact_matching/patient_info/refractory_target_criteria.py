"""What a trial requires about refractoriness to drugs and drug classes (cb#5684).

Ported from CancerBot `trials/services/patient_info/refractory_target_criteria.py`.

A trial has five lists of ``REFRACTORY_TARGETS`` codes. Each is a separate
requirement (AND between lists), for multiple myeloma only:

====================================== ====== =====================================
trial column                           joined a code is met when the patient is
====================================== ====== =====================================
``refractory_to_required_all``         AND    refractory to it
``refractory_to_required_any``         OR     refractory to it
``refractory_to_excluded``             AND    not refractory to it, or never had it
``not_refractory_to_any``              OR     not refractory to it, or never had it
``demonstrated_non_refractory_required`` AND  not refractory to it although exposed
====================================== ====== =====================================

Every code has one three-valued answer: True, False or None (Unknown). It is read
from the patient's direct answer and, where that is missing or not enough, from
``refractory_target_exposure``. A direct "refractory" wins over a history that does
not name the drug. Nothing is inferred between a drug and its class.
"""
from collections.abc import Callable
from dataclasses import dataclass

from exact_matching.patient_info.refractory_exposure import (
    CONFLICTS_MARKER, EXPOSED, NEVER_EXPOSED, NO_PRIOR_THERAPY, UNREAD_COLUMNS_MARKER,
    no_prior_therapy_conflicts, refractory_target_exposure,
)
from exact_matching.patient_info.refractory_targets import REFRACTORY_TARGETS
from exact_matching.patient_info.therapy_line_fields import LINE_THERAPY_FIELDS, THERAPY_LINES
from exact_matching.patient_info.treatment_refractory_status import (
    DECLARED_LINE_COUNTS, lines_in_use,
)

#: Shown as the patient's value when the row is decided and no listed code applies.
#: It is never a trial value.
NO_TARGET = 'none'

#: Every answer ``refractory_target_exposure`` reads: the key of its memo.
EXPOSURE_SOURCES = (
    'prior_therapy', 'therapy_lines_count', 'stem_cell_transplant_history',
    'supportive_therapies', 'supportive_therapy_date', 'therapy_component_ids',
    *(field for fields in LINE_THERAPY_FIELDS.values() for field in fields),
    *(f'{line}_{name}' for line in THERAPY_LINES for name in ('date', 'outcome', 'mrd_status')),
    # What the host says about the record: see ``refractory_exposure``.
    UNREAD_COLUMNS_MARKER, CONFLICTS_MARKER, '_promop_line_dates', 'therapy_history_complete',
)

_TARGETS = {target.code: target for target in REFRACTORY_TARGETS}


def _exposure(patient_info):
    """``refractory_target_exposure``, once per state of the record.

    It queries the vocabulary, and a search reads it for every trial with the same
    patient. The key is the answers themselves: a request may save and read again.
    """
    key = repr([getattr(patient_info, field, None) for field in EXPOSURE_SOURCES])
    cached = getattr(patient_info, '_refractory_exposure_cache', None)
    if cached is None or cached[0] != key:
        cached = (key, refractory_target_exposure(patient_info))
        patient_info._refractory_exposure_cache = cached
    return cached[1]


def _refractory(patient_info, target, exposure):
    answer = getattr(patient_info, target.patient_field)
    if answer is None and exposure[target.code] == NEVER_EXPOSED:
        return False
    return answer


def _not_refractory(patient_info, target, exposure):
    refractory = _refractory(patient_info, target, exposure)
    return None if refractory is None else not refractory


def _demonstrated_non_refractory(patient_info, target, exposure):
    answer = getattr(patient_info, target.patient_field)
    if answer is True:
        return False
    if exposure[target.code] == NEVER_EXPOSED:
        return False
    return True if answer is False and exposure[target.code] == EXPOSED else None


@dataclass(frozen=True)
class TargetList:
    """One of the five lists: its trial column and how a code of it is answered."""
    trial_field: str
    #: The ``PatientInfo`` property that shows the patient's side of the row.
    patient_field: str
    #: Whether every code must be met, or any one is enough.
    every: bool
    answer: Callable
    #: Whether the row shows the listed codes the patient fails (an exclusion) or meets.
    shows_failed: bool = False

    def answers(self, patient_info) -> dict[str, bool | None]:
        exposure = _exposure(patient_info)
        return {
            code: self.answer(patient_info, target, exposure) for code, target in _TARGETS.items()}

    def listed(self, patient_info, values) -> dict[str, bool | None]:
        """The answer to each code of a trial's list. An unknown code is Unknown."""
        if not values:
            return {}
        exposure = _exposure(patient_info)
        return {
            str(code): self.answer(patient_info, _TARGETS[code], exposure)
            if isinstance(code, str) and code in _TARGETS else None
            for code in values
        }

    def verdict(self, patient_info, values) -> bool | None:
        """Whether the list is met; None while that is open. An empty list is met."""
        answers = list(self.listed(patient_info, values).values())
        if not answers:
            return True
        if (False if self.every else True) in answers:
            return not self.every
        return None if None in answers else self.every


TARGET_LISTS = (
    TargetList('refractory_to_required_all', 'refractory_targets_all', True, _refractory),
    TargetList('refractory_to_required_any', 'refractory_targets_any', False, _refractory),
    TargetList(
        'refractory_to_excluded', 'refractory_targets_excluded', True, _not_refractory,
        shows_failed=True),
    TargetList('not_refractory_to_any', 'non_refractory_targets_any', False, _not_refractory),
    TargetList(
        'demonstrated_non_refractory_required', 'demonstrated_non_refractory_targets', True,
        _demonstrated_non_refractory),
)

TARGET_LIST_BY_PATIENT_FIELD = {target_list.patient_field: target_list for target_list in TARGET_LISTS}

TARGET_LIST_TRIAL_FIELDS = tuple(target_list.trial_field for target_list in TARGET_LISTS)


def target_list_value(target_list, patient_info, values) -> str:
    """The patient's side of a trial's row: the listed codes that apply, or ``none``.

    Empty while the row is undecided, so that a partial answer cannot pass for the
    answer to the whole list.
    """
    if not values or target_list.verdict(patient_info, values) is None:
        return ''
    wanted = not target_list.shows_failed
    answers = target_list.listed(patient_info, values)
    return ','.join(code for code, answer in answers.items() if answer is wanted) or NO_TARGET


def _therapy_sources(patient_info) -> list[str]:
    """The answers that tell which drugs were given, for the lines the patient had."""
    count = DECLARED_LINE_COUNTS.get(patient_info.prior_therapy, 0)
    lines = {*THERAPY_LINES[:count], *lines_in_use(patient_info)}
    return ['prior_therapy', *(
        _line_therapy_field(patient_info, line) for line in THERAPY_LINES if line in lines)]


def _line_therapy_field(patient_info, line):
    """The column with the line's therapy: the later line has two, forms edit the scalar."""
    list_field, *scalar_field = LINE_THERAPY_FIELDS[line]
    if scalar_field and (
            getattr(patient_info, scalar_field[0]) or not getattr(patient_info, list_field)):
        return scalar_field[0]
    return list_field


def _open_targets(target_list, patient_info, values) -> list:
    """The listed targets without an answer."""
    listed = target_list.listed(patient_info, values)
    return [target for code, target in _TARGETS.items() if code in listed and listed[code] is None]


def _conflicting_sources(patient_info) -> list[str]:
    """The answers that do not agree with "no prior therapy", and that answer itself.

    The answers about each drug are cleared with "no prior therapy", so only the
    history can settle such a record.
    """
    return list(dict.fromkeys(
        _therapy_sources(patient_info) + no_prior_therapy_conflicts(patient_info)))


def target_list_sources(target_list, patient_info, values) -> list[str]:
    """The answers a trial's row is read from, to show and edit."""
    if patient_info.prior_therapy == NO_PRIOR_THERAPY:
        # Nothing to answer, unless the rest of the history says otherwise.
        is_open = _open_targets(target_list, patient_info, values)
        return _conflicting_sources(patient_info) if is_open else []
    listed = [target for code, target in _TARGETS.items() if code in (values or [])]
    sources = [target.patient_field for target in listed]
    if target_list.answer is _demonstrated_non_refractory and listed:
        sources += _therapy_sources(patient_info)
        if patient_info.supportive_therapies:
            # Maintenance counts as having received the drug.
            sources.append('supportive_therapies')
    return sources


def target_list_missing_sources(target_list, patient_info, values) -> list[str]:
    """What to ask so that a trial's list can be decided; empty when nothing helps.

    A direct answer decides a code, except that "not refractory" shows nothing about
    a drug the history does not name: then the therapies are asked for if one is blank.
    """
    if target_list.verdict(patient_info, values) is not None:
        return []
    open_targets = _open_targets(target_list, patient_info, values)
    if open_targets and patient_info.prior_therapy == NO_PRIOR_THERAPY:
        return _conflicting_sources(patient_info)
    missing = [
        target.patient_field for target in open_targets
        if getattr(patient_info, target.patient_field) is None]
    if len(missing) < len(open_targets):
        missing += [
            field for field in _therapy_sources(patient_info)
            if getattr(patient_info, field) in (None, '', [])]
    return missing


def listed_targets(trial) -> list:
    """The targets a trial names in any of its lists, in the fixed order."""
    codes = {
        code for field in TARGET_LIST_TRIAL_FIELDS
        for code in getattr(trial, field, None) or [] if isinstance(code, str)}
    return [target for code, target in _TARGETS.items() if code in codes]


def target_answer_text(patient_info, target) -> str | None:
    """The patient's answer about one target in words; None when it is not known."""
    answer = getattr(patient_info, target.patient_field)
    if answer is True:
        return f'{target.label}: refractory'
    exposure = _exposure(patient_info)[target.code]
    if exposure == NEVER_EXPOSED:
        return f'{target.label}: never received'
    if answer is None:
        return None
    return f'{target.label}: not refractory' + (', received' if exposure == EXPOSED else '')
