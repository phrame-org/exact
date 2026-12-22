"""Native transport/presentation of package results; NOT another clinical engine.

There is deliberately no production resolver yet. #662 must supply verified
publication/evidence and person/scope binding. The flag defaults off; enabling
it without a server-owned resolver fails closed rather than running legacy.
"""
from collections import Counter

from django.conf import settings
from django.utils.module_loading import import_string
from rest_framework.exceptions import APIException

from exact_matching.contracts import ContractError
from exact_matching.request_evaluation import RequestEvaluation, RESULT_SCHEMA
from exact_matching.patient_info.configs import USER_TO_TRIAL_ATTRS_MAPPING
from exact_matching.trial_details.configs import (
    SUBFORM_ATTRS_MAPPING, TRI_BOOLEAN_OPTIONS, TRI_BOOLEAN_PATIENT_ATTRS,
)
from trials.services.attribute_names import AttributeNames


class TypedMatchingUnavailable(APIException):
    status_code = 503
    default_detail = 'Typed matching context is unavailable.'
    default_code = 'typed_matching_unavailable'


def load_resolver():
    """Return the configured resolver callable, or raise ``ContractError``.

    Shared by the request path and the readiness command so both agree on what
    "installed" means: an empty value is ``typed_matching_unavailable``; a
    dotted path that does not import, or a non-callable object, is
    ``trusted_resolver_configuration``.
    """
    resolver = getattr(settings, 'EXACT_TYPED_MATCHING_RESOLVER', None)
    if not resolver:
        raise ContractError('typed_matching_unavailable')
    if isinstance(resolver, str):
        try:
            resolver = import_string(resolver)
        except (ImportError, AttributeError) as error:
            raise ContractError('trusted_resolver_configuration') from error
    if not callable(resolver):
        raise ContractError('trusted_resolver_configuration')
    return resolver


def resolve_evaluation(request, patient_info):
    # One public flag for the non-therapy criteria. EXACT_TYPED_MATCHING_ENABLED
    # remains the internal name for existing callers/tests.
    if not (getattr(settings, 'EXACT_OMOP_CRITERIA', False)
            or getattr(settings, 'EXACT_TYPED_MATCHING_ENABLED', False)):
        return None
    store = getattr(request, '_request', request)
    holder = getattr(store, '_exact_typed_evaluation', None)
    if holder is not None:
        if isinstance(holder[0], APIException):
            raise holder[0]
        if not holder[0].is_bound_to(patient_info):
            failure = TypedMatchingUnavailable({'code': 'request_patient_binding'})
            store._exact_typed_evaluation = (failure,)
            raise failure
        return holder[0]
    try:
        # A missing resolver is the flag's own fail-closed state, not a
        # missing patient: keep the two reasons distinct.
        resolver = load_resolver()
        if patient_info is None:
            raise ContractError('trusted_context_unavailable')
        evaluation = resolver(request, patient_info)
        if not isinstance(evaluation, RequestEvaluation) or not evaluation.is_bound_to(patient_info):
            raise ContractError('request_patient_binding')
    except ContractError as error:
        failure = TypedMatchingUnavailable({'code': str(error)})
        store._exact_typed_evaluation = (failure,)
        raise failure from error
    store._exact_typed_evaluation = (evaluation,)
    return evaluation


def evaluate(evaluation, trials):
    try:
        return evaluation.evaluate(trials)
    except ContractError as error:
        raise TypedMatchingUnavailable({'code': str(error)}) from error


def attribute_counts(trials, evaluation):
    return dict(Counter(attr for row in trials for attr in evaluation.result_for(row.pk).missing_attributes))


def missing_attributes(result, counts, patient_info=None, trial=None):
    """Same host keys, only answerable unknowns. No system row becomes a question.

    cb#5986: an explicit qualitative answer (No) is complete even though its
    verdict is `patient_unknown`; the evaluation already records that in
    `result.missing_attributes`. `patient_info` is accepted for older callers
    and ignored — the result is bound to the evaluation's patient snapshot.
    """
    names = result.missing_attributes
    if result.actionable_missing is None:
        # Hand-built result (tests, hosts): no snapshot was recorded, so apply
        # the same rule here.
        from exact_matching.user_to_trial_attrs_mapper import answered_false_is_not_missing
        names = answered_false_is_not_missing(names, patient_info)
    rows = []
    for name in names:
        meta = USER_TO_TRIAL_ATTRS_MAPPING[name]
        if meta.get('type') == 'or_min_max_value':
            if trial is not None:
                from exact_matching.user_to_trial_attrs_mapper import UserToTrialAttrsMapper
                rows.extend(UserToTrialAttrsMapper().potential_attrs_for_trial(
                    trial, {name: counts.get(name, 0)}, patient_info=patient_info))
                continue
            # Without a trial, at least name the answerable source inputs
            # rather than the computed pair that has no patient column.
            for source in meta.get('attrs_to_compute', ()):
                rows.append({
                    'trialAttributeName': AttributeNames.get_by_snake_case(
                        meta['attr_min']),
                    'userAttributeName': AttributeNames.get_by_snake_case(source),
                    'userAttributeTitle': AttributeNames.humanize(
                        AttributeNames.get_by_snake_case(source)),
                    'count': counts.get(name, 0),
                })
            continue
        attr = meta['attr']
        rows.append({
            'trialAttributeName': AttributeNames.get_by_snake_case(
                attr[0] if isinstance(attr, list) else attr),
            'userAttributeName': AttributeNames.get_by_snake_case(name),
            'userAttributeTitle': AttributeNames.humanize(
                AttributeNames.get_by_snake_case(name)),
            'count': counts.get(name, 0),
        })
    return rows


