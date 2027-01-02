"""cb#5684: whether a patient ever received each refractory drug or class.

Ported from CancerBot; what only EXACT does is in
``test_refractory_exposure_sources_5684.py``.
"""
import re

import pytest

from exact_matching.patient_info.refractory_exposure import (
    EXPOSED, HARMLESS_SUPPORTIVE_CODES, MAINTENANCE_DRUG_CODES, NEVER_EXPOSED, UNKNOWN,
    refractory_target_exposure,
)
from exact_matching.patient_info.refractory_targets import (
    REFRACTORY_DRUGS, REFRACTORY_TARGET_CODES,
)
from trials.models import (
    Therapy, TherapyComponent, TherapyComponentCategory,
    TherapyComponentCategoryConnection, TherapyComponentConnection,
)
from trials.services.patient_info.patient_info import PatientInfo
from trials.services.therapies_mapper import TherapiesMapper

pytestmark = pytest.mark.django_db

MANY = 'More than two lines of therapy'
ALL = set(REFRACTORY_TARGET_CODES)

#: Codes that CancerBot's production and the seed loaders spell differently.
PRODUCTION = {
    'bortezomib': 'bortezomib_(velcade)', 'pi': 'proteasome_inhibitors',
    'imid': 'immunomodulatory_drugs_(imids)', 'cd38': 'anti_cd38_monoclonal_antibodies',
}
LOADER = {
    'bortezomib': 'bortezomib', 'pi': 'proteasome_inhibitor',
    'imid': 'immunomodulatory_drug_(imid)', 'cd38': 'monoclonal_antibody_(anti_cd38)',
}

COMPONENT_CLASSES = {
    'lenalidomide': 'imid', 'pomalidomide': 'imid', 'thalidomide': 'imid',
    'bortezomib': 'pi', 'carfilzomib': 'pi', 'ixazomib': 'pi',
    'daratumumab': 'cd38', 'isatuximab': 'cd38',
    'dexamethasone': 'steroid', 'cyclophosphamide': 'chemotherapy',
    # Filed under IMiDs by production although it is not one.
    'blinatumomab': 'imid',
    'marizomib': 'pi', 'mezagitamab': 'cd38', 'xpo1_drug': 'steroid',
    'unclassified_drug': None,
}

REGIMENS = {
    'vrd': ['bortezomib', 'lenalidomide', 'dexamethasone'],
    'cy_bor_d': ['cyclophosphamide', 'bortezomib', 'dexamethasone'],
    'kd': ['carfilzomib', 'dexamethasone'],
    'dpd': ['daratumumab', 'pomalidomide', 'dexamethasone'],
    'dex': ['dexamethasone'],
    'blina': ['blinatumomab'],
    'other_pi': ['marizomib'],
    'other_cd38': ['mezagitamab'],
    'ixazomib': ['ixazomib'],
    'selinexor': ['xpo1_drug'],
    'mystery': ['unclassified_drug'],
    'unlinked': [],
    'other_lbr': ['lenalidomide'],
    'daratumumab_maintenance': ['daratumumab'],
    'supportive_len_combo': ['lenalidomide'],
    **{code: ['dexamethasone'] for code in (
        'agsct', 'asct', 'asct_hdm', 'clinical_trials', 'high_risk-smoldering_mm_treatment',
        'induction_therapy')},
}


@pytest.fixture
def empty_vocabulary():
    """The test session preloads the loaders' vocabulary; start from nothing."""
    for model in (Therapy, TherapyComponent, TherapyComponentCategory):
        model.objects.all().delete()


@pytest.fixture(params=[PRODUCTION, LOADER], ids=['production', 'loader'])
def vocabulary(request):
    """The production spelling on its own, or on top of the real loader rows."""
    if request.param is PRODUCTION:
        request.getfixturevalue('empty_vocabulary')
    spelling = request.param

    def row(model, code):
        return (model.objects.filter(code=code).first()
                or model.objects.create(code=code, title=f'{model.__name__} {code}'))

    for name, class_name in COMPONENT_CLASSES.items():
        component = row(TherapyComponent, spelling.get(name, name))
        if class_name:
            TherapyComponentCategoryConnection.objects.get_or_create(
                component=component,
                category=row(TherapyComponentCategory, spelling.get(class_name, class_name)))
    for code, parts in REGIMENS.items():
        therapy = row(Therapy, code)
        for part in parts:
            TherapyComponentConnection.objects.get_or_create(
                therapy=therapy, component=row(TherapyComponent, spelling.get(part, part)))


