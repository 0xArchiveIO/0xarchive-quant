import json
import sys
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fill_rules import age_group, collect, main, markout, PUBLISHED, replay, RULES
from replay import Book, GapError, match_makers
from window import check_sizes


class Fixture:
    def __init__(self, opens=()):
        self.book = Book.from_snapshot([dict(oid=oid, side=side, price=str(price), size=str(size))
                                        for oid, side, price, size in (*opens, (999, 'A', 110, 1))])
        self.blocks, self.trades = [], []

    def block(self, stamp, *events):
        block = len(self.blocks) + 1
        rows = []
        for seq, (oid, kind, side, price, size, *extras) in enumerate(events, 1):
            trade, before = (extras + [None, None])[:2]
            rows.append(dict(oid=oid, block_number=block, timestamp=stamp, seq=seq, side=side, price=str(price),
                             diff_type=kind, new_size=str(size) if size is not None else None, insert_before=before))
            if trade:
                self.trade(oid, block, stamp, side, price, trade)
        self.blocks.append((block, stamp, rows))
        return self

    def trade(self, oid, block, stamp, side, price, size):
        self.trades.append(dict(order_id=oid, crossed=False, price=str(price), size=str(size), side=side,
                                timestamp=stamp, trade_id=len(self.trades) + 1, bn=block))
        return self

    def run(self):
        book, reductions = self.book.copy(), []
        for _, _, rows in self.blocks:
            for row in rows:
                old, new = book.apply(row)
                if row['diff_type'] != 'new' and old > new:
                    reductions.append((row, old - new))
        fills, _ = match_makers(self.trades, reductions)
        end = self.blocks[-1][1] + 10_000
        return replay(dict(opening=self.book, blocks=self.blocks, end=end, fills=fills, trades=self.trades))


def new(oid, price, size, *, before=None, side='B'):
    return oid, 'new', side, price, size, None, before


def rem(oid, price, trade=None, *, side='B'):
    return oid, 'remove', side, price, None, trade


def upd(oid, price, size, trade=None, *, side='B'):
    return oid, 'update', side, price, size, trade


