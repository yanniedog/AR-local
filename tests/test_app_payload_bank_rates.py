from copy import deepcopy
import json
from app_payload_bank_rates import embed_bank_rate_history
from app_payload_bank_rates import attach_history, latest_tier_move, movement_fraction, rate_fraction, rate_percent


def row(rate, **extra):
    return dict(provider='Alpha', product_key='a', product_name='Loan', rate=rate, rate_type='VARIABLE', **extra)


def core(rows):
    return {'run_date': '2026-09-22', 'sections': {
        section: {'rates': rows if section == 'Mortgage' else []}
        for section in ('Mortgage', 'Savings', 'TD')}}


def test_exact_tiers_rle_zero_missing_dates_and_duplicates():
    current = core([row('0.06'), row('0.07')])
    observed = [('2026-09-19', {'Mortgage': [row('0'), row('0.02'), row('0.9', account_class='non_standard')]}),
                ('2026-09-20', {'Mortgage': [row('0'), row('0.02')]}),
                ('2026-09-22', {'Mortgage': [row('0.06'), row('0.07')]})]
    attach_history(current, observed, ['2026-09-19', '2026-09-20', '2026-09-21', '2026-09-22'])
    assert current['bank_rate_history']['row_tiers']['Mortgage'] == [0, 0]
    assert all('bank_rate_tier' not in r for r in current['sections']['Mortgage']['rates'])
    assert current['bank_rate_history']['sections']['Mortgage'] == [[[0, 2, [0.0, 2.0]], [3, 1, [6.0, 7.0]]]]


def test_decimal_move_endpoints_preserve_suncorp_maturity_prices():
    # Suncorp Bank's 24-month term deposit, 17 and 18 December 2026.
    dates = ['2026-12-17', '2026-12-18']
    spans = [[0, 1, [5.5]], [1, 1, [5.2]]]
    assert latest_tier_move(dates, spans, 5.2) == [dates[0], 0.055, dates[1], 0.052]
    assert movement_fraction(5.2) != 5.2 / 100
    assert movement_fraction(0.0) == 0
    assert movement_fraction(0.45) == 0.0045
    assert movement_fraction(6.890000000000001) == 0.06890000000000001


def test_high_precision_source_rate_survives_writer_movement_generation():
    days = ['2026-12-16', '2026-12-17', '2026-12-18']
    key = 'Suncorp|td|24m'
    high = '0.052000000000000005'
    assert rate_percent(high) == 5.2
    assert rate_fraction(high) == 0.052000000000000005
    assert rate_fraction('5.2000000000000005') == 0.052000000000000005

    def td_row(rate):
        return {**row(rate), 'provider': 'Suncorp', 'product_key': key, 'product_name': 'TD', 'rate_index': 1}

    target = core([])
    target['sections']['TD']['rates'] = [td_row(high)]
    observations = [
        (days[0], {'TD': [td_row('0.055')]}),
        (days[1], {'TD': [td_row(high)]}),
        (days[2], {'TD': [td_row(high)]}),
    ]
    attach_history(target, observations, days)
    assert target['exact_rate_moves']['TD'][key][1] == [days[0], 0.055, days[1], 0.052000000000000005]

    drifted = deepcopy(target)
    drifted['sections']['TD']['rates'] = [td_row('0.052')]
    attach_history(drifted, observations[:2] + [(days[2], {'TD': [td_row('0.052')]})], days)
    assert drifted['exact_rate_moves']['TD'] == {}


def test_history_percentage_scales_source_decimals_without_rounding_rates():
    assert rate_percent('0.0689') == rate_percent(0.0689) == rate_percent('6.89') == 6.89
    assert rate_percent('0.06890000000000001') == 6.890000000000001
    assert rate_percent('4.5e-3') == 0.45
    assert rate_percent('1') == 100
    assert rate_percent('0') == 0
    for invalid in (None, False, '', 'NaN', 'Infinity', '-0.01', '1e999'):
        assert rate_percent(invalid) is None


def test_changed_attributes_break_membership_and_sections_stay_separate():
    current = core([row('0.06')])
    current['sections']['Savings']['rates'] = [row('0.03')]
    attach_history(current, [('2026-09-21', {'Mortgage': [row('0.99', product_id='other')], 'Savings': [row('3')]})], ['2026-09-21', '2026-09-22'])
    assert current['bank_rate_history']['sections']['Mortgage'] == [[]]
    assert current['bank_rate_history']['sections']['Savings'] == [[[0, 1, [3.0]]]]


def test_observation_metadata_is_not_tier_identity_and_output_is_deterministic():
    first = core([row('0.06', last_updated='today', rate_index=9)])
    second = deepcopy(first)
    days = [('2026-09-21', {'Mortgage': [row('0.05', last_updated='yesterday', rate_index=1)]})]
    for value in (first, second):
        attach_history(value, days, ['2026-09-21', '2026-09-22'])
    assert first == second
    assert first['bank_rate_history']['sections']['Mortgage'] == [[[0, 1, [5.0]]]]


def test_export_packaging_keeps_missing_days_and_rejects_other_rate_families(tmp_path):
    current = core([row('0.06')])
    for day in ('2026-09-20', '2026-09-22'):
        folder = tmp_path / 'dashboard-cache' / day
        folder.mkdir(parents=True)
        rates = [dict(row('0.05'), dataset='Mortgage', rate_family='lending'),
                 dict(row('0.99'), dataset='Mortgage', rate_family='deposit')]
        (folder / 'banks.json').write_text(json.dumps({'rates': rates}))
    embed_bank_rate_history(current, tmp_path)
    assert current['bank_rate_history']['run_dates'] == ['2026-09-20', '2026-09-21', '2026-09-22']
    assert current['bank_rate_history']['sections']['Mortgage'] == [[[0, 1, [5.0]], [2, 1, [5.0]]]]


def test_income_plus_movements_match_each_published_term():
    # Selected fields from the 23–28 November 2026 Income Plus archive.
    rows = [{'product_key': 'Australian Military Bank|3b2158a8-34ee-4cb2-870d-1b741ad6e77e|TERM_DEPOSITS|Income Plus', 'rate_index': 9, 'rate': '0.056', 'term': 'P6M', 'interest_payment': 'at_maturity', 'balance_min': '1000'}, {'product_key': 'Australian Military Bank|3b2158a8-34ee-4cb2-870d-1b741ad6e77e|TERM_DEPOSITS|Income Plus', 'rate_index': 10, 'rate': '0.055', 'term': 'P12M', 'interest_payment': 'monthly', 'balance_min': '1000'}]
    days = [f"2026-11-{day}" for day in range(23, 29)]
    current = {"run_date": days[-1], "sections": {s: {"rates": rows if s == "TD" else []}
                                                 for s in ("Mortgage", "Savings", "TD")}}
    old = [dict(rows[0], rate="0.0535"), dict(rows[1], rate="0.053")]
    observations = [(day, {"TD": rows if day != days[0] else old}) for day in days]
    attach_history(current, observations, days)
    moves = current["exact_rate_moves"]["TD"][rows[0]["product_key"]]
    assert moves[9][:3] == [days[0], 0.0535, days[1]]
    assert moves[10] == [days[0], 0.053, days[1], 0.055]
    # Retain the real change on the 24th, then omit the 25th.
    attach_history(current, observations[:2] + observations[3:], days)
    assert current["exact_rate_moves"]["TD"] == {}
