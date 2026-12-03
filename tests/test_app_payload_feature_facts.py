import copy
import json

import pytest

from app_payload_details import build_details
from app_payload_feature_facts import feature_facts
from cdr_clean_export import detail_json


def supports(facts, code):
    selected = [f for f in facts if f['canonicalKey'] == 'feature.' + code.lower()]
    return bool(selected) and all(f.get('value') is True and f['unit'] == 'boolean' for f in selected)


def test_unqualified_structured_feature_reaches_details_without_changing_source():
    record = {'features': [{'featureType': 'OFFSET'}, {'featureType': 'REDRAW'}]}
    saved = copy.deepcopy(record)
    detail = build_details([{'product_key': 'p', 'details_json': record}])['p']
    assert supports(detail['facts'], 'OFFSET') and supports(detail['facts'], 'REDRAW')
    assert detail['features'] == [{'label': 'OFFSET'}, {'label': 'REDRAW'}]
    assert record == saved
    assert detail['facts'] == feature_facts(record, 'p')
    assert feature_facts(record, 'different-product') != detail['facts']


def test_named_debit_card_and_bpay_keep_structured_declarations_and_reject_extra_conditions():
    # Actual CDR feature entries shared by Teachers Mutual and Firefighters Mutual.
    features = [{'featureType': 'CARD_ACCESS', 'additionalValue': 'Visa Debit with payWave'},
                {'featureType': 'BILL_PAYMENT', 'additionalValue': 'BPAY'},
                {'featureType': 'UNLIMITED_TXNS'}, {'featureType': 'NPP_PAYID'}]
    codes = [item['featureType'] for item in features]
    def result(record):
        return build_details([{'product_key': 'deposit', 'details_json': record}])['deposit']['facts']
    assert all(supports(result({'features': features}), code) for code in codes)
    for extra in ({'additionalInfo': 'Age 16 or above'}, {'additionalInfoUri': 'https://bank.example/terms'},
                  {'additionalValue': 'Visa Debit with payWave if eligible'}, {'futureScope': 'adults'}):
        qualified = [dict(features[0], **extra), *features[1:]]
        assert not supports(result({'features': qualified}), 'CARD_ACCESS')
    assert not supports(result({'features': features, 'description': 'Debit cards restricted to adults'}), 'CARD_ACCESS')
    assert not supports(result({'features': features, 'effectiveTo': '2027-01-01'}), 'BILL_PAYMENT')
    assert not supports(result({'features': [*features, {'featureType': 'BILL_PAYMENT', 'additionalInfo': 'Fee applies'}]}), 'BILL_PAYMENT')


@pytest.mark.parametrize(('label', 'method'), [
    ('Visa Debit with payWave', 'Visa Debit'),
    ('Visa Debit with payWave', 'payWave'),
    ('Debit Mastercard', 'Debit Mastercard'),
    ('Debit Mastercard', 'Mastercard'),
    ('Visa Debit', 'Visa'),
])
def test_card_method_named_in_qualifying_prose_stays_unknown_in_both_projections(label, method):
    from app_payload_product_criteria import scoped_feature_facts

    record = json.loads(detail_json({
        'description': f'{method} is only available to customers aged 16 or over.',
        'features': [{'featureType': 'CARD_ACCESS', 'additionalValue': label},
                     {'featureType': 'BILL_PAYMENT', 'additionalValue': 'BPAY'}],
    }))
    primary = build_details([{'product_key': 'p', 'details_json': record}])['p']['facts']
    for facts in (primary, scoped_feature_facts(record, 'p')):
        assert not supports(facts, 'CARD_ACCESS')
        assert supports(facts, 'BILL_PAYMENT')


