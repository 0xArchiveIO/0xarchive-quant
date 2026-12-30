import unittest

from fill_prob import (
    PRIVILEGED_KEYS,
    fit_logistic,
    partition_horizon,
    predict_logistic,
    score_probs,
    score_window_data,
    summarize_windows,
)
from replay import Book


def _diff(block, seq, oid, diff_type, side, price, new_size):
    return {
        'block_number': block,
        'seq': seq,
        'oid': oid,
        'diff_type': diff_type,
        'side': side,
        'price': str(price),
        'new_size': str(new_size) if new_size is not None else None,
    }


class FillProbTest(unittest.TestCase):
    def test_partition_horizon_boundary_and_censoring(self):
        obs = [
            ('fill_fast', 1000, [1.0, 0.0], 0.5, {}),
            ('fill_tie', 1000, [1.0, 0.0], 0.5, {}),
            ('cancel_early', 1000, [1.0, 0.0], 0.5, {}),
            ('cancel_tie', 1000, [1.0, 0.0], 0.5, {}),
            ('open_at_end', 1000, [1.0, 0.0], 0.5, {}),
            ('survive_past', 1000, [1.0, 0.0], 0.5, {}),
            ('incomplete', 1500, [1.0, 0.0], 0.5, {}),
        ]
        exits = {
            'fill_fast': (1500, 'fill'),
            'fill_tie': (2000, 'fill'),
            'cancel_early': (1600, 'cancel'),
            'cancel_tie': (2000, 'cancel'),
            'open_at_end': (2000, 'open'),
            'survive_past': (2500, 'cancel'),
            'incomplete': (2200, 'fill'),
        }
        part = partition_horizon(obs, exits, horizon_ms=1000, horizon_end=2000)
        self.assertEqual(part['eligible'], 6)
        self.assertEqual(part['censored'], 2)
        self.assertEqual(part['uncensored_idx'], [0, 1, 4, 5])
        self.assertEqual(part['y_fill'], [1.0, 1.0, 0.0, 0.0])
        self.assertEqual(part['obs_observed'], [1.0, 1.0, 0.0, 0.0, 1.0, 1.0])

    def test_weighted_scoring_differs_from_unweighted(self):
        probs, targets, weights = [0.1, 0.6], [0.0, 1.0], [1.0, 3.0]
        unweighted = score_probs(probs, targets)
        weighted = score_probs(probs, targets, weights=weights)
        self.assertAlmostEqual(unweighted['brier'], 0.085, places=6)
        self.assertAlmostEqual(weighted['brier'], 0.1225, places=6)

    def test_logistic_fit(self):
        X = [[1.0, -2.0], [1.0, -1.0], [1.0, 1.0], [1.0, 2.0]]
        y = [0.0, 0.0, 1.0, 1.0]
        w = fit_logistic(X, y, l2=0.1)
        self.assertLess(predict_logistic(w, [1.0, -2.0]), 0.3)
        self.assertGreater(predict_logistic(w, [1.0, 2.0]), 0.7)

    def test_end_to_end_split_partial_fill_reprice_and_no_privileged_keys(self):
        # 4-minute synthetic window (begin=0, middle=120_000ms, end=240_000ms)
        # Training half has a partial fill + reprice + surviving order; test half has fill + nonfill.
        opening = Book.from_snapshot([
            {'oid': 1, 'side': 'B', 'price': '100', 'size': '5'},
            {'oid': 2, 'side': 'B', 'price': '100', 'size': '5'},
        ])
        blocks = [
            # Train half (< 120_000): oid 10, 11 join; oid 12 joins within 400ms (for jump);
            # oid 1 (size 5) unmatched cancel; oid 12 (size 4) matched cancel; oid 10 partial fill; oid 11 reprice
            (1, 10_000, [_diff(1, 1, 10, 'new', 'B', 100, 3), _diff(1, 2, 11, 'new', 'B', 100, 2)]),
            (2, 10_100, [_diff(2, 1, 12, 'new', 'B', 100, 4)]),
            (3, 10_200, [_diff(3, 1, 1, 'remove', 'B', 100, None)]),
            (4, 10_300, [_diff(4, 1, 12, 'remove', 'B', 100, None)]),
            (5, 11_000, [_diff(5, 1, 10, 'update', 'B', 100, 1)]),  # partial fill on oid 10
            (6, 12_500, [_diff(6, 1, 11, 'new', 'B', 99, 2)]),      # reprice on oid 11
            # Test half (>= 120_000): oid 20 joins, gets filled at +500ms; oid 21 joins, stays open
            (7, 130_000, [_diff(7, 1, 20, 'new', 'B', 100, 2), _diff(7, 2, 21, 'new', 'B', 100, 3)]),
            (8, 130_400, [_diff(8, 1, 2, 'remove', 'B', 100, None)]),
            (9, 130_800, [_diff(9, 1, 20, 'remove', 'B', 100, None)]),  # fill on oid 20
            (10, 132_000, [_diff(10, 1, 22, 'new', 'B', 100, 1)]),
        ]
        fills = {(5, 1): '2', (9, 1): '2'}
        window = {'opening': opening, 'blocks': blocks, 'fills': fills}
        res = score_window_data(window, 'SOL', 0, 4, [1000], view='block')
        est = res['horizons']['1000']['estimators']
        self.assertIn('no_queue', est)
        self.assertIn('train_prevalence', est)
        self.assertIn('power_2', est)
        self.assertTrue(PRIVILEGED_KEYS.isdisjoint(est.keys()))

    def test_full_precision_win_counts(self):
        s0 = score_probs([0.100001, 0.900000], [0.0, 1.0])
        self.assertGreater(s0['brier'], 0.01)
        win = {
            'horizons': {
                '1000': {
                    'eligible': 10,
                    'uncensored': 8,
                    'censored': 2,
                    'censored_rate': 0.2,
                    'prevalence': 0.5,
                    'estimators': {
                        'no_queue': {'brier': 0.0100004, 'ece': 0.0, 'ipow_brier': 0.01, 'ipow_ece': 0.0},
                        'power_2': {'brier': 0.0100001, 'ece': 0.0, 'ipow_brier': 0.01, 'ipow_ece': 0.0},
                    },
                }
            }
        }
        tot = summarize_windows([win], [1000])
        self.assertEqual(tot['horizons']['1000']['windows_beating_no_queue_brier']['power_2'], 1)


if __name__ == '__main__':
    unittest.main()
