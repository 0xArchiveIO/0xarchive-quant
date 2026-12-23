"""Offline tests: no API key, no network."""
import unittest
from collections import Counter

from benchmark import constants, replay
from estimators import Estimator, RULES, RecentAdds
from replay import Book, GapError, match_makers
from window import load

START = 1_000_000
FIT = {'matched': 0.0, 'unmatched': 1.0, 'jump': 0.5}


def row(block, seq, oid, kind, size, before=None, ms=0):
    return {'block_number': block, 'seq': seq, 'oid': oid, 'side': 'B', 'price': '10', 'diff_type': kind,
            'new_size': size, 'insert_before': before, 'timestamp': START + ms, 'coin': 'X'}


def window(blocks, fills=None):
    opening = Book.from_snapshot([{'oid': 1, 'side': 'B', 'price': '10', 'size': '5'}])
    return {'opening': opening, 'fills': fills or {},
            'blocks': [(rows[0]['block_number'], max(r['timestamp'] for r in rows), rows) for rows in blocks]}


def errors(blocks, fills=None):
    joined = [row(1, 0, 2, 'new', '1')]
    _, adds, found, _ = replay(window([joined, *blocks], fills), START, START + 1, {'order': FIT, 'block': FIT})
    return adds, {key: list(values) for key, values in found.items()}


class Rules(unittest.TestCase):
    def test_position_rules(self):
        self.assertAlmostEqual(RULES['proportional'](3, 1), 0.75)
        self.assertAlmostEqual(RULES['power_2'](3, 1), 0.9)
        self.assertEqual(RULES['power_2'](0, 0), 0.0)

    def test_estimate_stays_inside_the_level(self):
        e = Estimator(5, 1, RULES['cancels_behind'])
        e.cancel(4, 6, 2, False)
        self.assertEqual(e.ahead, 1)
        e.trade(9, 0)
        self.assertEqual(e.ahead, 0)

    def test_a_recent_add_matches_once(self):
        recent = RecentAdds()
        recent.add(2.5)
        self.assertTrue(recent.take(2.5))
        self.assertFalse(recent.take(2.5))


class Replay(unittest.TestCase):
    def test_order_behind_canceled(self):
        _, found = errors([[row(2, 0, 3, 'new', '2', ms=70)], [row(3, 0, 3, 'remove', None, ms=140)]])
        self.assertEqual(found['order', 'cancels_behind'], [0, 0])
        self.assertEqual(found['order', 'size_match'], [0, 0])
        self.assertAlmostEqual(found['order', 'cancels_ahead'][1], 0.4, places=6)

    def test_order_jumping_ahead_is_counted_and_missed(self):
        adds, found = errors([[row(2, 0, 3, 'new', '2', before=2, ms=70)]])
        self.assertEqual(adds['under_400ms', 'ahead'], 1)
        self.assertAlmostEqual(found['order', 'true_cancels'][0], 2 / 7, places=6)
        self.assertAlmostEqual(found['order', 'power_2_jump'][0], 1 / 7, places=6)
        self.assertEqual(found['order', 'true_cancels_and_adds'], [0])

    def test_add_after_400_ms_is_not_corrected(self):
        adds, found = errors([[row(2, 0, 3, 'new', '2', ms=500)]])
        self.assertEqual(adds['later', 'behind'], 1)
        self.assertEqual(found['order', 'power_2_jump'], [0])

    def test_trade_takes_the_front_and_a_cancel_does_not(self):
        behind = [row(2, 0, 3, 'new', '20', ms=70)]
        decrease = [row(3, 0, 1, 'update', '3', ms=140)]
        _, traded = errors([behind, decrease], {(3, 0): 2})
        _, canceled = errors([behind, decrease])
        for view in ('order', 'block'):
            self.assertEqual(traded[view, 'cancels_behind'], [0, 0])
            self.assertAlmostEqual(canceled[view, 'cancels_behind'][1], 2 / 23, places=6)

    def test_growth_in_place_ahead_is_not_a_jump(self):
        adds, found = errors([[row(2, 0, 1, 'update', '7', ms=70)]])
        self.assertEqual(adds['ahead_without_insert_before'], 1)
        self.assertEqual(found['order', 'true_cancels_and_adds'], [0])

    def test_window_edge_is_400_ms(self):
        for ms, when in ((399, 'under_400ms'), (400, 'later')):
            adds, _ = errors([[row(2, 0, 3, 'new', '2', ms=ms)]])
            self.assertEqual(adds[when, 'behind'], 1)

    def test_told_about_adds_only(self):
        _, found = errors([[row(2, 0, 3, 'new', '2', before=2, ms=70)], [row(3, 0, 1, 'remove', None, ms=140)]])
        self.assertEqual(found['order', 'true_adds'][0], 0)
        self.assertEqual(found['order', 'true_cancels_and_adds'], [0, 0])

    def test_block_view_hides_an_add_and_cancel_in_one_block(self):
        _, found = errors([[row(2, 0, 3, 'new', '2', ms=70), row(2, 1, 1, 'update', '3', ms=70)]])
        self.assertAlmostEqual(found['order', 'cancels_ahead'][0], 0, places=6)
        self.assertAlmostEqual(found['block', 'cancels_ahead'][0], 0.4, places=6)

    def test_notices_that_change_nothing_are_ignored(self):
        _, found = errors([[row(2, 0, 3, 'new', '2', ms=70)], [row(3, 0, 1, 'remove', None, ms=140)],
                           [row(4, 0, 1, 'remove', None, ms=210)], [row(5, 0, 2, 'update', '1', ms=280)],
                           [row(6, 0, 4, 'new', '2', ms=350)]])
        self.assertEqual(len(found['block', 'power_2']), 3)

    def test_order_that_moves_in_its_first_block_is_tracked_where_it_rests(self):
        moved = [row(1, 0, 2, 'new', '1'), row(1, 1, 2, 'new', '1') | {'price': '9'}]
        later = [row(2, 0, 3, 'new', '2', ms=70) | {'price': '9'}]
        _, _, found, orders = replay(window([moved, later]), START, START + 1, {'order': FIT, 'block': FIT})
        self.assertEqual((orders, len(found['block', 'power_2'])), (1, 1))

    def test_empty_fit_is_refused(self):
        with self.assertRaises(GapError):
            constants(Counter())

    def test_tracking_stops_when_the_order_changes(self):
        _, found = errors([[row(2, 0, 2, 'update', '0.5', ms=70)], [row(3, 0, 1, 'remove', None, ms=140)]])
        self.assertEqual(found, {})