def details(evaluation, trial, template=None):
    """Both native templates avoid legacy typed reads and select/empty suppression.

    Source metadata is resolved by patient attribute first, field-keyed fallback
    second. No new code-to-concept conversion or display-value clinical inference.
    This versioned payload carries no guessed patient values for native operands.
    """
    result = evaluation.result_for(trial.pk)
    predicates = {item['field']: item for item in evaluation.predicates_for(trial.pk)}
    fields = {item.field: item for item in result.criteria}
    rows = []
    for item in result.attributes:
        meta = USER_TO_TRIAL_ATTRS_MAPPING[item.attribute]
        sources = SUBFORM_ATTRS_MAPPING.get(item.attribute)
        if sources is None and meta.get('type') == 'or_min_max_value':
            sources = next(
                (SUBFORM_ATTRS_MAPPING[meta[name]]
                 for name in ('attr_min', 'attr_max')
                 if meta.get(name) in SUBFORM_ATTRS_MAPPING),
                None,
            )
        if sources is None:
            sources = next((SUBFORM_ATTRS_MAPPING[name] for name in item.fields
                            if name in SUBFORM_ATTRS_MAPPING), meta.get('attrs_to_compute', ()))
        if callable(sources):
            sources = sources(evaluation.patient_info)
        sources = tuple(sources)
        if item.fields:
            requirement = {name: predicates[name]['native'] for name in item.fields}
        else:
            names = meta['attr'] if isinstance(meta['attr'], list) else [meta['attr']]
            # Present the existing scalar bounds without reading/recomputing a
            # migrated patient value or invoking a second matcher.
            if meta['type'] in ('min_value', 'max_value', 'min_max_value',
                                'or_min_max_value'):
                if meta['type'] == 'or_min_max_value':
                    names = [meta['attr_min'], meta['attr_max']]
                else:
                    names = [meta.get('attr_' + bound, str(meta['attr']) + '_' + bound)
                             for bound in ('min', 'max')
                             if meta['type'] == 'min_max_value'
                             or meta['type'].startswith(bound)]
            requirement = {name: getattr(trial, name, None) for name in names}
        # cb#5986: the qualitative adequacy answers are direct scalars on the
        # patient snapshot, not native operands needing reverse translation.
        # Every other typed row keeps the deliberate `uvalue: None`.
        # #788: they are tri-state (Yes / No / Unknown), so the row carries CB's
        # `tri_boolean` type and its Yes/No/Unknown options rather than
        # `boolean` with no options — a consumer drawing a control from `utype`
        # would otherwise show a Yes/No switch for an Unknown answer.
        qualitative = item.attribute in TRI_BOOLEAN_PATIENT_ATTRS
        rows.append({'name': AttributeNames.get_by_snake_case(item.attribute),
                     'ufield': AttributeNames.get_by_snake_case(item.attribute),
                     'label': AttributeNames.humanize(AttributeNames.get_by_snake_case(item.attribute)),
                     'type': 'json', 'ureadonly': bool(meta.get('is_computed_value') or sources),
                     'uvalue': getattr(evaluation.patient_info, item.attribute, None)
                     if qualitative else None,
                     'utype': 'tri_boolean' if qualitative else 'json',
                     'uoptions': list(TRI_BOOLEAN_OPTIONS) if qualitative else None,
                     'value': requirement,
                     'matchingType': {'satisfied': 'matched', 'unconstrained': 'matched',
                                      'violated': 'not_matched', 'patient_unknown': 'unknown'}.get(item.status, item.status),
                     'evaluationStatus': item.status, 'reasons': list(item.reasons),
                     'dependencies': list(sources),
                     'subform_details': [{'name': AttributeNames.get_by_snake_case(name),
                                          'label': AttributeNames.humanize(AttributeNames.get_by_snake_case(name))}
                                         for name in sources],
                     'criteria': [{'field': name, 'status': fields[name].status,
                                   'reasons': list(fields[name].reasons)} for name in item.fields]})
    general = [{'name': 'matchScore', 'type': 'string', 'ureadonly': True,
                'value': result.score, 'uvalue': result.score, 'matchingType': result.status}]
    output = {'general': general, 'trialEligibilityAttributes': rows}
    if template == 'all_attributes_in_groups':
        # This is explicitly versioned native metadata, not legacy code labels.
        output['eligibility'] = rows
    return {'schema': RESULT_SCHEMA, 'details': output,
            'group_names': [{'value': 'eligibility', 'label': 'Eligibility'}]}
