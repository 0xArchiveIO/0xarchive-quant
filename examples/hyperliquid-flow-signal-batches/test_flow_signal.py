from decimal import Decimal
from random import Random

import pytest

import flow_signal as f


def group(t, *amounts):
    return f.Group(t, tuple(map(Decimal, amounts)))


def signals(groups, mode, threshold=3_000_000):
    return [(e.time, e.side) for e in f.detect(f.windows(groups), threshold, mode)]


@pytest.mark.parametrize('sale, expected', [(3_100_000, []), (6_500_000, [(60_000, 'SELL')])])
def test_partial_buy(sale, expected):
    prior = group(0, 100_000, -100_000)
    normal = [prior, group(60_000, 3_100_000, -sale)]
    reverse = [prior, group(60_000, -sale, 3_100_000)]
    assert signals(normal, 'fill') == [(60_000, 'BUY')]
    assert signals(reverse, 'fill') == [(60_000, 'SELL')]
    assert signals(normal, 'block') == signals(reverse, 'block') == expected


def test_shuffle_invariance():
    rng = Random(31)
    groups = [group(i * 20_000, *(rng.randrange(-20, 21) for _ in range(8))) for i in range(40)]
    baseline = signals(groups, 'block', 35)
    assert baseline
    for _ in range(100):
        shuffled = [group(g.time, *rng.sample(g.values, len(g.values))) for g in groups]
        assert signals(shuffled, 'block', 35) == baseline


def leg(t, i, side, crossed=True, size='1') -> dict:
    return dict(timestamp=t, trade_id=i, side=side, price='1', size=size,
                crossed=crossed, order_id=i, tx_hash=str(i))


def test_page_boundary_and_last_group():
    rows = [leg(10, 1, 'B', size='31'), leg(10, 2, 'A', size='31'), leg(11, 3, 'B', size='30')]
    rows = [leg for row in rows for leg in (row, dict(row, side='A' if row['side']=='B' else 'B', crossed=False))]
    split = list(f.groups_from_pages([rows[:2], rows[2:4], rows[4:]]))
    whole = list(f.groups_from_pages([rows]))
    assert signals(split, 'page', 30) == [(10, 'BUY'), (11, 'BUY')]
    assert signals(split, 'block', 30) == signals(whole, 'block', 30) == [(11, 'BUY')]
    assert split[0].cuts == (1,)


def test_leg_split_and_maker_inference():
    rows = [leg(1, 1, 'A', False), leg(1, 1, 'B'), leg(1, 2, 'B', False)]
    with pytest.raises(ValueError, match='single'):
        list(f.groups_from_pages([rows[:1], rows[1:]]))
    groups = list(f.groups_from_pages([rows[:1], rows[1:]], allow_single_leg=True))
    assert groups[0].values == (1, -1)
    for field, value in [('crossed', False), ('side', 'A'), ('size', '2'),
                         ('price', '3'), ('timestamp', 2), ('crossed', 1)]:
        with pytest.raises(ValueError):
            list(f.groups_from_pages([[rows[0], dict(rows[1], **{field: value})]]))


@pytest.mark.parametrize('mode', ['fill', 'block', 'page'])
def test_strict_rearm_and_left_edge(mode):
    seq = [group(i, x) for i, x in enumerate([10, -5, 5, -6, -14])]
    assert signals(seq, mode, 10) == [(0, 'BUY'), (4, 'SELL')]
    assert signals([group(0, 9), group(59_999, 1)], mode, 10) == [(59_999, 'BUY')]
    assert signals([group(0, 9), group(60_000, 1)], mode, 10) == []


def test_mapping_reports_collisions_and_unmatched_times():
    m = f.mapping([dict(timestamp=t, block_number=b) for t, b in [(1, 6), (1, 7), (2, 7)]], {1, 2, 3})
    assert m['max_blocks_per_ms'] == m['max_ms_per_block'] == 2
    assert m['share_ms_multiple_blocks'] == .5
    assert m['matched_once'] == 1


def test_compression_matches_unabridged_permutations():
    rng = Random(9)
    groups = [group(i * 3500, *(rng.randrange(-8, 9) for _ in range(rng.randrange(1, 7))))
              for i in range(500)]
    frames = list(f.windows(groups))
    for h in [3, 8, 13, 45, 110]:
        relevant = list(f.relevant(frames, h))
        for _ in range(10):
            shuffled = [group(g.time, *rng.sample(g.values, len(g.values))) for g in groups]
            full = list(f.windows(shuffled))
            for mode in ['fill', 'block']:
                assert f.detect(full, h, mode) == f.detect([full[i] for i in relevant], h, mode)


