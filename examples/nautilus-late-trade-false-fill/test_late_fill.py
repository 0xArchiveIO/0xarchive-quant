from decimal import Decimal

import pytest

import late_fill as lf
from book import Book, GapError
from match import scan

T = '2026-12-20T12:00:01.000Z'


def book(*rows):
    return Book.from_snapshot([dict(oid=o, side=s, price=p, size=z) for o, s, p, z in rows])


def legs(trade_id=1, oid=7, size='8', price='100', maker='B', bn=11, extra=None):
    taker = 'A' if maker == 'B' else 'B'
    base = dict(coin='BTC', symbol='BTC', trade_id=trade_id, bn=bn, price=price, size=size,
                timestamp=T, block_time=T)
    return [dict(base, order_id=oid, event_index=1, crossed=False, side=maker),
            dict(base, order_id=99, event_index=2, crossed=True, side=taker)] + (extra or [])


def diff(seq, oid, kind, size, price='100', side='B', block=11):
    return dict(coin='BTC', timestamp=T, block_number=block, seq=seq, oid=oid, side=side,
                price=price, diff_type=kind, new_size=size)


def start():
    return book((7, 'B', '100', '10'), (8, 'B', '99', '5'), (9, 'A', '101', '4'))


def test_selects_clean_execution():
    counts, eligible, _, _ = scan(start(), legs(), [diff(0, 7, 'update', '2')])
    assert (counts['a'], counts['b'], counts['c'], counts['d']) == (1, 1, 1, 1)
    e, = eligible
    assert (e['before'], e['after'], e['size'], e['late_excess']) == (10, 2, 8, 6)
    assert lf.choose(eligible) is e


def test_extra_event_at_level_is_rejected():
    rows = [diff(0, 7, 'update', '2'), diff(1, 55, 'new', '3')]
    counts, eligible, _, _ = scan(start(), legs(), rows)
    assert (counts['b'], counts['c'], eligible) == (1, 0, [])


def test_reduction_must_equal_trade_size():
    counts, eligible, _, _ = scan(start(), legs(), [diff(0, 7, 'update', '1')])
    assert counts['b'] == 0 and eligible == []


def test_level_not_larger_than_trade_is_rejected():
    b = book((7, 'B', '100', '8'), (9, 'A', '101', '4'))
    counts, eligible, _, _ = scan(b, legs(), [diff(0, 7, 'remove', None)])
    assert counts['c'] == 1 and counts['d'] == 0 and eligible == []


def test_single_legs_are_not_candidates_and_bad_pairs_raise():
    single = legs()[:1] + legs(trade_id=2)[1:]
    counts, eligible, _, _ = scan(start(), single, [diff(0, 7, 'update', '2')])
    assert counts['a'] == 0 and counts['single_legs'] == 2 and eligible == []
    bad = legs()
    bad[1]['side'] = bad[0]['side']
    with pytest.raises(GapError):
        scan(start(), bad, [diff(0, 7, 'update', '2')])


def test_choose_skips_executions_without_excess():
    b = book((7, 'B', '100', '100'), (9, 'A', '101', '4'))
    _, eligible, _, _ = scan(b, legs(), [diff(0, 7, 'update', '92')])
    assert eligible and eligible[0]['late_excess'] == 0 and lf.choose(eligible) is None


def test_levels_aggregate_and_include_target():
    b = book((1, 'B', '100', '3'), (2, 'B', '100', '4'), (3, 'A', '101', '1'))
    rows = lf.case_levels(b, ('B', Decimal('100')))
    assert ('B', Decimal('100'), Decimal('7')) in rows and len(rows) == 2


def test_block_gaps_skip_same_millisecond():
    gaps, stats = lf.block_gaps({1: 100, 2: 100, 3: 170, 4: 240})
    assert gaps == [70, 70] and stats == dict(positive_gaps=2, equal_time_pairs=1, missing_block_numbers=0)


def test_block_gaps_reject_backwards_time_and_count_missing_blocks():
    with pytest.raises(GapError):
        lf.block_gaps({1: 100, 2: 90})
    assert lf.block_gaps({1: 100, 4: 170})[1]['missing_block_numbers'] == 2


def test_delays_round_half_up_and_keep_exact_median():
    import pipeline as pl
    delays, stats = pl.delays_ns({1: 0, 2: 69, 3: 139, 4: 208})   # gaps 69, 70, 69 -> median 69
    assert delays == {'1ms': 1_000_000, 'block': 69_000_000} and stats['median_ms'] == '69'
    delays, stats = pl.delays_ns({1: 0, 2: 69, 3: 139})            # gaps 69, 70 -> median 69.5
    assert stats['median_ms'] == '69.5' and delays['block'] == 70_000_000
    assert pl.delays_ns({1: 5, 2: 5}) [0] is None