class FillRuleTests(unittest.TestCase):
    def test_touch_is_not_queue_exhaustion_even_at_exact_queue_size(self):
        done, _, _, _ = (Fixture([(1, 'B', 100, 2)])
                         .block(100, new(2, 100, 10))
                         .block(200, rem(1, 100, 2))
                         .block(300, rem(2, 100))).run()
        order, _, _, real = done[0]
        self.assertFalse(real)
        self.assertEqual(set(order.hits), {'touch'})
        self.assertTrue(order.hits['touch'][2])

    def test_trades_only_depletes_cumulatively(self):
        done, _, _, _ = (Fixture([(1, 'B', 100, 5)])
                         .block(100, new(2, 100, 10))
                         .block(200, upd(1, 100, 3, 2))
                         .block(300, rem(1, 100, 3), upd(2, 100, 9, 1))).run()
        order, _, _, real = done[0]
        self.assertTrue(real)
        self.assertEqual(order.hits['touch'][1], 200)
        self.assertEqual(order.hits['queue_trades_only'][1], 300)
        self.assertEqual(order.hits['queue_power2'][1], 300)
        self.assertNotIn('trade_through', order.hits)

    def test_through_in_fill_block_counts_and_visible_size_caps_both_queues(self):
        done, excluded, checks, mids = (Fixture([(1, 'B', 100, 5), (3, 'B', 99, 2)])
                                        .block(100, new(2, 100, 10))
                                        .block(200, rem(1, 100))
                                        .block(300, upd(2, 100, 9, 1), rem(3, 99, 2))
                                        .block(400, rem(2, 100))).run()
        order, stamp, _, real = done[0]
        self.assertEqual(len(done), 1)
        self.assertTrue(real)
        self.assertEqual(stamp, 300)
        self.assertEqual(set(order.hits), set(RULES))
        self.assertEqual(order.through_lag, 0)
        self.assertEqual(checks['first_fill_events_smaller_than_resting_size'], 1)
        self.assertFalse(excluded)
        groups, _ = collect(done, mids, 10_400)
        self.assertEqual(groups['best_price']['rules']['queue_trades_only']['missed'], 0)
        self.assertTrue(order.hits['queue_power2'][2])

    def test_power2_split_depends_on_ahead_and_behind_size(self):
        from fill_rules import Order
        q = Order(('B', Decimal(100)), 1, 0, 2, 4, 4)
        q.close(traded=0, opened=14, closed=9)
        q.close(traded=0, opened=9, closed=9)
        # Of five canceled lots, 5 * 4^2 / (4^2 + 8^2) = one ahead.
        self.assertEqual(q.power_ahead, 3)
        self.assertEqual(q.trades_ahead, 4)
        q.close(traded=0, opened=9, closed=4)
        self.assertEqual(q.trades_ahead, 2)

    def test_rules_see_trades_that_do_not_tie_to_one_order_change(self):
        fixture = (Fixture([(1, 'B', 100, 5)])
                   .block(100, new(2, 100, 10))
                   .block(200, upd(1, 100, 3), upd(1, 100, 1))  # four lots down in two steps, three traded
                   .block(300, rem(2, 100))
                   .trade(1, 2, 200, 'B', 100, 1).trade(1, 2, 200, 'B', 100, 2)
                   .trade(77, 2, 200, 'B', 90, 4))  # no order change: not a book trade
        done, _, checks, _ = fixture.run()
        self.assertEqual(set(done[0][0].hits), {'touch'})
        self.assertEqual(done[0][0].trades_ahead, 100_000)
        self.assertEqual(checks['maker_trades_without_an_order_change'], 1)
        self.assertEqual(checks['unfilled_exit_remove'], 1)
        matching = match_makers(fixture.trades, [(row, Decimal(2)) for row in fixture.blocks[1][2]])[1]
        self.assertEqual(matching['rejected_maker_rows_by_reason'], {'ambiguous_partial_allocation': 2, 'no_exact_key': 1})

    def test_trade_that_could_belong_to_two_blocks_is_rejected(self):
        for number in (None, 9):
            f = (Fixture([(1, 'B', 100, 5)]).block(100, upd(1, 100, 4)).block(100, upd(1, 100, 2))
                 .trade(1, number, 100, 'B', 100, 1))
            with self.subTest(number=number), self.assertRaisesRegex(GapError, 'one block'):
                f.run()

    def test_trade_through_can_come_after_the_real_fill(self):
        done, _, _, mids = (Fixture([(3, 'B', 99, 2)])
                            .block(100, new(2, 100, 1))
                            .block(200, rem(2, 100, 1))
                            .block(5200, rem(3, 99, 2))).run()
        order, stamp, _, real = done[0]
        self.assertTrue(real)
        self.assertNotIn('trade_through', order.hits)
        self.assertEqual(order.through_lag, 5000)
        group = collect(done, mids, stamp + 60_000)[0]['best_price']
        self.assertEqual([group[f'through_within_{ms}ms'] for ms in (0, 1000, 10_000, 60_000)], [0, 0, 1, 1])
        self.assertEqual(collect(done, mids, stamp + 59_999)[0]['best_price']['followed_60s'], 0)

    def test_remove_block_is_excluded_even_if_touch_precedes_diff(self):
        done, _, checks, _ = (Fixture([(1, 'B', 100, 1), (3, 'B', 100, 2)])
                              .block(100, new(2, 100, 10))
                              .block(200, rem(3, 100), rem(1, 100, 1), rem(2, 100))).run()
        self.assertFalse(done[0][0].hits)
        self.assertEqual(checks['extra_touch_if_trades_before_removal_counted'], 1)
        self.assertEqual(checks['nonmaker_removals_in_trade_blocks'], 2)
        self.assertEqual(checks['nonmaker_removals_after_first_trade_diff'], 1)

    def test_trade_jump_crosses_multiple_levels_and_not_opposite_side(self):
        done, _, _, _ = (Fixture([(1, 'B', 97, 1)])
                         .block(100, new(2, 100, 1), new(3, 99, 1), new(4, 100, 1, side='A'))
                         .block(200, rem(1, 97, 1))
                         .block(300, rem(2, 100), rem(3, 99), rem(4, 100, side='A'))).run()
        self.assertEqual([order.rank for order, *_ in done], [1, 2, 1])
        for order, *_, real in done[:2]:
            self.assertEqual(tuple(order.hits), RULES)
            self.assertFalse(real)
        self.assertFalse(done[-1][0].hits)

    def test_ahead_insert_and_same_block_join_queue_order(self):
        done, _, checks, _ = (Fixture()
                              .block(100, new(1, 100, 5), new(2, 100, 3, before=1))
                              .block(200, new(3, 100, 2, before=2))
                              .block(300, rem(3, 100, 2), rem(2, 100, 3))
                              .block(400, rem(1, 100))).run()
        inserted, head, tail = [o for o, *_ in done]
        self.assertEqual(inserted.size, 200_000)
        self.assertEqual(head.size, 300_000)
        self.assertEqual(tail.size, 500_000)
        self.assertIn('queue_trades_only', head.hits)
        self.assertTrue(tail.hits['queue_power2'][3])
        self.assertEqual(checks['ahead_insert_target_pairs'], 2)

    def test_reprice_ends_first_quote_and_does_not_rejoin(self):
        done, excluded, checks, _ = (Fixture().block(100, new(1, 100, 5))
                                     .block(200, new(1, 101, 5))
                                     .block(300, rem(1, 101, 5))).run()
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0][1:], (200, 2, False))
        self.assertEqual(checks['unfilled_exit_reprice'], 1)
        self.assertFalse(excluded)

    def test_unresolved_maker_and_right_censor_are_exclusive(self):
        done, excluded, _, _ = (Fixture().block(100, new(1, 100, 5), new(2, 100, 5), new(3, 100, 5))
                                .block(200, rem(1, 100))
                                .trade(1, 2, 200, 'B', 100, 7)
                                .trade(2, 2, 200, 'B', 100, 1)).run()
        self.assertFalse(done)
        self.assertEqual(excluded, {'unresolved_maker': 2, 'still_resting': 1})

    def test_claims_on_orders_still_resting_are_counted_apart(self):
        done, excluded, checks, _ = (Fixture([(1, 'B', 100, 5)])
                                     .block(100, new(2, 100, 1))
                                     .block(200, upd(1, 100, 3, 2))).run()
        self.assertEqual((done, excluded['still_resting']), ([], 1))
        self.assertEqual(checks['still_resting_claimed_by_touch'], 1)
        self.assertEqual(checks['still_resting_claimed_by_queue_trades_only'], 0)

    def test_live_loader_rejects_off_grid_and_nonfinite_sizes(self):
        check_sizes(['0', '0.00001', None])
        for value in ('0.000001', 'NaN', 'Infinity'):
            with self.subTest(value=value), self.assertRaisesRegex(GapError, '5-decimal grid'):
                check_sizes([value])

    def test_maker_block_contradiction_is_rejected(self):
        f = Fixture().block(100, new(1, 100, 5)).block(200, rem(1, 100, 5))
        f.trades[0]['bn'] = 3
        with self.assertRaisesRegex(GapError, 'block number contradicts'):
            f.run()

    def test_markout_uses_last_close_at_or_before_target_and_strict_horizon(self):
        done, _, _, _ = (Fixture().block(100, new(1, 100, 5)).block(200, rem(1, 100, 5))).run()
        order = done[0][0]
        times, mids = [10190, 10201], [(10190, 101), (10201, 99)]
        value = markout(order, 200, times, mids, 10201)
        assert value is not None
        self.assertAlmostEqual(value, 100)
        self.assertIsNone(markout(order, 200, times, mids, 10199))
        self.assertEqual([age_group(n) for n in (999, 1000, 10_000, 10_001)],
                         ['under_1s', '1_to_10s', '1_to_10s', 'over_10s'])


