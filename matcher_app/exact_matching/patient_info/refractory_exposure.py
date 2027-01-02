"""Whether a patient ever received each refractory target (cb#5684).

Ported from CancerBot `trials/services/patient_info/refractory_exposure.py`. What differs
is how the record reaches the code; the rules below are CB's:

- under OMOP therapy a recorded therapy is a concept_id and is translated to its
  vocabulary code first (``_vocabulary_codes``);
- a host that could not read a therapy column in full names it in
  ``_unread_therapy_columns``; ``prior_therapy`` there means that the declared count is not
  the whole history. A host that clears a history answered with "no prior therapy" keeps
  what contradicted that answer in ``_no_prior_therapy_conflicts``. Both keep the history
  open;
- PROMOP is the source of truth about the patient. Its lines are complete only once
  ``therapy_history_complete`` says so, and every drug in ``therapy_component_ids`` was
  received. What PROMOP sends is not checked for gaps here: a wrong list is fixed there.

"Not refractory to X" criteria treat a patient who never received X differently
from one whose exposure is not known. One invariant holds everywhere:
``NEVER_EXPOSED`` must be proven, and anything not positively understood gives
``UNKNOWN``.

- ``EXPOSED``: a target drug is named by, or is a component of, any recorded
  therapy, supportive therapies included. Positive evidence always counts.
- ``NEVER_EXPOSED``: no such evidence, and the history is closed. It is closed when
  (a) the recorded lines match the declared count, no slot beyond it records
  anything and the list is not unconfirmed; (b) every line regimen is a vocabulary
  therapy whose components are all known, and is not an unspecific option;
  (c) every supportive therapy is myeloma maintenance without an unclassified
  component, or on the explicit harmless list, and a supportive date has a
  therapy beside it; (d) the transplant history does not contradict "no prior
  therapy".
- ``UNKNOWN``: anything else.

``derive_component_and_type_values()`` cannot answer this: it silently drops a
regimen the vocabulary does not know, returns one set for the whole history, and
mixes supportive therapies in.

Class exposure follows from the drugs in ``REFRACTORY_DRUGS``, not from the
vocabulary's class links: those also file non-IMiD drugs (blinatumomab,
hyperfractionated cyclophosphamide) under IMiDs. A drug outside
``REFRACTORY_DRUGS`` with such a link only keeps that class and its drugs from
being ruled out.

"More than two lines" declares no number, so it needs the host's line count
(``_line_total``), which only PROMOP sends. Without it a drug such a patient does not
name is ``UNKNOWN``, and the direct question about it
decides a trial's criterion (``refractory_target_criteria.py``).
"""
import re
from dataclasses import dataclass

from exact_matching.patient_info.refractory_targets import (
    REFRACTORY_CLASSES, REFRACTORY_DRUGS, REFRACTORY_TARGETS,
)
from exact_matching.patient_info.sct_history import sct_history_answers
from exact_matching.patient_info.therapy_line_fields import THERAPY_LINES
from exact_matching.patient_info.therapy_rows import normalize_therapy_row, normalize_therapy_rows
from exact_matching.patient_info.treatment_refractory_status import (
    DECLARED_LINE_COUNTS, lines_in_use,
)
from exact_matching.therapy_history import history_is_complete
from exact_matching.therapy_match_profile import omop_therapy_enabled

EXPOSED = 'exposed'
NEVER_EXPOSED = 'never_exposed'
UNKNOWN = 'unknown'

NO_PRIOR_THERAPY = 'None'

#: The columns that name one therapy of a line.
LINE_NAME_FIELDS = ('first_line_therapy', 'second_line_therapy', 'later_therapy')

#: Set by a host: therapy columns whose stored value it could not hand over in full, and
#: ``prior_therapy`` when the declared count is not the whole history.
UNREAD_COLUMNS_MARKER = '_unread_therapy_columns'
#: Set by a host: see ``no_prior_therapy_conflicts``.
CONFLICTS_MARKER = '_no_prior_therapy_conflicts'

_DRUG_BY_VOCABULARY_CODE = {
    vocabulary_code: drug
    for drug in REFRACTORY_DRUGS
    for vocabulary_code in drug.vocabulary_codes
}
#: The RxNorm ingredient of each drug. Kept here and not read from
#: ``TherapyComponent.omop_concept_id``, which is empty until a manual command fills it.
DRUG_BY_INGREDIENT_ID = {
    19026972: 'lenalidomide',
    43014237: 'pomalidomide',
    19137042: 'thalidomide',
    1336825: 'bortezomib',
    42873638: 'carfilzomib',
    35606214: 'ixazomib',
    35605744: 'daratumumab',
    37498969: 'isatuximab',
}
_CLASS_BY_VOCABULARY_CODE = {
    vocabulary_code: target.code
    for target in REFRACTORY_CLASSES
    for vocabulary_code in target.vocabulary_codes
}