def test_day_must_be_a_plain_date():
    for bad in ('2026-12-20T00:00', '20261220', '2026-12-20 ', 20261220, '2026-13-01'):
        with pytest.raises(ValueError):
            lf.day_window(bad)


def test_only_btc_is_accepted():
    lf.require_btc('BTC')
    with pytest.raises(ValueError):
        lf.require_btc('ETH')


def test_choose_negative_prefers_zero_excess_with_room():
    rows = [dict(late_excess=Decimal(0), after=Decimal(1), size=Decimal(2)),
            dict(late_excess=Decimal(0), after=Decimal(5), size=Decimal(2)), dict(late_excess=Decimal(3))]
    assert lf.choose_negative(rows) is rows[1]
    assert lf.choose_negative([]) is None and lf.choose([]) is None


def test_two_targets_in_one_block_and_eleventh_level():
    import pipeline as pl
    from copy import deepcopy
    rows = [('B', Decimal(100 - i), Decimal(1)) for i in range(11)]
    b = book(*[(i + 1, 'B', str(100 - i), '1') for i in range(11)], (50, 'A', '101', '4'))
    data = dict(book=b, diffs=[diff(0, 1, 'update', '2', price='100', block=11)])
    picks = [dict(block=11, maker='B', price=Decimal('100')), dict(block=11, maker='B', price=Decimal('90'))]
    out, extra = pl.levels_before(data, picks)
    assert set(out) == {(11, 'B', Decimal('100')), (11, 'B', Decimal('90'))}
    assert extra == {(11, 'B', Decimal('90'))} or extra == set()   # 90 is the eleventh bid
    assert any(p == Decimal('90') for s, p, _ in out[11, 'B', Decimal('90')])


def test_check_levels_requires_exact_level():
    pick = dict(block=1, maker='B', price=Decimal('100'), before=Decimal('3'))
    assert lf.check_levels([('B', Decimal('100'), Decimal('3'))], pick)
    for bad in ([], [('B', Decimal('100'), Decimal('4'))],
                [('B', Decimal('100'), Decimal('3')), ('B', Decimal('100'), Decimal('3'))]):
        with pytest.raises(GapError):
            lf.check_levels(bad, pick)


def test_same_millisecond_different_blocks_are_not_merged():
    both = legs(bn=11) + legs(trade_id=2, oid=8, bn=12)
    diffs = [diff(0, 7, 'update', '2', block=11), diff(0, 8, 'update', '2', block=12)]
    b = book((7, 'B', '100', '10'), (8, 'B', '100', '10'), (9, 'A', '101', '4'))
    counts, eligible, _, _ = scan(b, both, diffs)
    assert counts['a'] == 2


def test_negative_size_and_nonfinite_quantities_are_rejected():
    from book import non_negative
    for bad in ('-1', 'NaN', 'Infinity'):
        with pytest.raises(ValueError):
            non_negative(bad)
    assert non_negative('0') == 0


def test_native_check_categories_and_tie_exclusion():
    b = start()
    ts = lambda ms: f'2026-12-20T12:00:{ms // 1000:02d}.{ms % 1000:03d}Z'
    rows = [diff(0, 7, 'update', '2')]
    native = [dict(timestamp=ts(500), bids=[dict(px='100', sz='10')], asks=[]),
              dict(timestamp=ts(1000), bids=[dict(px='100', sz='2')], asks=[]),    # tie with block time
              dict(timestamp=ts(2000), bids=[dict(px='99', sz='5')], asks=[])]     # level absent, within depth
    out = lf.native_check(b, rows, native, 'B', Decimal('100'), centre_ms=1_797_768_001_000)
    assert [c['kind'] for c in out] == ['visible', 'unresolved_tie', 'absent_within_depth']
    summary = lf.native_summary(out)
    assert summary['comparable'] == 2 and summary['agree'] == 1 and summary['unresolved_ties'] == 1
    deep = [dict(timestamp=ts(2000), bids=[dict(px=str(200 - i), sz='1') for i in range(20)], asks=[])]
    assert lf.native_check(b, rows, deep, 'B', Decimal('100'), centre_ms=1_797_768_001_000)[0]['kind'] == 'outside_depth'


