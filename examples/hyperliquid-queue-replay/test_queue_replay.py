import json
from pathlib import Path
from types import SimpleNamespace
import unittest

import oxa
from chart import scenario
from replay import Book, GapError, compare, dec, event_key, match_makers, ordered_blocks
from queue_replay import pick_target, verify
from study import digest, verify_fixture

FIXTURES = Path(__file__).parent / 'fixtures'


class ReplayTests(unittest.TestCase):
    def test_literal_priority_insertion_and_zero_update(self):
        book = Book()
        level = ('B', 60)
        book.change(level, 1, 'new', 10)
        book.change(level, 2, 'new', 20)
        book.change(level, 3, 'new', 30, 2)
        book.change(level, 1, 'update', 0)
        self.assertEqual(list(book.levels[level].items()), [(3, 30), (2, 20)])

    def test_never_seen_references_stop(self):
        book = Book()
        level = ('B', 60)
        book.change(level, 1, 'new', 10)
        for args in [(level, 2, 'update', 6), (level, 2, 'remove', 0), (level, 3, 'new', 15, 99)]:
            with self.subTest(args=args), self.assertRaisesRegex(GapError, 'never-seen'):
                book.change(*args)

    def test_seen_insertion_anchor_at_wrong_level_or_gone_appends(self):
        book = Book()
        level, other = ('B', 60), ('B', 59)
        book.change(level, 1, 'new', 10)
        book.change(level, 2, 'new', 20)
        book.change(other, 3, 'new', 30)
        book.change(level, 1, 'remove', 0)
        book.change(level, 4, 'new', 40, 1)
        book.change(level, 5, 'new', 50, 3)
        self.assertEqual(list(book.levels[level]), [2, 4, 5])
        self.assertEqual(book.tail_fallbacks, 2)

    def test_reprice_new_replaces_old_slot_and_inserts_at_destination(self):
        book = Book()
        level, other = ('B', 60), ('B', 59)
        book.change(level, 1, 'new', 10)
        book.change(other, 2, 'new', 20)
        book.change(other, 1, 'new', 30, 2)
        self.assertNotIn(level, book.levels)
        self.assertEqual(list(book.levels[other].items()), [(1, 30), (2, 20)])
        self.assertEqual(book.reprices, 1)

    def test_negative_update_removes_and_a_later_update_does_not_reinsert(self):
        book = Book()
        level = ('B', 60)
        book.change(level, 1, 'new', 10)
        book.change(level, 1, 'update', -1)
        book.change(level, 1, 'update', 25)
        self.assertFalse(book.levels)
        self.assertEqual(book.echoes, {('update', 'nonpositive_update'): 1})

    def test_block_keys_must_increase_across_input(self):
        for keys in [[(1, 8), (2, 1), (2, 1)], [(1, 8), (1, 7)], [(2, 0), (1, 99)]]:
            with self.subTest(keys=keys), self.assertRaises(GapError):
                list(ordered_blocks([{'block_number': b, 'seq': s} for b, s in keys]))

    def test_checkpoint_separates_size_and_position(self):
        a, b = Book(), Book()
        level = ('B', 60)
        for oid in (1, 2):
            a.change(level, oid, 'new', 10)
        for oid in (2, 1):
            b.change(level, oid, 'new', 10)
        self.assertEqual(compare(a, b), {level})
        b.change(level, 1, 'update', 8)
        with self.assertRaisesRegex(GapError, 'membership/size'):
            compare(a, b)

    def test_live_zero_update_followed_by_remove_is_legal_echo(self):
        excerpt = json.loads((FIXTURES / 'zero_update_then_remove.json').read_text())
        update, remove = excerpt['diffs']
        book = Book.from_snapshot([excerpt['resting_order']])
        old, new = book.apply(update)
        self.assertEqual(new, 0)
        self.assertNotIn(update['oid'], book.locations)
        matched, stats = match_makers([excerpt['maker']], [(update, old - new)])
        self.assertEqual(matched, {event_key(update): old})
        self.assertEqual(stats['maker_row_match_rate'], 1)
        self.assertEqual(book.apply(remove), (0, 0))
        self.assertEqual(book.echoes, {('remove', 'nonpositive_update'): 1})
        self.assertFalse(book.levels)

    def test_checkpoints_apply_through_last_block_inclusive(self):
        class Client:
            def get(self, path, params, kind):
                block, queue = {0: (1, [1, 2]), 120000: (2, [3, 2]), 180000: (4, [2, 4])}[params['timestamp']]
                return {'data': {'last_block_number': block, 'bid_count': len(queue), 'ask_count': 0,
                                 'asks': [], 'bids': [{'oid': oid, 'price': '60', 'side': 'B', 'size': '1'}
                                                      for oid in queue]}}

            def pages(self, path, params, kind):
                self.params = params
                for block, seq, oid, kind, size, before in [
                    (1, 1, 1, 'new', 1, None),  # already represented in T0
                    (2, 3, 3, 'new', 1, 2), (2, 5, 1, 'remove', None, None),
                    (4, 1, 3, 'remove', None, None), (4, 2, 4, 'new', 1, None),
                ]:
                    yield {'coin': 'SOL', 'side': 'B', 'price': '60', 'block_number': block, 'seq': seq,
                           'oid': oid, 'diff_type': kind, 'new_size': size, 'insert_before': before}

        c = Client()
        result = verify(c, 'SOL', 0, 180000)
        self.assertEqual(c.params, {'start': 1, 'end': 180000, 'limit': 10000})
        self.assertEqual(result['applied_diffs'], 4)
        self.assertEqual([r['last_block_number'] for r in result['checkpoints']], [2, 4])
        self.assertEqual([r['exact_levels'] for r in result['checkpoints']], [1, 1])
        self.assertFalse(any(r['position_only_mismatched_levels'] for r in result['checkpoints']))

    def test_pick_target_rejects_its_position_mismatch_but_reports_other_levels(self):
        def order(oid, price):
            return {'oid': oid, 'side': 'B', 'price': price, 'size': '1'}

        start = {('B', dec(60)): {1: dec(1), 2: dec(1)}, ('B', dec(59)): {3: dec(1)}}
        api = Book.from_snapshot([order(2, 60), order(1, 60), order(3, 59)])
        capture = SimpleNamespace(initial=start, raw_blocks=[(2, []), (3, [])], block_times={2: 1, 3: 2},
                                  api_checkpoints={1: (2, api), 2: (3, api)})
        ranked = [{'join': dict(order(oid, price), block_number=2), 'fill': {'block_number': 3}}
                  for oid, price in [(1, 60), (3, 59)]]
        winner, receipts, _, rejected = pick_target(None, 'SOL', capture, ranked)
        self.assertEqual(winner['join']['oid'], 3)
        self.assertEqual([item['oid'] for item in rejected], [1])
        self.assertTrue(all(not r['position_exact'] for r in receipts))
        self.assertTrue(all(r['position_only_mismatched_levels'] == [{'side': 'B', 'price': '60'}]
                            for r in receipts))
        api.change(('B', dec(60)), 2, 'update', 2)
        with self.assertRaisesRegex(GapError, 'membership/size'):
            pick_target(None, 'SOL', capture, ranked)

    def test_pagination_preserves_cursor_and_stops_on_defined_breaks(self):
        class Pages(oxa.Client):
            def __init__(self, responses):
                self.responses = iter(responses)
                self.cursors = []

            def get(self, path, params=None, kind='rows'):
                self.cursors.append((params or {}).get('cursor'))
                return next(self.responses)

        first = {'data': [1], 'meta': {'has_more': True, 'next_cursor': 'a%2Bb=='}}
        last = {'data': [2], 'meta': {'has_more': False}}
        client = Pages([first, last])
        self.assertEqual(list(oxa.Client.pages(client, '/v1/test')), [1, 2])
        self.assertEqual(client.cursors, [None, 'a%2Bb=='])
        for broken in (first, {'data': [], 'meta': {'has_more': True}},
                       {'data': [2], 'meta': {'count': 4, 'has_more': False}}):
            with self.subTest(broken=broken), self.assertRaises(GapError):
                list(oxa.Client.pages(Pages([first, broken]), '/v1/test'))

    def test_l2_cancel_scenarios_diverge_on_same_aggregate_decrease(self):
        self.assertEqual(scenario(*map(dec, (50, 50, 100, 70, 10))), (20, 40))
        self.assertEqual(scenario(*map(dec, (20, 40, 70, 100, 0))), (20, 70))


class LiveFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads((FIXTURES / 'target_level.json').read_text())

    def test_live_level_replays_exact_api_end_membership_size_and_order(self):
        self.assertEqual(verify_fixture(self.fixture), self.fixture['expected_end_queue'])

    def test_every_single_event_omission_breaks_the_fixture_manifest(self):
        rows = self.fixture['events']
        for i in range(len(rows)):
            with self.subTest(event=event_key(rows[i])), self.assertRaisesRegex(GapError, 'event count or digest'):
                verify_fixture(dict(self.fixture, events=rows[:i] + rows[i + 1:]))

    def regenerated_manifest(self, rows):
        return dict(self.fixture, events=rows, event_count=len(rows), event_sha256=digest(rows))

    def test_native_replay_rejects_missing_new_and_state_rejects_missing_remove(self):
        rows = self.fixture['events']
        for i, kind, reason in [(0, 'new', 'insert_before references never-seen'),
                                (4, 'remove', 'target-level checkpoint mismatch')]:
            self.assertEqual(rows[i]['diff_type'], kind)
            modified = self.regenerated_manifest(rows[:i] + rows[i + 1:])
            with self.subTest(kind=kind), self.assertRaisesRegex(GapError, reason):
                verify_fixture(modified)

    def test_native_replay_rejects_swapped_fixture_events(self):
        a, b, *rest = self.fixture['events']
        with self.assertRaisesRegex(GapError, 'not strictly after'):
            verify_fixture(self.regenerated_manifest([b, a, *rest]))


if __name__ == '__main__':
    unittest.main()