#: Maintenance is stored among the supportive therapies but is active myeloma
#: treatment. Bortezomib has two spellings: the loader's and production's.
MAINTENANCE_DRUG_CODES = {
    'lenalidomide_maintenance': 'lenalidomide',
    'bortezomib_maintenance': 'bortezomib',
    'bortezomib_(velcade)_maintenance': 'bortezomib',
    'ixazomib_maintenance': 'ixazomib',
}

#: Line options that do not say which drugs were given. Their components (if any)
#: are placeholders or only part of the regimen, so they prove what they name and
#: rule nothing out. Transplants are listed because they follow an induction
#: regimen that the option does not name. ``ixazomib`` and ``selinexor`` are
#: described by the vocabulary as parts of a combination and, unlike the other
#: single drugs, are not titled "Monotherapy".
UNSPECIFIC_THERAPY_CODES = frozenset({
    'agsct',
    'asct',
    'asct_hdm',
    'clinical_trials',
    'high_risk-smoldering_mm_treatment',
    'induction_therapy',
    'ixazomib',
    'other_lbr',
    'selinexor',
})

#: Transplant answers that agree with "no prior therapy".
NO_TRANSPLANT_ANSWERS = frozenset({
    'None', 'neverReceivedSCT', 'eligibleForASCT', 'ineligibleForASCT', 'preASCT',
    'sctIneligible',
})

#: A key of the sparse object old clients stored: see ``normalize_therapy_rows``.
_SPARSE_ROW_KEY = re.compile(r'(therapy|date)_(0|[1-9][0-9]*)')

#: Supportive options that cannot contain a target drug, from the loader's and
#: production's myeloma lists. Left out on purpose, so they keep the history
#: open: ``induction_therapy``, ``immunosuppressant`` and
#: ``cyclophosphamide_palliative`` (salvage), which do not say what else was given.
HARMLESS_SUPPORTIVE_CODES = frozenset({
    'advil_motrin_ib_ibuprofen', 'aleve', 'antiviral', 'aspirin_gt_81mg_daily',
    'aspirin_lt_81mg_daily', 'bupropion', 'carbamazepine', 'cataflam',
    'chronic_opioid_therapy', 'ciprofloxacin', 'clarithromycin', 'denosumab',
    'erythromycin', 'esa', 'fluconazole', 'fluoxetine', 'fluvoxamine', 'g_csf',
    'gm_csf', 'grapefruit_juice', 'heparin_anticoagulant', 'herbal_supplements',
    'hiv_antiretroviral_therapy', 'hormonal_therapy',
    'immunoglobulin_replacement_therapy', 'inhaled_corticosteroids',
    'intranasal_corticosteroids', 'itraconazole', 'ivig', 'ketoconazole',
    'local_palliative_radiotherapy', 'mineralocorticoids', 'pamidronate',
    'paroxetine', 'phenobarbital', 'phenytoin', 'plasmapheresis', 'posaconazole',
    'radiotherapy', 'rifabutin', 'rifampin', 'sertraline', 'st_john_s_wort',
    'systemic_corticosteroids_gt_10_mg_day', 'systemic_corticosteroids_gt_20_mg_day',
    'systemic_corticosteroids_gt_5_mg_day', 'systemic_corticosteroids_lt_5_mg_day',
    'topical_corticosteroids', 'topiramate', 'voltaren', 'voriconazole',
    'warfarin_anticoagulant', 'zoledronic_acid',
})


@dataclass(frozen=True)
class _Regimen:
    """What the vocabulary says about one recorded therapy code."""
    #: Target drugs the therapy names or contains.
    drugs: frozenset
    #: Whether every component is known, so an absent drug was not given.
    resolved: bool
    #: Classes with a component that is not one of our drugs.
    open_classes: frozenset = frozenset()
    #: Whether a component is neither one of our drugs nor in any category.
    unclassified: bool = False


def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _therapy_column(patient_info, field):
    """``(codes, understood)`` for one of the patient's therapy-rows columns."""
    codes, understood = _read_therapy_rows(getattr(patient_info, field))
    return codes, understood and field not in (
        getattr(patient_info, UNREAD_COLUMNS_MARKER, None) or ())