def test_fill_kind_follows_fills_not_expectations():
    import charts
    assert [charts.fill_kind(f, '5') for f in ('0', '2', '5')] == ['zero', 'partial', 'full']
    assert charts.money('0.00000') == '0' and charts.money('0.05335') == '0.05335'


def test_charts_render_for_a_fixed_simulator(tmp_path):
    pytest.importorskip('matplotlib')
    import charts
    case = dict(before='1.13288', size='1.02618', after='0.10670', order='0.05335')
    s = dict(filled={k: '0' for k in ('normal_1ms', 'late_1ms', 'normal_block', 'late_block',
                                      'same_arrival_time_trade_first')},
             submitted='0.05335', version='2.0.0rc11', delay_ms={'1ms': 1, 'block': 69},
             control_filled=None, control_version=None)
    charts.timeline(case, s, str(tmp_path / 't.png'))
    charts.bars(s, str(tmp_path / 'b.png'))
    assert (tmp_path / 't.png').stat().st_size > 0 and (tmp_path / 'b.png').stat().st_size > 0


def test_native_check_compares_after_blocks_up_to_time():
    b = start()
    ts = lambda ms: f'2026-12-20T12:00:{ms // 1000:02d}.{ms % 1000:03d}Z'
    rows = [diff(0, 7, 'update', '2')]  # block time is 12:00:01.000
    native = [dict(timestamp=ts(500), bids=[dict(px='100', sz='10')], asks=[]),
              dict(timestamp=ts(2000), bids=[dict(px='100', sz='2')], asks=[])]
    out = lf.native_check(b, rows, native, 'B', Decimal('100'), centre_ms=1_797_768_001_000)
    assert [r['equal'] for r in out] == [True, True]
    gone = [dict(timestamp=ts(2000), bids=[dict(px='99', sz='5')], asks=[])]  # level absent: empty
    assert lf.native_check(b, rows, gone, 'B', Decimal('100'), centre_ms=1_797_768_001_000)[0]['equal'] is False


def test_synthetic_issue_case_on_pinned_version():
    nt = pytest.importorskip('nautilus_trader')
    import replay
    if nt.__version__ != '2.0.0rc11':
        pytest.skip('regression is pinned to 2.0.0rc11')
    out = replay.issue()
    assert out['normal']['filled'] == '0.000'
    assert out['late']['filled'] == '5.000'  # the false fill described in the issue
    assert out['late']['events'] == ['accepted', 'delta', 'trade']


def test_order_size_rule_and_largest_excess_choice():
    # excess 0.00026 on a level left at 0.00007: the order is the smallest lot multiple >= the
    # excess, capped by half the level left (0.000035 rounded down to a lot = 0.00003).
    b = book((7, 'B', '100', '0.00040'), (9, 'A', '101', '4'))
    _, eligible, _, _ = scan(b, legs(size='0.00033'), [diff(0, 7, 'update', '0.00007')])
    e, = eligible
    assert e['late_excess'] == Decimal('0.00026') and e['order'] == Decimal('0.00003')  # capped by half of 0.00007
    # excess below half the level: order = excess rounded up to a lot
    b = book((7, 'B', '100', '0.001'), (9, 'A', '101', '4'))
    _, eligible, _, _ = scan(b, legs(size='0.0006'), [diff(0, 7, 'update', '0.0004')])
    assert eligible[0]['late_excess'] == Decimal('0.0002') and eligible[0]['order'] == Decimal('0.0002')
    # one lot: the level left is a single lot, half rounds down to zero lots, the minimum is one lot
    b = book((7, 'B', '100', '0.00010'), (9, 'A', '101', '4'))
    _, eligible, _, _ = scan(b, legs(size='0.00009'), [diff(0, 7, 'update', '0.00001')])
    assert eligible[0]['order'] == Decimal('0.00001')


def test_choose_largest_excess_ties_by_block_event_trade():
    base = dict(event_index=1, trade_id=5)
    rows = [dict(base, block=3, late_excess=Decimal(2)), dict(base, block=2, late_excess=Decimal(5)),
            dict(base, block=1, late_excess=Decimal(5), event_index=2),
            dict(base, block=1, late_excess=Decimal(5), event_index=1, trade_id=9),
            dict(base, block=1, late_excess=Decimal(5), event_index=1, trade_id=4)]
    assert lf.choose(rows) is rows[4]


def test_day_window_is_one_hour_from_noon_utc():
    assert lf.day_window('2026-12-20') == (1_797_768_000_000, 1_797_771_600_000)
