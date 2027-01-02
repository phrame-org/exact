"""The columns of the three treatment-line slots (cb#5684).

Ported from CancerBot `trials/services/patient_info/therapy_line_fields.py`. The seven
myeloma answers that CB keeps per line (`LINE_ANSWER_FIELDS`) are not ported yet: they
come with the new refractory status formula (exact#832).

This module imports nothing, so models, serializers and services can all read it.
"""

THERAPY_LINES = ('first_line', 'second_line', 'later')

#: ``{line: the columns that name its therapy}``.
LINE_THERAPY_FIELDS = {
    'first_line': ('first_line_therapy',),
    'second_line': ('second_line_therapy',),
    'later': ('later_therapies', 'later_therapy'),
}
