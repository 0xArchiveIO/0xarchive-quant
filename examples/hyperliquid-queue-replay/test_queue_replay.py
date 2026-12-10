import json
from pathlib import Path
import unittest

from replay import Book, GapError, compare, event_key, match_makers, ordered_blocks
from queue_replay import verify


class ReplayTests(unittest.TestCase):
    def test_literal_priority_insertion_and_zero_update(self):
        book = Book()
        level = ('B', 60)
        book.change(level, 1, 'new', 10)
        book.change(level, 2, 'new', 20)
        book.change(level, 3, 'new', 30, 2)
        book.change(level, 1, 'update', 0)
        self.assertEqual(list(book.levels[level].items()), [(3, 30), (2, 20)])

    def test_invalid_mutation_stops(self):
        book = Book()
        level = ('B', 60)
        book.change(level, 1, 'new', 10)
        for args in [(level, 1, 'new', 5), (level, 2, 'update', 6),
                     (level, 2, 'remove', 0), (level, 3, 'new', 15, 99),
                     (('A', 60), 3, 'new', 15, 1)]:
            with self.subTest(args=args), self.assertRaises(GapError):
                book.change(*args)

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

    def test_live_zero_update_followed_by_remove_is_fatal(self):
        excerpt = json.loads((Path(__file__).parent / 'fixtures/zero_update_then_remove.json').read_text())
        update, remove = excerpt['diffs']
        book = Book.from_snapshot([excerpt['resting_order']])
        old, new = book.apply(update)
        self.assertEqual(new, 0)
        self.assertNotIn(update['oid'], book.locations)
        matched, stats = match_makers([excerpt['maker']], [(update, old - new)])
        self.assertEqual(matched, {event_key(update): old})
        self.assertEqual(stats['maker_row_match_rate'], 1)
        with self.assertRaisesRegex(GapError, r'\(1251274547, 1020\): remove .* not resting'):
            book.apply(remove)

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

    def test_dropping_a_new_or_a_remove_breaks_later_identity(self):
        level = ('B', 60)
        actions = [(level, 1, 'new', 2), (level, 1, 'remove', 0), (level, 1, 'new', 5)]
        for missing in range(2):
            book = Book()
            with self.subTest(missing=missing), self.assertRaises(GapError):
                for i, event in enumerate(actions):
                    if i != missing:
                        book.change(*event)


if __name__ == '__main__':
    unittest.main()
