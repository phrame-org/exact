"""The categorical crosswalk must cover EXACT's own option lists (#5553).

The mappings live in the packaged surface as static tables so the package keeps
no `trials.*` import. This test is the other side of that trade-off: it reads
the option loaders EXACT actually ships and fails when a code is added, renamed
or removed without updating the crosswalk.
"""
import pytest

from exact_matching.patient_record import (
    _MENOPAUSAL_STATUS_CODES,
    TNM_STAGE_CODES,
    TUMOR_GRADE_CODES,
    histologic_type_code,
    menopausal_status_code,
    tnm_stage_code,
    tumor_grade_code,
)
from trials.models import DistantMetastasisStage, HistologicType, NodesStage, TumorStage
from trials.services.loaders.load_tnm_options import LoadTnmOptions
from trials.services.value_options import ValueOptions


@pytest.mark.django_db
def test_every_tnm_option_round_trips_from_its_code_and_its_title():
    LoadTnmOptions().load_all()

    for field, model in (
        ('tumor_stage', TumorStage),
        ('nodes_stage', NodesStage),
        ('distant_metastasis_stage', DistantMetastasisStage),
    ):
        rows = list(model.objects.values_list('code', 'title'))
        assert rows, f'{model.__name__} did not seed'
        # Equality, not just containment: a removed option must not linger in
        # the crosswalk as a code no trial can require any more.
        assert {code for code, _ in rows} == set(TNM_STAGE_CODES[field]), field

        for code, title in rows:
            # A CB-authored record stores the code; an imported FHIR fact stores
            # the loader's display title.
            assert tnm_stage_code(field, code) == code, (field, code)
            assert tnm_stage_code(field, title) == code, (field, title)


def test_every_menopausal_option_round_trips():
    options = ValueOptions().menopausal_status

    codes = {code for code in options if code}
    assert set(_MENOPAUSAL_STATUS_CODES.values()) == codes

    for code, title in options.items():
        if not code:
            continue
        assert menopausal_status_code(code) == code
        assert menopausal_status_code(title) == code, title


def test_every_fl_grade_option_round_trips():
    options = ValueOptions().tumor_grades

    codes = {code for code in options if code}
    assert set(TUMOR_GRADE_CODES.values()) == codes

    for code, title in options.items():
        if not code:
            continue
        assert tumor_grade_code(code) == code
        assert tumor_grade_code(title) == code, title


@pytest.mark.django_db
def test_every_bc_histology_option_round_trips():
    rows = list(HistologicType.objects.values_list('code', 'title'))
    assert rows, 'HistologicType did not seed'

    from exact_matching.patient_record import HISTOLOGIC_TYPE_CODES
    assert set(HISTOLOGIC_TYPE_CODES.values()) == {code for code, _ in rows}

    for code, title in rows:
        assert histologic_type_code(code) == code
        assert histologic_type_code(title) == code, title


#: field, stored description, codes the description establishes.
AJCC_STAGES = (
    ('tumor_stage', 'American Joint Committee on Cancer cT4 (qualifier value)', 't4'),
    ('tumor_stage', 'American Joint Committee on Cancer cT1 (qualifier value)', 't1'),
    ('tumor_stage', 'American Joint Committee on Cancer pT2 (qualifier value)', 't2'),
    # T subcategories are the same definition clinically and pathologically; the
    # single code is what the surface emits, and `stage_hierarchy` matches a
    # category criterion for it (#6026).
    ('tumor_stage', 'American Joint Committee on Cancer cT4a (qualifier value)', 't4a'),
    ('tumor_stage', 'American Joint Committee on Cancer pT1mi (qualifier value)', 't1mi'),
    ('nodes_stage', 'American Joint Committee on Cancer cN2 (qualifier value)', 'n2'),
    ('nodes_stage', 'American Joint Committee on Cancer cN1 (qualifier value)', 'n1'),
    # A clinical node letter names fixation/level, not a node count. The
    # anatomical ones resolve; the count-dependent ones stay unknown (see the
    # negative matrix).
    ('nodes_stage', 'American Joint Committee on Cancer cN2b (qualifier value)', 'n2b'),
    ('nodes_stage', 'American Joint Committee on Cancer cN3a (qualifier value)', 'n3a'),
    ('nodes_stage', 'American Joint Committee on Cancer cN3c (qualifier value)', 'n3c'),
    # A pathological letter is the loader's own definition, except pN3b; `mi` is
    # an N1 finding rather than a lettered subcategory.
    ('nodes_stage', 'American Joint Committee on Cancer pN2a (qualifier value)', 'n2a'),
    ('nodes_stage', 'American Joint Committee on Cancer pN3b (qualifier value)', 'n3'),
    ('nodes_stage', 'American Joint Committee on Cancer pN1mi (qualifier value)', 'n1mi'),
    ('nodes_stage', 'American Joint Committee on Cancer cN1mi (qualifier value)', 'n1mi'),
    ('distant_metastasis_stage', 'American Joint Committee on Cancer cM1 (qualifier value)', 'm1'),
    ('distant_metastasis_stage', 'American Joint Committee on Cancer pM1 (qualifier value)', 'm1'),
    ('distant_metastasis_stage', 'American Joint Committee on Cancer cM0(i+) (qualifier value)',
     'm0(i_plus)'),
)


@pytest.mark.parametrize('field, stored, code', AJCC_STAGES)
def test_an_ajcc_stage_concept_description_round_trips_to_its_code(field, stored, code):
    """Imported facts store the staging concept's description (#5553).

    The `c`/`p` prefix is a staging axis the option code does not carry, so it
    is removed; the rest of the description must still be an option, or the
    value stays unanswered. A description also carries the parent category of a
    lettered code, so a criterion authored on the category still matches.
    """
    assert tnm_stage_code(field, stored) == code