def fill(size, tid=1, **changes):
    return {'coin': 'SOL', 'order_id': 1, 'trade_id': tid, 'price': '10', 'size': size, 'side': 'B', 'crossed': False,
            'timestamp': '1970-01-01T00:16:40.070Z'} | changes


class Makers(unittest.TestCase):
    decrease = [(row(2, 0, 1, 'update', '1', ms=70), 2)]

    def rate(self, *fills):
        fills, report = match_makers(fills, self.decrease)
        return fills, report['maker_row_match_rate']

    def test_partial_fill_leaves_the_rest_as_a_cancel(self):
        self.assertEqual(self.rate(fill('0.5')), ({(2, 0): 0.5}, 1.0))

    def test_a_fill_on_the_other_side_or_larger_than_the_change_is_not_matched(self):
        for bad in (fill('1', side='A'), fill('3')):
            self.assertEqual(self.rate(bad), ({}, 0.0))

    def test_malformed_or_repeated_fills_stop_the_run(self):
        for bad in ((fill('1', crossed=None),), (fill('1'), fill('1'))):
            with self.assertRaises(GapError):
                self.rate(*bad)


class Api:
    """Serves one two-block window: order 1 is partly filled, then order 3 joins."""
    start = 1_798_000_000_000

    def __init__(self, matching=1, diff_ms=70, snapshot_ms=0, resting='4', diff=2.0, traded='1', first_block=2):
        self.matching, self.diff_ms, self.snapshot_ms = matching, diff_ms, snapshot_ms
        self.resting, self.diff, self.traded, self.first_block = resting, diff, traded, first_block

    def iso(self, ms):
        from replay import utc
        return utc(self.start + ms)

    def get(self, path, params, kind):
        at = params['timestamp'] - self.start
        sizes = [('1', '2'), ('2', self.resting)] if at == 0 else [('1', '1'), ('2', self.resting), ('3', '2')]
        bids = [{'oid': int(o), 'side': 'B', 'price': '10', 'size': s} for o, s in sizes]
        return {'data': {'bids': bids, 'asks': [], 'bid_count': len(bids), 'ask_count': 0, 'last_block_number': 1 + at,
                         'timestamp': self.iso(at + self.snapshot_ms), 'block_time': self.iso(at)}}

    def pages(self, path, params, kind='rows'):
        if path.endswith('/diffs'):
            return iter([dict(row(self.first_block, 0, 1, 'update', 1.0), coin='SOL', timestamp=self.iso(self.diff_ms)),
                         dict(row(3, 0, 3, 'new', self.diff), coin='SOL', timestamp=self.iso(max(140, self.diff_ms)))])
        good = fill(self.traded, timestamp=self.iso(70))
        return iter([good] + [fill('1', tid=9, order_id=99, timestamp=self.iso(70))] * (1 - self.matching))


class Load(unittest.TestCase):
    def test_a_clean_window_loads(self):
        window = load(Api(), 'SOL', Api.start, 4)
        self.assertEqual((window['diffs'], window['snapshots'], window['maker_fill_match_rate']), (2, 2, 1.0))

    def test_low_match_rate_wrong_time_and_out_of_window_rows_are_refused(self):
        for api, words in ((Api(matching=0), 'at least 95%'), (Api(snapshot_ms=5), 'different time'),
                           (Api(diff_ms=500_000), 'outside the window'), (Api(first_block=1), 'outside the window')):
            with self.assertRaisesRegex(GapError, words):
                load(api, 'SOL', Api.start, 4)

    def test_sizes_finer_than_five_decimals_are_refused_wherever_they_appear(self):
        for api in (Api(resting='4.000001'), Api(diff=2.000001), Api(traded='0.500001')):
            with self.assertRaisesRegex(GapError, 'finer'):
                load(api, 'SOL', Api.start, 4)


if __name__ == '__main__':
    unittest.main()
