"""The drugs and drug classes a myeloma patient can be refractory to (cb#5684).

Ported verbatim from CancerBot `trials/services/patient_info/refractory_targets.py`.

One source for the fixed first-release set: three classes and eight drugs. Each
target has one directly asked tri-state patient answer (``patient_field``):
True = refractory, False = confirmed not refractory, None = Unknown. An answer
is never inferred from another target or from the outcome of a treatment line
(#5684, SME 2026-12-22 point 5).

``code`` is the identifier trial criteria use. ``vocabulary_codes`` are the codes
of the same drug (``TherapyComponent``) or class (``TherapyComponentCategory``)
in the therapy vocabulary: production and the seed loaders spell some of them
differently, and both are read.

This module imports nothing from the app, so models, serializers and matching
code can all read it.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class RefractoryTarget:
    code: str
    label: str
    vocabulary_codes: tuple[str, ...]
    #: Code of the class the drug belongs to; None for a class.
    drug_class: str | None = None

    @property
    def is_class(self) -> bool:
        return self.drug_class is None

    @property
    def patient_field(self) -> str:
        return f'refractory_to_{self.code}'

    @property
    def wire_key(self) -> str:
        """The camelCase key of the patient API."""
        return 'refractoryTo' + ''.join(
            part.capitalize() for part in self.code.split('_'))


PI = 'pi'
IMID = 'imid'
ANTI_CD38 = 'anti_cd38'

REFRACTORY_CLASSES = (
    RefractoryTarget(PI, 'PI', ('proteasome_inhibitors', 'proteasome_inhibitor')),
    RefractoryTarget(IMID, 'IMiD', (
        'immunomodulatory_drugs_(imids)', 'immunomodulatory_drug_(imid)')),
    RefractoryTarget(ANTI_CD38, 'Anti-CD38', (
        'anti_cd38_monoclonal_antibodies', 'monoclonal_antibody_(anti_cd38)')),
)

REFRACTORY_DRUGS = (
    RefractoryTarget('lenalidomide', 'Lenalidomide', ('lenalidomide',), IMID),
    RefractoryTarget('pomalidomide', 'Pomalidomide', ('pomalidomide',), IMID),
    RefractoryTarget('thalidomide', 'Thalidomide', ('thalidomide',), IMID),
    RefractoryTarget('bortezomib', 'Bortezomib', ('bortezomib_(velcade)', 'bortezomib'), PI),
    RefractoryTarget('carfilzomib', 'Carfilzomib', ('carfilzomib',), PI),
    RefractoryTarget('ixazomib', 'Ixazomib', ('ixazomib',), PI),
    RefractoryTarget('daratumumab', 'Daratumumab', ('daratumumab',), ANTI_CD38),
    RefractoryTarget('isatuximab', 'Isatuximab', ('isatuximab',), ANTI_CD38),
)

REFRACTORY_TARGETS = REFRACTORY_CLASSES + REFRACTORY_DRUGS

REFRACTORY_TARGET_CODES = tuple(target.code for target in REFRACTORY_TARGETS)

#: The ``PatientInfo`` columns that hold the answers.
REFRACTORY_TARGET_FIELDS = tuple(target.patient_field for target in REFRACTORY_TARGETS)