@pytest.mark.parametrize('field, stored, code', AJCC_STAGES)
def test_the_crosswalk_is_idempotent(field, stored, code):
    """`normalize_promop_row` promises already-normalized values pass through."""
    assert tnm_stage_code(field, tnm_stage_code(field, stored)) == code


def test_a_pair_normalized_by_an_earlier_release_is_kept():
    # The surface now emits a single code (#6026); a row normalized before that
    # must not lose its value on a second pass.
    assert tnm_stage_code('tumor_stage', 't4,t4a') == 't4,t4a'
    assert tnm_stage_code('distant_metastasis_stage', 'm0,m0(i_plus)') == 'm0,m0(i_plus)'


@pytest.mark.parametrize('field', ('tumor_stage', 'nodes_stage', 'distant_metastasis_stage'))
@pytest.mark.parametrize('stored', (
    # The stage *group*, not a T/N/M category.
    'American Joint Committee on Cancer Stage IIA (qualifier value)',
    # Adjacent to an option, but the qualifier is one EXACT has no code for.
    'American Joint Committee on Cancer cN0(i-) (qualifier value)',
    'N0(i-)',
    'American Joint Committee on Cancer cT4 N2 (qualifier value)',
    # A letter the vocabulary has no option for: `n0d` must not read as `n0`,
    # and `n2d` must not borrow the letters `n2` does have.
    'American Joint Committee on Cancer cN0d (qualifier value)',
    'cN0d',
    'American Joint Committee on Cancer cN2d (qualifier value)',
    # A clinical lettered node subcategory that describes fixation/level and no
    # option carries it stays unknown.
    'American Joint Committee on Cancer cN1a (qualifier value)',
    'American Joint Committee on Cancer cN2a (qualifier value)',
    'American Joint Committee on Cancer cN3b (qualifier value)',
    # The concept prefix must be the whole organisation name.
    'American Joint Committee on CancercT4 (qualifier value)',
    # `m0,m1` is a contradiction, not a pair a release emitted; `n3,n3b` is one
    # this coder never emitted (pN3b collapsed to `n3`).
    'm0,m1',
    'n3,n3b',
    'T4,T4a: not confirmed',
    # A colon inside an axis-prefixed value is free text, not a code prefix.
    'cT4: not confirmed',
    # A loader-title shape does not make a qualified token readable either.
    'T4 (qualifier value): not confirmed',
    # `yp` is a separate EXACT option axis; collapsing it would assert a plain
    # T/N category the post-neoadjuvant description qualifies.
    'American Joint Committee on Cancer ypT0 (qualifier value)',
    'American Joint Committee on Cancer ypN0 (qualifier value)',
    # AJCC breast staging has no pathological M0; absence of distant metastasis
    # is a clinical assessment.
    'American Joint Committee on Cancer pM0 (qualifier value)',
))
def test_the_ajcc_decoration_never_invents_a_code(field, stored):
    assert tnm_stage_code(field, stored) is None


@pytest.mark.parametrize('stored, code', (
    ('Invasive ductal carcinoma of breast', 'infiltrating_ductal_carcinoma'),
    ('Invasive lobular carcinoma of breast', 'infiltrating_lobular_carcinoma'),
    # The SNOMED displays PROMOP's field-curation export records for the same
    # options: an import that stores the source concept's name uses these.
    ('Infiltrating duct carcinoma', 'infiltrating_ductal_carcinoma'),
    ('Ductal carcinoma in situ', 'dcis'),
    ('Infiltrating lobular carcinoma', 'infiltrating_lobular_carcinoma'),
    ('Lobular carcinoma in situ', 'lcis'),
    ('Mucinous adenocarcinoma', 'mucinous_colloid_carcinoma'),
    ('Tubular adenocarcinoma', 'tubular_carcinoma'),
    ('Paget disease of breast', 'paget_disease_of_the_nipple'),
    ('Inflammatory carcinoma of breast', 'inflammatory_carcinoma'),
))
def test_an_omop_breast_histology_description_lands_on_its_generic_code(stored, code):
    """`of breast` is the site, not a different subtype (#5553)."""
    assert histologic_type_code(stored) == code


@pytest.mark.parametrize('stored', (
    # NOS says the subtype was not recorded; no option may assert one.
    'Breast carcinoma, NOS',
    'Invasive mammary carcinoma',
))
def test_an_unspecified_breast_histology_stays_unknown(stored):
    assert histologic_type_code(stored) is None


@pytest.mark.django_db
def test_every_receptor_option_round_trips_on_its_own_field():
    from trials.models import (
        EstrogenReceptorStatus,
        Her2Status,
        HrStatus,
        ProgesteroneReceptorStatus,
    )
    from exact_matching.patient_record import _RECEPTOR_CODES_BY_KIND

    for kind, model in (
        ('er', EstrogenReceptorStatus),
        ('pr', ProgesteroneReceptorStatus),
        ('her2', Her2Status),
        ('hr', HrStatus),
    ):
        codes = set(model.objects.values_list('code', flat=True))
        assert codes, f'{model.__name__} did not seed'
        # Equality both ways: a removed option leaves a stale mapping, and a new
        # owner-added option stays unmapped.
        assert codes == set(_RECEPTOR_CODES_BY_KIND[kind]), (kind, codes, _RECEPTOR_CODES_BY_KIND[kind])