@pytest.mark.parametrize('record', [
    {}, {'features': None}, {'features': {}}, {'features': [None, 'OFFSET', {}]},
    {'features': [{'featureType': 'offset'}]},
    {'description': 'An offset account is available.'},
    {'features': [{'featureType': 'OFFSET', 'additionalInfo': 'Variable loans only'}]},
    {'features': [{'featureType': 'OFFSET', 'additionalValue': '100%'}]},
    {'features': [{'featureType': 'OFFSET', 'futureScopeField': ['fixed']}]},
    {'features': [{'featureType': 'OFFSET'}], 'effectiveFrom': '2099-01-01'},
    {'features': [{'featureType': 'OFFSET'}], 'effectiveTo': '2000-01-01'},
    {'features': [{'featureType': 'OFFSET'}], 'description': 'No offset account is available.'},
    {'features': [{'featureType': 'OFFSET'}, {'featureType': 'OFFSET', 'additionalInfo': 'Fixed only'}]},
    {'features': [{'featureType': 'OFFSET'}], 'lendingRates': [{'additionalInfo': 'No offset facility'}]},
    {'features': [{'featureType': 'OFFSET'}], 'description': 'Offset is available for variable loans only.'},
    {'features': [{'featureType': 'OFFSET'}], 'sourceDocuments': [{'sourcePath': '/features/0/additionalInfoUri', 'url': 'https://example.com/terms'}]},
    {'features': [{'featureType': 'OFFSET'}], 'description': 'Offsets apply to variable loans only.'},
], ids=['missing', 'null', 'object', 'malformed-items', 'bad-code', 'text-only',
        'conditional', 'parameterized', 'unknown-scope', 'future', 'expired',
        'contradiction', 'mixed-scope', 'nested-contradiction', 'narrative-scope', 'linked-scope', 'plural-scope'])
def test_unknown_negative_or_conditional_evidence_cannot_grant_match(record):
    assert not supports(feature_facts(record, 'p'), 'OFFSET')


def test_unknown_stays_unknown_and_other_features_keep_their_scope():
    record = {'features': [{'featureType': 'OFFSET', 'additionalInfo': 'Variable only'},
                           {'featureType': 'REDRAW'}]}
    facts = feature_facts(record, 'p')
    offset = next(f for f in facts if f['sourceType'] == 'OFFSET')
    assert 'value' not in offset and offset['condition'] == 'Variable only'
    assert supports(facts, 'REDRAW')
    detail = build_details([{'product_key': 'p', 'details_json': json.dumps(record)}])['p']
    assert detail['features'][0]['info'] == 'Variable only'


def test_feature_projection_does_not_add_numeric_or_executable_terms():
    record = {'features': [{'featureType': 'OFFSET'}],
              'lendingRates': [{'lendingRateType': 'VARIABLE', 'rate': '0.0599'}],
              'fees': [{'feeType': 'PERIODIC', 'amount': '10.00'}]}
    assert {f['kind'] for f in feature_facts(record, 'p')} == {'feature'}


@pytest.mark.parametrize('description', [None, 'A home loan.'])
def test_summary_condition_vetoes_structured_feature_even_with_other_detail_text(description):
    record = {'features': [{'featureType': 'OFFSET'}], 'description': description}
    product = {'product_key': 'p', 'details_json': record,
               'description': 'Offsets apply to variable loans only.'}
    saved = copy.deepcopy(product)
    detail = build_details([product])['p']
    assert not supports(detail['facts'], 'OFFSET')
    assert product == saved


@pytest.mark.parametrize('references', ['text', {}, [None], [{}],
    [{'url': 1, 'sourcePath': '/features/0', 'relation': 'supporting'}],
    [{'url': 'javascript:alert(1)', 'sourcePath': '/features/0', 'relation': 'supporting'}],
    [{'url': 'https://example.com/', 'sourceUrl': 'https://other.example.com/', 'sourcePath': '/features/0', 'relation': 'supporting'}],
    [{'url': 'https://example.com', 'sourcePath': '/features/0', 'relation': 'supporting', 'label': {}}]])
def test_malformed_references_refuse_packaging_instead_of_crashing_mobile(references):
    with pytest.raises(ValueError, match='invalid_source_document'):
        build_details([{'product_key': 'p', 'details_json': {'sourceDocuments': references}}])


@pytest.mark.parametrize('code,description', [
    ('NPP_PAYID', 'PayID is available only to eligible accounts'),
    ('NPP_PAYID', 'Osko requires an eligible account'),
    ('NPP_PAYID', 'PayIDs are available only to eligible customers'),
    ('CASHBACK_OFFER', 'Cashback is available only to refinancers'),
    ('UNLIMITED_TXNS', 'Unlimited transactions apply only to package customers'),
    ('FREE_TXNS', 'Free transactions apply only to package customers'),
    ('CARD_ACCESS', 'Debit card available to adults only'),
    ('CARD_ACCESS', 'Withdrawals at ATMs are subject to fees'),
    ('BILL_PAYMENT', 'BPAY available to Australian residents only'),
    ('DIGITAL_BANKING', 'Online banking requires registration'),
    ('NOTIFICATIONS', 'Alerts require an Australian mobile number'),
    ('GUARANTOR', 'Guarantors must own Australian property'),
    ('OVERDRAFT', 'Overdrafts are subject to approval'),
])
def test_natural_language_alias_cannot_grant_unassessed_feature(code, description):
    record = {'features': [{'featureType': code}]}
    assert supports(feature_facts(record, 'p'), code)
    assert not supports(feature_facts(record, 'p', description), code)