def test_categories_and_rearm_divergence():
    frames = list(f.windows([group(0, 31, -65), group(1, 34), group(2, 31, -31)]))
    row, _, _ = f.compare(frames, 30)
    assert row['reversed'] == row['not_confirmed'] == row['block_different_side'] == 1
    frames = list(f.windows([group(0, 31), group(1, -25, 25)]))
    row, _, _ = f.compare(frames, 30)
    assert row['confirmed'] == row['state_diverged'] == 1
    assert row['not_confirmed'] == 0


def test_same_block_rearm_is_not_all_state_divergence():
    # T=30: both detectors fire at 31 and disarm. Fill 1 takes the net
    # to 6 (<15); fill 2 restores 31. At close the block detector is still off.
    same = [group(0, 31), group(1, -25, 25)]
    assert signals(same, 'fill', 30) == [(0, 'BUY'), (1, 'BUY')]
    assert signals(same, 'block', 30) == [(0, 'BUY')]
    row, _, _ = f.compare(list(f.windows(same)), 30)
    assert row['state_diverged'] == row['state_diverged_same_block_rearm'] == 1
    assert row['unmatched_per_fill'] == 1 and row['unmatched_pct'] == 50

    # Same reset to 6, but this time the block ends at 20, above the
    # reset level and below the trigger. The re-cross happens one block later.
    later = [group(0, 31), group(1, -25, 14), group(2, 11)]
    assert signals(later, 'fill', 30) == [(0, 'BUY'), (2, 'BUY')]
    assert signals(later, 'block', 30) == [(0, 'BUY')]
    row, _, _ = f.compare(list(f.windows(later)), 30)
    assert row['state_diverged'] == row['state_diverged_prior_block_rearm'] == 1
    assert row['state_diverged_same_block_rearm'] == 0

    edge = [group(0, 31), group(1, -16, 16)]  # 15 exactly does not re-arm
    row, _, _ = f.compare(list(f.windows(edge)), 30)
    assert row['state_diverged'] == row['unmatched_per_fill'] == row['unmatched_pct'] == 0


def test_all_unmatched_categories_and_empty_denominator():
    groups = [group(0, 31, -65), group(1, 34), group(2, 31, -31),
              group(3, 31), group(4, -25, 25)]
    row, _, _ = f.compare(list(f.windows(groups)), 30)
    assert row['not_confirmed'] == row['reversed'] == row['state_diverged'] == 1
    assert row['unmatched_per_fill'] == 3 and row['unmatched_pct'] == 75
    row, _, _ = f.compare(list(f.windows(groups)), 100)
    assert row['unmatched_per_fill'] == 0 and row['unmatched_pct'] is None



def test_multiple_trades_can_match_one_group_signal():
    result, _, _ = f.compare(f.windows([group(0, 31, -31, 31)]), 30)
    assert result['confirmed'] == result['per_fill'] == 2
    assert result['block_group'] == 1 and result['unmatched_per_fill'] == 0
    assert result['block_missed'] == 0


def test_three_pages_split_pair_at_eof_and_zero_hash():
    rows = [leg(1, 1, 'B', size='31'), leg(1, 1, 'A', False, '31.0'),
            leg(1, 2, 'A', size='31'), leg(1, 2, 'B', False, '31')]
    rows[1]['price'] = '1.00'
    rows[2]['tx_hash'] = None
    stats = {}
    groups = list(f.groups_from_pages([rows[:2], rows[2:3], rows[3:]], stats))
    assert groups == [f.Group(1, (Decimal(31), Decimal(-31)), (1,))]
    assert signals(groups, 'block', 30) == signals(list(f.groups_from_pages([rows])), 'block', 30) == []
    assert stats['groups_on_three_pages'] == stats['split_trades'] == 1
    assert stats['groups_on_two_pages'] == stats['zero_hash_trades'] == 0
    assert stats['tx_hash']['taker_orders_with_hash'] == 1
    assert stats['split_boundaries'] == 2
    for value in ['NaN', 'Infinity', '-1', '0']:
        with pytest.raises(ValueError):
            list(f.groups_from_pages([[dict(rows[0], size=value), dict(rows[1], size=value)]]))