def _read_therapy_rows(value):
    """``(codes, understood)`` for a therapy-rows JSON value.

    A row that records something but names no therapy is not understood, and
    neither is one ``normalize_therapy_rows`` has to drop.
    """
    if value and not isinstance(value, (str, list, tuple, dict)):
        return [], False
    rows = normalize_therapy_rows(value)
    codes = [str(row['therapy']) for row in rows if not _is_blank(row['therapy'])]
    if isinstance(value, dict):
        if not all(_SPARSE_ROW_KEY.fullmatch(str(key)) for key in value):
            return codes, False
        # One raw row per key, so that a value the reader drops is still seen.
        raw_rows = [{str(key).partition('_')[0]: item} for key, item in value.items()]
    else:
        raw_rows = value if isinstance(value, (list, tuple)) else ()
    dropped = any(
        normalize_therapy_row(row) is None
        and (any(row.values()) if isinstance(row, dict) else bool(row))
        for row in raw_rows
    )
    return codes, len(codes) == len(rows) and not dropped


def _resolve_regimen(code, therapy):
    named = _DRUG_BY_VOCABULARY_CODE.get(code)
    drug_codes = {named.code} if named else set()
    if code in MAINTENANCE_DRUG_CODES:
        drug_codes.add(MAINTENANCE_DRUG_CODES[code])
    open_classes = set()
    unclassified = False
    components = list(therapy.components.all()) if therapy else []
    for component in components:
        drug = _DRUG_BY_VOCABULARY_CODE.get(component.code)
        if drug:
            drug_codes.add(drug.code)
            continue
        categories = {category.code for category in component.categories.all()}
        if not categories:
            unclassified = True
        open_classes.update(
            _CLASS_BY_VOCABULARY_CODE[category]
            for category in categories & _CLASS_BY_VOCABULARY_CODE.keys())
    resolved = bool(components) and not unclassified and code not in UNSPECIFIC_THERAPY_CODES
    return _Regimen(frozenset(drug_codes), resolved, frozenset(open_classes), unclassified)


def _concept_id(value):
    """The concept_id an identifier spells; None for a code or a number no column can hold."""
    text = str(value)
    return int(text) if text.isdecimal() and len(text) <= 18 else None


def _vocabulary_codes(identifiers):
    """``{recorded identifier: vocabulary code}``.

    Under OMOP therapy the identifiers are concept_ids. One that no therapy or more than
    one has stays as it is: no therapy has such a code, so it rules nothing out.
    """
    codes = {identifier: identifier for identifier in identifiers}
    concept_ids = [_concept_id(value) for value in codes if _concept_id(value) is not None]
    if not concept_ids or not omop_therapy_enabled():
        return codes
    from trials.models import Therapy

    found = {}
    for code, concept_id in Therapy.objects.filter(
            omop_concept_id__in=concept_ids).values_list('code', 'omop_concept_id'):
        found.setdefault(concept_id, []).append(code)
    for identifier in codes:
        matches = found.get(_concept_id(identifier), ())
        if len(matches) == 1:
            codes[identifier] = matches[0]
    return codes


def _resolve_regimens(codes):
    """``{therapy code: _Regimen}`` for every given code, in a fixed query count."""
    from trials.models import Therapy

    therapies = {
        therapy.code: therapy
        for therapy in Therapy.objects.filter(
            # The database refuses NUL and lone surrogates; no code has them.
            code__in=[code for code in codes if str(code).isprintable()],
        ).prefetch_related('components__categories')
    } if codes else {}
    return {code: _resolve_regimen(code, therapies.get(code)) for code in codes}


def _listed_drugs(patient_info):
    """``(drugs, understood)`` of ``therapy_component_ids``, which PROMOP expands to ingredients."""
    listed = getattr(patient_info, 'therapy_component_ids', None)
    if listed is None:
        return set(), True
    is_list = isinstance(listed, (list, tuple))
    concept_ids = [_concept_id(item) for item in listed] if is_list else [None]
    return (
        {DRUG_BY_INGREDIENT_ID[item] for item in concept_ids if item in DRUG_BY_INGREDIENT_ID},
        None not in concept_ids)


def _line_total(patient_info):
    """The number of lines the host counted, or 0: CB's deprecated column or PROMOP's count."""
    total = getattr(patient_info, 'therapy_lines_count', None)
    if total is None:
        total = (getattr(patient_info, '_promop_line_dates', None) or {}).get('therapy_lines_count')
    return total if isinstance(total, int) else 0


def records_undeclared_lines(patient_info) -> bool:
    """Whether a slot beyond the declared count records anything.

    A host whose normalization clears those slots must ask this first and keep the answer
    as ``prior_therapy`` in ``_unread_therapy_columns``.
    """
    declared = _declared_lines(patient_info)
    return declared is not None and not set(THERAPY_LINES[declared:]).isdisjoint(
        lines_in_use(patient_info))


def _declared_lines(patient_info):
    """How many lines the patient says they had: 3 is "three or more", None is no answer."""
    if patient_info.prior_therapy == NO_PRIOR_THERAPY:
        return 0
    return DECLARED_LINE_COUNTS.get(patient_info.prior_therapy)