def test_feature_reference_without_original_mapping_cannot_grant_any_feature():
    record = {'features': [None, {'featureType': 'OFFSET'}, {'featureType': 'DIGITAL_BANKING'}],
              'sourceDocuments': [{'sourcePath': '/features/1/additionalInfoUri'}]}
    facts = feature_facts(record, 'p')
    assert not supports(facts, 'OFFSET')
    assert not supports(facts, 'DIGITAL_BANKING')


@pytest.mark.parametrize('pointer', ['/features', '/features/x/url', '/features/100/url',
                                      '/features/' + '9' * 5000 + '/url'])
def test_ambiguous_feature_reference_stays_conservative(pointer):
    record = {'features': [{'featureType': 'OFFSET'}],
              'sourceDocuments': [{'sourcePath': pointer}]}
    assert not supports(feature_facts(record, 'p'), 'OFFSET')


@pytest.mark.parametrize('removed', [None, {}, '', {'additionalInfoUri': 'https://example.com/other'}])
def test_actual_cleaner_compaction_does_not_reassign_linked_applicability(removed):
    raw = {'features': [removed, {'featureType': 'OFFSET',
                                 'additionalInfoUri': 'https://example.com/offset'},
                        {'featureType': 'DIGITAL_BANKING'}]}
    cleaned = detail_json(raw)
    assert len(json.loads(cleaned)['features']) == 2
    detail = build_details([{'product_key': 'p', 'details_json': cleaned}])['p']
    assert not supports(detail['facts'], 'OFFSET')
    # A source-only removed entry owns an unmapped reference. The other cases
    # have one mapped reference belonging only to OFFSET.
    orphan = isinstance(removed, dict) and bool(removed.get('additionalInfoUri'))
    assert supports(detail['facts'], 'DIGITAL_BANKING') == (not orphan)
    assert any(ref['sourcePath'] == '/features/1/additionalInfoUri' for ref in detail['sourceDocuments'])
    assert detail['features'] == [{'label': 'OFFSET'}, {'label': 'DIGITAL_BANKING'}]


@pytest.mark.parametrize('paths', [
    {}, {'/features/0': '/features/0', '/features/1': '/features/0'},
    {'/features/0': '/features/1', '/features/1': '/features/0'},
    {'/features/0': '/features/x', '/features/1': '/features/1'},
])
def test_incomplete_or_ambiguous_feature_map_keeps_link_scope_unknown(paths):
    record = {'features': [{'featureType': 'BILL_PAYMENT', 'additionalValue': 'BPAY'},
                           {'featureType': 'CARD_ACCESS', 'additionalValue': 'Visa Debit Card'}],
              '_sourcePaths': paths, 'sourceDocuments': [{'sourcePath': '/features/1/additionalInfoUri'}]}
    facts = feature_facts(record, 'p')
    assert not supports(facts, 'BILL_PAYMENT') and not supports(facts, 'CARD_ACCESS')


@pytest.mark.parametrize('field', ['additionalInfo~2Uri', 'unknown', 'additionalInfoUri/nested', 'additionalInfoUri~0'])
def test_unrecognised_document_fields_cannot_narrow_a_veto(field):
    record = {'features': [{'featureType': 'BILL_PAYMENT', 'additionalValue': 'BPAY'}, {'featureType': 'CARD_ACCESS'}],
              '_sourcePaths': {'/features/0': '/features/0', '/features/1': '/features/1'},
              'sourceDocuments': [{'sourcePath': f'/features/1/{field}'}]}
    assert not supports(feature_facts(record, 'p'), 'BILL_PAYMENT')


def test_named_feature_id_matches_the_primary_detail_in_the_same_edition():
    from app_payload_product_criteria import scoped_feature_facts
    record = json.loads(detail_json({'features': [{'featureType': 'BILL_PAYMENT', 'additionalValue': 'BPAY'}]}))
    detail = build_details([{'product_key': 'p', 'details_json': record}])['p']
    optional = scoped_feature_facts(record, 'p')
    assert optional == [dict(detail['facts'][0], sourcePath='/features/0', sourcePathBasis='raw-cdr')]
    assert supports(optional, 'BILL_PAYMENT')