def exposure(therapy_lines_count=None, **fields):
    patient = PatientInfo(disease='multiple myeloma', **fields)
    if therapy_lines_count is not None:
        # EXACT has no such column: the count arrives with the PROMOP record.
        patient._promop_line_dates = {'therapy_lines_count': therapy_lines_count}
    return refractory_target_exposure(patient)


def with_verdict(result, verdict):
    return {code for code, value in result.items() if value == verdict}


def test_every_target_gets_a_verdict(vocabulary):
    assert tuple(exposure()) == REFRACTORY_TARGET_CODES


def test_an_empty_history_is_unknown(vocabulary):
    assert with_verdict(exposure(), UNKNOWN) == ALL
    assert with_verdict(exposure(prior_therapy=''), UNKNOWN) == ALL


def test_no_prior_therapy_is_never_exposed(vocabulary):
    assert with_verdict(exposure(prior_therapy='None'), NEVER_EXPOSED) == ALL


def test_a_complete_resolved_history_splits_exposed_from_never_exposed(vocabulary):
    result = exposure(prior_therapy='One line', first_line_therapy='vrd')

    assert with_verdict(result, EXPOSED) == {'bortezomib', 'lenalidomide', 'pi', 'imid'}
    assert with_verdict(result, UNKNOWN) == set()


def test_two_lines_combine(vocabulary):
    result = exposure(
        prior_therapy='Two lines', first_line_therapy='kd', second_line_therapy='dpd')

    assert with_verdict(result, EXPOSED) == {
        'carfilzomib', 'pi', 'daratumumab', 'anti_cd38', 'pomalidomide', 'imid'}
    assert with_verdict(result, UNKNOWN) == set()


@pytest.mark.parametrize('drug', REFRACTORY_DRUGS, ids=lambda drug: drug.code)
def test_a_direct_drug_code_without_components_proves_only_itself(empty_vocabulary, drug):
    for code in drug.vocabulary_codes:
        result = exposure(prior_therapy='One line', first_line_therapy=code)

        assert with_verdict(result, EXPOSED) == {drug.code, drug.drug_class}
        assert with_verdict(result, NEVER_EXPOSED) == set()


def test_cy_bor_d_is_a_proteasome_inhibitor_only(vocabulary):
    result = exposure(prior_therapy='One line', first_line_therapy='cy_bor_d')

    assert with_verdict(result, EXPOSED) == {'bortezomib', 'pi'}
    assert with_verdict(result, UNKNOWN) == set()


@pytest.mark.parametrize('fields', [
    {'prior_therapy': 'Two lines', 'first_line_therapy': 'vrd'},
    {'prior_therapy': 'Two lines', 'second_line_therapy': 'vrd'},
    # More lines recorded than declared.
    {'prior_therapy': 'One line', 'first_line_therapy': 'dex', 'second_line_therapy': 'vrd'},
    # No declared count.
    {'first_line_therapy': 'vrd'},
    # The count is open-ended and nothing confirms it.
    {'prior_therapy': MANY, 'first_line_therapy': 'vrd', 'second_line_therapy': 'dex',
     'later_therapies': [{'therapy': 'dex', 'date': None}]},
    # It is confirmed, and one line is missing.
    {'prior_therapy': MANY, 'therapy_lines_count': 4, 'first_line_therapy': 'vrd',
     'second_line_therapy': 'dex', 'later_therapies': [{'therapy': 'dex', 'date': None}]},
    # A later line with a date and no therapy.
    {'prior_therapy': MANY, 'therapy_lines_count': 3, 'first_line_therapy': 'vrd',
     'second_line_therapy': 'dex',
     'later_therapies': [{'therapy': 'dex', 'date': None}, {'therapy': None, 'date': '2024-01-01'}]},
    # A later row that cannot be read.
    {'prior_therapy': MANY, 'therapy_lines_count': 3, 'first_line_therapy': 'vrd',
     'second_line_therapy': 'dex',
     'later_therapies': [{'therapy': 'dex', 'date': None}, {'therapy': ['kd']}]},
    # The number of lines adds up although the first one is missing.
    {'prior_therapy': MANY, 'therapy_lines_count': 3, 'second_line_therapy': 'vrd',
     'later_therapies': [{'therapy': 'dex', 'date': None}, {'therapy': 'dex', 'date': None}]},
    # A slot beyond the declared count records something other than a therapy.
    *({'prior_therapy': 'One line', 'first_line_therapy': 'vrd', field: value} for field, value in (
        ('second_line_date', '2024-01-01'), ('second_line_outcome', 'PR'),
        ('second_line_mrd_status', 'negative'), ('later_date', '2024-01-01'),
        ('later_outcome', 'PR'), ('later_mrd_status', 'negative'))),
], ids=['second-missing', 'first-missing', 'extra-line', 'undeclared', 'open-count',
        'count-not-reached', 'date-only-row', 'unreadable-row',
        'first-missing-count-adds-up', 'second-date', 'second-outcome',
        'second-mrd', 'later-date', 'later-outcome', 'later-mrd'])
