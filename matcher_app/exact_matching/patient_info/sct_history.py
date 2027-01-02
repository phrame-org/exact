"""Reader of the stored stem cell transplant history.

Ported from CancerBot `trials/services/patient_info/field_domains.py` (cb#6186); the
write-side validators stay in CB.
"""

#: The codes the patient question offers. `'None'` is an explicit answer ("no transplant").
SCT_HISTORY_CODES = frozenset({
    'None',
    'completedASCT',
    'eligibleForASCT',
    'ineligibleForASCT',
    'completedAllogeneicSCT',
    'preASCT',
    'postASCT',
    'neverReceivedSCT',
    'sctIneligible',
    'relapsedPostASCT',
    'relapsedPostAllogeneicSCT',
    'completedTandemSCT',
})


def sct_history_answers(value) -> list[str]:
    """A stored SCT history as canonical answer codes; ``[]`` means Unknown.

    One reader for both matching paths (#6186). The column is a JSONField with
    no historical validation, so production holds booleans, nested lists,
    objects and unknown strings; those are not answers and must never read as
    "has SCT". Tolerated legacy variants (' none ', [' NONE ']) come back as
    their canonical code. A list is read only when every item is a known code:
    one unusable item makes the whole value Unknown, since the stored list
    cannot say which of its items was meant. "None" together with a positive
    code is contradictory and also Unknown -- the write path rejects it, and
    reading it as either answer would invent one.
    """
    if value is None or value == '' or value == [] or value == ():
        return []
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        # bool, dict, number, ...
        return []
    answers = []
    for item in items:
        if not isinstance(item, str):
            return []
        # Whitespace/casing tolerance is for the legacy "None" shapes only
        # (#4333, #4340); a positive code must be exactly one of the options.
        if item.strip().casefold() == 'none':
            code = 'None'
        elif item in SCT_HISTORY_CODES:
            code = item
        else:
            return []
        answers.append(code)
    if 'None' in answers and len(answers) > 1:
        # Contradictory ("no transplant" plus a positive code) or repeated:
        # the write path rejects both, and reading either as an answer would
        # invent one -- ['None', 'None'] must not become an explicit no-SCT.
        return []
    return list(dict.fromkeys(answers))