def test_integer_timestamp_grammar():
    assert f.millis('1970-01-01T00:00:00.123000Z') == 123
    assert f.millis('1970-01-01T01:00:00.123+01:00') == 123
    assert f.millis('1969-12-31T23:59:59.999Z') == -1
    for suffix in [',1234Z', '.12300001Z', '.1234Z', '.1', 'Z+00:00', '+24:00', '+00:75']:
        with pytest.raises(ValueError):
            f.millis('1970-01-01T00:00:00' + suffix)


def test_mode_and_expiry_are_not_checks():
    with pytest.raises(ValueError):
        f.detect(f.windows([group(0, 12)]), 10, 'typo')
    # Expiry alone leaves +12, but the next trade takes it straight back to +9.
    assert signals([group(0, -4), group(1, 12), group(60_000, -3)], 'fill', 10) == []


def test_bad_mapping_stops_before_replay():
    class Collision:
        def batches(self, symbol, start, end, limit, diffs=False):
            if diffs:
                yield [dict(timestamp=start, block_number=b) for b in (1, 2)]
            else:
                assert end == f.HOUR and limit == 1000
                yield [leg(t, i, s, s == 'B') for i,t in enumerate((0, 60_000)) for s in ('B','A')]
    assert not f.grouping_proof(Collision(), 'BTC', 0)['passed']


def test_example_does_not_expose_single_trades():
    for values in [(31, -1, -1), (15, 16, -2)]:
        frames = list(f.windows([group(0, *values)]))
        assert f.compare(frames, 30)[1] == []
    frames = list(f.windows([group(0, 2), group(1, 14, 15, -1, -2)]))
    assert f.compare(frames, 30)[1] == []  # singleton carry
    assert f.episode([], {}) is None
    frames = list(f.windows([group(0, 15, 16, -1, -2)]))
    example = f.episode(frames, {30: f.compare(frames, 30)[1]})
    assert example is not None
    assert example['index'] == 2 and example['trades'] == 4
    assert 'opposing_fill' not in example and 'gross' not in example