def test_an_incomplete_history_proves_exposure_only(vocabulary, fields):
    result = exposure(**fields)

    assert with_verdict(result, EXPOSED) == {'bortezomib', 'lenalidomide', 'pi', 'imid'}
    assert with_verdict(result, NEVER_EXPOSED) == set()


def test_more_than_two_lines_is_complete_when_the_count_is_confirmed(vocabulary):
    result = exposure(
        prior_therapy=MANY, therapy_lines_count=3, first_line_therapy='vrd',
        second_line_therapy='dex', later_therapies=[{'therapy': 'kd', 'date': None}])

    assert with_verdict(result, EXPOSED) == {
        'bortezomib', 'carfilzomib', 'lenalidomide', 'pi', 'imid'}
    assert with_verdict(result, UNKNOWN) == set()


def test_the_scalar_later_therapy_counts(vocabulary):
    result = exposure(
        prior_therapy=MANY, first_line_therapy='dex', second_line_therapy='dex',
        later_therapy='dpd')

    assert result['daratumumab'] == EXPOSED


@pytest.mark.parametrize('code', ['unlinked', 'not_in_vocabulary'])
def test_an_unresolved_regimen_rules_nothing_out(vocabulary, code):
    result = exposure(
        prior_therapy='Two lines', first_line_therapy='vrd', second_line_therapy=code)

    assert with_verdict(result, EXPOSED) == {'bortezomib', 'lenalidomide', 'pi', 'imid'}
    assert with_verdict(result, NEVER_EXPOSED) == set()


# Listed here, not read from the helper: dropping one there must fail.
@pytest.mark.parametrize('code', [
    'agsct', 'asct', 'asct_hdm', 'clinical_trials', 'high_risk-smoldering_mm_treatment',
    'induction_therapy', 'ixazomib', 'other_lbr', 'selinexor'])
def test_an_unspecific_option_rules_nothing_out(vocabulary, code):
    result = exposure(prior_therapy='One line', first_line_therapy=code)

    expected = {'other_lbr': {'lenalidomide', 'imid'}, 'ixazomib': {'ixazomib', 'pi'}}
    assert with_verdict(result, EXPOSED) == expected.get(code, set())
    assert with_verdict(result, NEVER_EXPOSED) == set()


@pytest.mark.parametrize('code,open_targets', [
    ('blina', {'imid', 'lenalidomide', 'pomalidomide', 'thalidomide'}),
    ('other_pi', {'pi', 'bortezomib', 'carfilzomib', 'ixazomib'}),
    ('other_cd38', {'anti_cd38', 'daratumumab', 'isatuximab'}),
])
def test_a_vocabulary_class_link_alone_keeps_the_class_and_its_drugs_open(
        vocabulary, code, open_targets):
    result = exposure(prior_therapy='One line', first_line_therapy=code)

    assert with_verdict(result, UNKNOWN) == open_targets
    assert with_verdict(result, EXPOSED) == set()


def test_an_unclassified_component_rules_nothing_out(vocabulary):
    result = exposure(prior_therapy='One line', first_line_therapy='mystery')

    assert with_verdict(result, UNKNOWN) == ALL


@pytest.mark.parametrize('code,drug', sorted(MAINTENANCE_DRUG_CODES.items()))
def test_maintenance_under_supportive_therapies_is_exposure(vocabulary, code, drug):
    result = exposure(
        prior_therapy='One line', first_line_therapy='dex',
        supportive_therapies=[{'therapy': code, 'date': None}])

    drug_class = next(item.drug_class for item in REFRACTORY_DRUGS if item.code == drug)
    assert with_verdict(result, EXPOSED) == {drug, drug_class}
    assert with_verdict(result, UNKNOWN) == set()