class CLITests(unittest.TestCase):
    @staticmethod
    def no_network(client, _, start, minutes):
        (Path(client.cache_dir) / 'page.json').write_text('{}')
        return dict(opening=Book(), blocks=[], trades=[], fills={}, end=start + minutes * 60_000,
                    diffs=0, snapshots=0, levels_checked=0, matching={})

    def test_published_scores_the_manifest_and_cleans_window_caches(self):
        with TemporaryDirectory() as d:
            cache = Path(d) / 'cache'
            argv = ['fill_rules.py', '--published', '--cache-dir', str(cache), '--out', d]
            with patch.object(sys, 'argv', argv), patch('fill_rules.load', side_effect=self.no_network), redirect_stdout(StringIO()):
                main()
            summary = json.loads((Path(d) / 'summary.json').read_text())
            observed = [(w['symbol'], w['start'].replace('.000Z', 'Z')) for w in summary['windows']]
            self.assertEqual(observed, PUBLISHED)
            self.assertEqual(summary['total']['windows'], 18)
            self.assertEqual(list(cache.iterdir()), [])
            self.assertTrue((Path(d) / 'fills_by_rule.svg').is_file())
            self.assertTrue((Path(d) / 'markout_10s.svg').is_file())

    def test_default_does_not_delete_retained_caches(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            options = ['fill_rules.py', '--cache-dir', str(path / 'cache'), '--out', d]
            with patch('fill_rules.load', side_effect=self.no_network), redirect_stdout(StringIO()):
                with patch.object(sys, 'argv', options + ['--keep-cache']):
                    main()
                with patch.object(sys, 'argv', options):
                    main()
            retained = list((path / 'cache').glob('*/page.json'))
            self.assertEqual(len(retained), 1)
            self.assertEqual(retained[0].read_text(), '{}')


if __name__ == '__main__':
    unittest.main()