def test_projection_parity_market_cursor_and_cache(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json

    monkeypatch.setenv('OXARCHIVE_API_KEY', 'offline-fixture')
    client = f.Archive(tmp_path)
    assert client.cache_dir == str(tmp_path / f.PROJECTION)
    payload: dict = dict(success=True, meta=dict(count=1, symbol='BTC', venue='hyperliquid', has_more=False),
                   data=[leg('1970-01-01T00:00:00.000Z', 1, 'A')])

    def fetch(*args, **kwargs):
        response = SimpleNamespace(url='https://api.0xarchive.io/v1/hyperliquid/trades/BTC',
                                   content=json.dumps(payload).encode(), status_code=200, headers={})
        f.project(response)
        return response

    def pages():
        return list(client.batches('BTC', 0, 10, 1000))

    monkeypatch.setattr(client.session, 'get', fetch)
    payload['data'][0]['trade_id'] = '1'
    with pytest.raises(ValueError):
        pages()
    payload['data'][0]['trade_id'] = 1
    fresh = pages()
    assert pages() == fresh and client.cache_hits == 1
    cached, = (tmp_path / f.PROJECTION).glob('*.json')
    payload['data'][0]['trade_id'] = '1'
    cached.write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        pages()
    payload['data'][0]['trade_id'] = 1
    for field, value in [('symbol', 'ETH'), ('venue', 'other'), ('has_more', True),
                         ('next_cursor', 'stale'), ('count', 2)]:
        bad = dict(payload, meta=dict(payload['meta'], **{field: value}))
        cached.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            pages()
    client.credits = f.CREDIT_CAP
    with pytest.raises(ValueError, match='Credit guard'):
        pages()


def test_no_episode_and_failed_stage(tmp_path, monkeypatch):
    import run_replay as cli

    stale = tmp_path / 'failed_proof.json'
    with pytest.raises(SystemExit):
        cli.publish({'grouping_proof': {'passed': False}}, tmp_path)
    assert stale.exists()
    old = tmp_path / 'example_block.png'
    old.touch()
    summary = {'grouping_proof': {'passed': True}, 'example': None}
    def broken(summary, stage):
        raise RuntimeError('render interrupted')
    monkeypatch.setattr(cli, 'draw', broken)
    with pytest.raises(RuntimeError):
        cli.publish(summary, tmp_path)
    assert not (tmp_path / 'summary.json').exists() and old.exists()
    monkeypatch.setattr(cli, 'draw', lambda s, stage: (stage / 'signals_vs_blocks.png').touch())
    cli.publish(summary, tmp_path)
    assert not old.exists() and not stale.exists() and (tmp_path / 'summary.json').exists()


def test_money_precision_and_empty_console():
    from charts import usd, point_label, tick_label
    from run_replay import describe

    assert usd(1_000_000) == '$1M' and usd(1_000_001) == '$1,000,001'
    assert point_label(Decimal('1999999.99'), 2000000) == '$1,999,999.99'
    assert point_label(Decimal('-1999999.99'), 2000000) == '−$1,999,999.99'
    assert tick_label(.001, .001) == '$0.001'
    assert tick_label(1800000, 60000) == '$1.80M'
    frames = list(f.windows([group(0, 1)]))
    result, _, baseline = f.compare(frames, 30)
    f.shuffle_study(frames, [result], [baseline], 2)
    assert '0 unmatched (n/a)' in describe(result, 2)


@pytest.mark.parametrize('symbol', ['btc', 'Btc', 'BTC-PERP', 'BTC ', 'XYZ:ABC', '@1', '../BTC'])
def test_symbol_rejected_before_client(symbol, monkeypatch, capsys):
    import run_replay as cli
    monkeypatch.setattr('sys.argv', ['run_replay.py', '--symbol', symbol])
    monkeypatch.setattr(f, 'Archive', lambda: pytest.fail('constructed client'))
    with pytest.raises(SystemExit) as err:
        cli.main()
    assert err.value.code == 2
    assert '--symbol must be an uppercase Hyperliquid core perp symbol' in capsys.readouterr().err


@pytest.mark.parametrize('days', ['0', '31'])
def test_days_rejected_before_window(days, monkeypatch, capsys):
    import run_replay as cli
    monkeypatch.setattr('sys.argv', ['run_replay.py', '--days', days])
    monkeypatch.setattr(cli.oxa, 'window', lambda *_: pytest.fail('called oxa.window'))
    with pytest.raises(SystemExit) as err:
        cli.main()
    assert err.value.code == 2
    assert '--days must be 1 to 30 (default 1).' in capsys.readouterr().err


def test_run_lock_refuses_competing_writer_and_releases(tmp_path, monkeypatch):
    import run_replay as cli
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('sys.argv', ['run_replay.py'])
    monkeypatch.setattr(f, 'Archive', lambda: pytest.fail('constructed client'))
    out = tmp_path / 'data'
    lock = out / 'replay.lock'
    with cli.run_lock(out):
        assert lock.is_file()
        with pytest.raises(SystemExit, match='replay.lock'):
            cli.main()
        assert lock.is_file()
    assert not lock.exists()
    with pytest.raises(RuntimeError):
        with cli.run_lock(out):
            raise RuntimeError('interrupted')
    assert not lock.exists()


def test_sell_near_threshold_layout(monkeypatch):
    from itertools import combinations
    import charts
    from matplotlib.text import Text

    threshold = 2_000_000
    frames = list(f.windows([group(0, -1_000_000, -999_999),
                             group(1, 1_000, -2_000, 50_000, 50_000)]))
    example = f.episode(frames, {threshold: f.compare(frames, threshold)[1]})
    assert example and example['side'] == 'SELL' and example['index'] == 2
    assert example['block_side'] is None and example['net_after_expiry'] == '-1999999'
    # Record only labels actually painted, not off-screen locator ticks.
    painted = set()
    original = Text.draw

    def track(text, *args, **kwargs):
        if text.get_visible() and text.get_text():
            painted.add(text)
        return original(text, *args, **kwargs)

    monkeypatch.setattr(Text, 'draw', track)
    plt = charts.oxa.style()
    with plt.rc_context({'text.parse_math': False}):
        fig = charts.example(plt, {'symbol': 'BTC', 'example': example})
        try:
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            labels = [(t.get_text(), t.get_window_extent(renderer)) for t in painted]
            assert any('threshold' in label and '−$2M' in label for label, _ in labels)
            assert any('−$1,999,999' in label for label, _ in labels)
            for label, box in labels:
                assert fig.bbox.contains(*box.min) and fig.bbox.contains(*box.max), label
            for (a, box), (b, other) in combinations(labels, 2):
                assert not box.overlaps(other), (a, b)
        finally:
            plt.close(fig)