@pytest.mark.parametrize('code', sorted(HARMLESS_SUPPORTIVE_CODES))
def test_harmless_supportive_therapy_changes_nothing(vocabulary, code):
    history = {'prior_therapy': 'One line', 'first_line_therapy': 'kd'}

    result = exposure(**history, supportive_therapies=[{'therapy': code, 'date': None}])

    assert result == exposure(**history)
    assert with_verdict(result, UNKNOWN) == set()


@pytest.mark.parametrize('row,exposed', [
    ({'therapy': 'induction_therapy', 'date': None}, set()),
    ({'therapy': 'Revlimid maintenance', 'date': None}, set()),
    ({'therapy': 'immunosuppressant', 'date': None}, set()),
    ({'therapy': 'cyclophosphamide_palliative', 'date': None}, set()),
    ({'therapy': None, 'date': '2024-01-01'}, set()),
    ({'therapy': ['vrd'], 'date': None}, set()),
    ({'therapy': 'daratumumab_maintenance', 'date': None}, {'daratumumab', 'anti_cd38'}),
    ({'therapy': 'supportive_len_combo', 'date': None}, {'lenalidomide', 'imid'}),
], ids=['induction', 'free-text', 'immunosuppressant', 'salvage', 'date-only', 'unreadable',
        'other-maintenance', 'target-component'])
@pytest.mark.parametrize('prior_therapy', ['None', 'One line'])
def test_any_other_supportive_row_rules_nothing_out(vocabulary, prior_therapy, row, exposed):
    history = {'prior_therapy': prior_therapy}
    if prior_therapy == 'One line':
        history['first_line_therapy'] = 'dex'

    result = exposure(**history, supportive_therapies=[row])

    assert with_verdict(result, EXPOSED) == exposed
    assert with_verdict(result, NEVER_EXPOSED) == set()


@pytest.mark.parametrize('evidence', [
    {'first_line_therapy': 'vrd'}, {'first_line_date': '2024-01-01'}, {'first_line_outcome': 'PR'},
    {'later_mrd_status': 'negative'},
    {'supportive_therapies': [{'therapy': 'lenalidomide_maintenance', 'date': None}]},
], ids=['therapy', 'date', 'outcome', 'mrd', 'maintenance'])
def test_no_prior_therapy_contradicted_by_the_record_rules_nothing_out(vocabulary, evidence):
    assert with_verdict(exposure(prior_therapy='None', **evidence), NEVER_EXPOSED) == set()


@pytest.mark.parametrize('answer', [
    'completedASCT', 'postASCT', 'relapsedPostASCT', 'completedAllogeneicSCT',
    'relapsedPostAllogeneicSCT', 'completedTandemSCT', ['completedASCT'],
    # Not readable as an answer.
    ['None', 'completedASCT'], 'something else', True, {'a': 1},
], ids=str)
def test_no_prior_therapy_with_a_transplant_rules_nothing_out(vocabulary, answer):
    result = exposure(prior_therapy='None', stem_cell_transplant_history=answer)

    assert with_verdict(result, UNKNOWN) == ALL


@pytest.mark.parametrize('answer', [
    None, '', [], 'None', ['None'], 'neverReceivedSCT', 'eligibleForASCT', 'ineligibleForASCT',
    'preASCT', 'sctIneligible'], ids=str)
def test_no_prior_therapy_without_a_transplant_stays_never_exposed(vocabulary, answer):
    result = exposure(prior_therapy='None', stem_cell_transplant_history=answer)

    assert with_verdict(result, NEVER_EXPOSED) == ALL


def test_a_transplant_beside_a_recorded_line_does_not_open_the_history(vocabulary):
    result = exposure(
        prior_therapy='One line', first_line_therapy='vrd',
        stem_cell_transplant_history='completedASCT')

    assert with_verdict(result, UNKNOWN) == set()


@pytest.mark.parametrize('history', [
    {'prior_therapy': 'None'}, {'prior_therapy': 'One line', 'first_line_therapy': 'dex'}])
def test_a_supportive_date_needs_a_supportive_therapy(vocabulary, history):
    dated = {**history, 'supportive_therapy_date': '2024-01-01'}

    assert with_verdict(exposure(**dated), UNKNOWN) == ALL
    named = exposure(**dated, supportive_therapies=[{'therapy': 'ivig', 'date': None}])
    assert with_verdict(named, NEVER_EXPOSED) == ALL