def _line_history(patient_info):
    """``(codes, complete)`` for the treatment lines: rule (a) of the module docstring."""
    first = patient_info.first_line_therapy
    second = patient_info.second_line_therapy
    later, later_understood = _therapy_column(patient_info, 'later_therapies')
    if not _is_blank(patient_info.later_therapy) and patient_info.later_therapy not in later:
        later.append(patient_info.later_therapy)
    codes = [code for code in (first, second, *later) if not _is_blank(code)]

    declared = _declared_lines(patient_info)
    unread = getattr(patient_info, UNREAD_COLUMNS_MARKER, None) or ()
    if declared is None or not later_understood or {'prior_therapy', *LINE_NAME_FIELDS} & {*unread}:
        return codes, False
    if not history_is_complete(patient_info) or records_undeclared_lines(patient_info):
        return codes, False
    if (declared >= 1 and _is_blank(first)) or (declared >= 2 and _is_blank(second)):
        return codes, False
    if declared == 3:
        # Three or more: see the note on the line count in the module docstring.
        declared = _line_total(patient_info)
        if declared < 3:
            return codes, False
    return codes, len(codes) == declared


def _contradicts_no_prior_therapy(patient_info, drug_codes):
    """Whether the rest of the record disagrees with an explicit "no prior therapy"."""
    if drug_codes or getattr(patient_info, CONFLICTS_MARKER, None):
        return True
    return _records_a_transplant(patient_info)


def _records_a_transplant(patient_info):
    transplant = patient_info.stem_cell_transplant_history
    if not transplant:
        return False
    # An unreadable answer is not proof that there was no transplant.
    answers = sct_history_answers(transplant)
    return not answers or not NO_TRANSPLANT_ANSWERS.issuperset(answers)


def no_prior_therapy_conflicts(patient_info) -> list[str]:
    """The answers besides the lines that keep a "no prior therapy" history open.

    A host that clears them together with that answer stores this result first.
    """
    recorded = getattr(patient_info, CONFLICTS_MARKER, None)
    if recorded:
        return list(recorded)
    # CB clears the lines themselves when the patient answers "no prior therapy"; a record
    # read from elsewhere can still have them.
    fields = [] if _line_history(patient_info)[1] else ['prior_therapy']
    codes, understood = _therapy_column(patient_info, 'supportive_therapies')
    codes = _vocabulary_codes(codes).values()
    if not understood or not HARMLESS_SUPPORTIVE_CODES.issuperset(codes):
        fields.append('supportive_therapies')
    if patient_info.supportive_therapy_date and not codes:
        fields.append('supportive_therapy_date')
    if _records_a_transplant(patient_info):
        fields.append('stem_cell_transplant_history')
    return fields


def refractory_target_exposure(patient_info) -> dict[str, str]:
    """``{target code: EXPOSED | NEVER_EXPOSED | UNKNOWN}`` for all targets."""
    line_codes, lines_complete = _line_history(patient_info)
    supportive_codes, supportive_understood = _therapy_column(patient_info, 'supportive_therapies')
    vocabulary_codes = _vocabulary_codes({*line_codes, *supportive_codes})
    line_codes = [vocabulary_codes[code] for code in line_codes]
    supportive_codes = [vocabulary_codes[code] for code in supportive_codes]
    if patient_info.supportive_therapy_date and not supportive_codes:
        # Something was given on that date and nothing says what.
        supportive_understood = False
    regimens = _resolve_regimens({*line_codes, *supportive_codes})

    drug_codes = {code for regimen in regimens.values() for code in regimen.drugs}
    listed_drugs, list_understood = _listed_drugs(patient_info)
    drug_codes |= listed_drugs
    exposed = drug_codes | {
        drug.drug_class for drug in REFRACTORY_DRUGS if drug.code in drug_codes}
    closed = (
        lines_complete
        and list_understood
        and all(regimens[code].resolved for code in line_codes)
        and supportive_understood
        and all(
            code in HARMLESS_SUPPORTIVE_CODES
            or code in MAINTENANCE_DRUG_CODES and not regimens[code].unclassified
            for code in supportive_codes)
        and not (patient_info.prior_therapy == NO_PRIOR_THERAPY
                 and _contradicts_no_prior_therapy(patient_info, drug_codes))
    )
    open_classes = {code for regimen in regimens.values() for code in regimen.open_classes}

    def verdict(target):
        if target.code in exposed:
            return EXPOSED
        if closed and not {target.code, target.drug_class} & open_classes:
            return NEVER_EXPOSED
        return UNKNOWN

    return {target.code: verdict(target) for target in REFRACTORY_TARGETS}