def test_maintenance_with_an_unclassified_component_is_exposure_only(vocabulary):
    TherapyComponentConnection.objects.create(
        therapy=Therapy.objects.get_or_create(
            code='lenalidomide_maintenance', defaults={'title': 'Lenalidomide maintenance'})[0],
        component=TherapyComponent.objects.get(code='unclassified_drug'))

    result = exposure(
        prior_therapy='One line', first_line_therapy='dex',
        supportive_therapies=[{'therapy': 'lenalidomide_maintenance', 'date': None}])

    assert with_verdict(result, EXPOSED) == {'lenalidomide', 'imid'}
    assert with_verdict(result, NEVER_EXPOSED) == set()


@pytest.mark.parametrize('column,understood', [
    ({'therapy_0': 'kd', 'date_0': '2024-01-01'}, True),
    ({'therapy_0': 'kd', 'therapy0': 'dpd'}, False),
    ({'therapy_0': 'kd', 'note': 'dpd'}, False),
    ({'therapy_0': 'kd', 'therapy_00': 'dex'}, False),
    ({'therapy_0': 'kd', 'therapy_1': ['dpd']}, False),
    ({'therapy_0': 'kd', 'date_1': '2024-01-01'}, False),
], ids=['readable', 'unindexed-key', 'foreign-key', 'colliding-index', 'unreadable-row',
        'date-only-row'])
def test_a_sparse_later_column_closes_the_history_only_when_all_of_it_is_read(
        vocabulary, column, understood):
    result = exposure(
        prior_therapy=MANY, therapy_lines_count=3, first_line_therapy='dex',
        second_line_therapy='dex', later_therapies=column)

    assert bool(with_verdict(result, NEVER_EXPOSED)) is understood
    if 'therapy_00' not in column:
        assert result['carfilzomib'] == EXPOSED


#: Independent of the helper's code tables: generic and brand names as printed.
DRUG_NAMES = {
    'lenalidomide': 'lenalidomide|revlimid', 'pomalidomide': 'pomalidomide|pomalyst',
    'thalidomide': 'thalidomide|thalomid', 'bortezomib': 'bortezomib|velcade',
    'carfilzomib': 'carfilzomib|kyprolis', 'ixazomib': 'ixazomib|ninlaro',
    'daratumumab': 'daratumumab|darzalex', 'isatuximab': 'isatuximab|sarclisa',
}


def test_no_loader_regimen_rules_out_a_drug_its_name_lists():
    """Every myeloma option the loader seeds, read by its name and drug list."""
    mapper = TherapiesMapper()
    data = mapper.data()
    lines = {*mapper.first_line_mm(), *mapper.second_line_mm(), *mapper.later_therapy_mm()}
    supportive = set(mapper.supportive_mm())
    seeded = set(Therapy.objects.values_list('code', flat=True))
    assert lines | supportive <= seeded

    wrong, closed_regimens, naming_regimens = {}, 0, 0
    for code in sorted(lines | supportive):
        text = ' '.join([data[code]['name'], *data[code]['drugs']])
        named = {drug.code for drug in REFRACTORY_DRUGS
                 if re.search(rf'\b({DRUG_NAMES[drug.code]})\b', text, re.IGNORECASE)}
        named |= {drug.drug_class for drug in REFRACTORY_DRUGS if drug.code in named}
        histories = []
        if code in lines:
            histories.append({'prior_therapy': 'One line', 'first_line_therapy': code})
        if code in supportive:
            histories.append({
                'prior_therapy': 'None', 'supportive_therapies': [{'therapy': code, 'date': None}]})
        for history in histories:
            result = exposure(**history)
            if with_verdict(result, EXPOSED) != named or with_verdict(result, NEVER_EXPOSED) & named:
                wrong[code] = (named, result)
            closed_regimens += bool(with_verdict(result, NEVER_EXPOSED))
            naming_regimens += bool(named)

    assert wrong == {}
    # The comparison must not pass because nothing was read.
    assert naming_regimens >= 19
    assert closed_regimens >= 20


def test_query_count_does_not_grow_with_the_history(vocabulary, django_assert_num_queries):
    with django_assert_num_queries(3):
        exposure(
            prior_therapy=MANY, therapy_lines_count=4, first_line_therapy='vrd',
            second_line_therapy='kd',
            later_therapies=[{'therapy': 'dpd', 'date': None}, {'therapy': 'dex', 'date': None}])
