"""Censoring-aware P(Fill by H) companion benchmark on Hyperliquid L4-to-L2 windows.

Controlled substitution experiment comparing block-level L2 queue rules on
first matched maker fill (including partial fills) before first modification
or withdrawal:
  1. Partitions each covered (t, H) into:
       - fill (y=1): matched maker fill in (t, t+H] before any cancel/modify
       - uncensored non-fill (y=0): order remains open through t+H
       - censored: owner cancel/modify/reprice in (t, t+H] before filling
  2. Fits one shared forward logistic model P(Fill by H | x_t, a_true) on
     the uncensored first-half training set, alongside a no-queue control
     P(Fill by H | x_t) and training-prevalence baseline, then substitutes
     each deployable L2 rule's a_hat at test time on the second half.
  3. Reports Brier score, 10-bin ECE, censoring rate, and an inverse
     probability of label observation weighting (IPOW) sensitivity check.

Usage:
    python fill_prob.py                  # SOL, 10 minutes
    python fill_prob.py --published      # the 18 windows in the README
"""
import argparse
import json
import math
from pathlib import Path

import oxa
from benchmark import PUBLISHED, constants, replay as queue_replay
from replay import GapError, millis, utc
from window import MINUTE_MS, load

HERE = Path(__file__).resolve().parent
DEFAULT_HORIZONS_MS = (1000, 5000, 10000)
PRIVILEGED_KEYS = {'l4_oracle', 'true_adds', 'true_cancels', 'true_cancels_and_adds'}


def _sigmoid(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-min(z, 30.0)))
    ez = math.exp(max(z, -30.0))
    return ez / (1.0 + ez)


def _solve_linear(A, b):
    """Gaussian elimination with partial pivoting for small dense systems."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        M[col], M[piv] = M[piv], M[col]
        diag = M[col][col]
        if abs(diag) < 1e-12:
            continue
        for r in range(col + 1, n):
            factor = M[r][col] / diag
            if factor == 0.0:
                continue
            for c in range(col, n + 1):
                M[r][c] -= factor * M[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        diag = M[r][r]
        if abs(diag) < 1e-12:
            continue
        s = M[r][n] - sum(M[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / diag
    return x


def fit_logistic(X, y, l2=1.0, max_iter=12):
    """Fit L2-regularized logistic regression via IRLS (Newton-Raphson)."""
    d = len(X[0])
    w = [0.0] * d
    for _ in range(max_iter):
        grad = [l2 * w[j] if j > 0 else 0.0 for j in range(d)]
        H = [[(l2 if (i == j and i > 0) else 0.0) for j in range(d)] for i in range(d)]
        for row, target in zip(X, y):
            p = _sigmoid(sum(wj * xj for wj, xj in zip(w, row)))
            wt = max(1e-6, p * (1.0 - p))
            err = p - target
            for i in range(d):
                xi = row[i]
                grad[i] += err * xi
                wxi = wt * xi
                for j in range(i, d):
                    H[i][j] += wxi * row[j]
        for i in range(d):
            for j in range(i):
                H[i][j] = H[j][i]
        step = _solve_linear(H, grad)
        max_step = max(abs(s) for s in step)
        w = [wj - sj for wj, sj in zip(w, step)]
        if max_step < 1e-6:
            break
    return w


def predict_logistic(w, row):
    return _sigmoid(sum(wj * xj for wj, xj in zip(w, row)))


def score_probs(probs, targets, weights=None):
    """Weighted Brier score and 10-bin ECE."""
    n = len(targets)
    if n == 0:
        return {'brier': 0.0, 'ece': 0.0}
    if weights is None:
        weights = [1.0] * n
    w_sum = sum(weights)
    if w_sum <= 0:
        return {'brier': 0.0, 'ece': 0.0}
    brier = sum(wt * (p - y) ** 2 for p, y, wt in zip(probs, targets, weights)) / w_sum
    bin_w = [0.0] * 10
    bin_p = [0.0] * 10
    bin_y = [0.0] * 10
    for p, y, wt in zip(probs, targets, weights):
        b = min(9, max(0, int(p * 10.0)))
        bin_w[b] += wt
        bin_p[b] += wt * p
        bin_y[b] += wt * y
    ece = sum(abs(bin_p[b] - bin_y[b]) for b in range(10) if bin_w[b] > 0) / w_sum
    return {'brier': brier, 'ece': ece}


def collect_observations(window, joined_from, joined_to, obs_end, fit, view='block'):
    """Collect per-observation L2 estimates, training true_ahead, and exits via benchmark.replay."""
    obs, exits = [], {}

    def on_close(target, stamp, book, level, order, others, age):
        if stamp >= obs_end:
            return
        touch_px = book.touch(level[0])
        dist_bps = abs(float(level[1] - touch_px)) / float(touch_px) * 1e4 if touch_px else 0.0
        ests = {
            name: min(1.0, max(0.0, e.ahead / others))
            for name, e in order.views[view].items()
            if name not in PRIVILEGED_KEYS
        }
        true_a = min(1.0, max(0.0, order.ahead / others))
        feat = [1.0, math.log1p(others), math.log1p(order.own), math.log1p(max(0, age) / 1000.0), math.log1p(dist_bps)]
        obs.append((target, stamp, feat, true_a, ests))

    def on_exit(oid, stamp, kind):
        exits.setdefault(oid, (stamp, kind))

    queue_replay(window, joined_from, joined_to, fit, on_close=on_close, on_exit=on_exit)
    last_stamp = window['blocks'][-1][1] if window['blocks'] else joined_from
    return obs, exits, last_stamp


def partition_horizon(obs, exits, horizon_ms, horizon_end):
    """Partition covered (t, H) into fill (y=1), uncensored non-fill (y=0), and censored."""
    uncensored_idx, y_fill, censored_count, eligible_count = [], [], 0, 0
    obs_flags, obs_rows = [], []
    for idx, (oid, stamp, feat, _, _) in enumerate(obs):
        h_end = stamp + horizon_ms
        if h_end > horizon_end:
            continue
        eligible_count += 1
        exit_stamp, exit_kind = exits[oid]
        if exit_kind == 'fill' and exit_stamp <= h_end:
            uncensored_idx.append(idx)
            y_fill.append(1.0)
            obs_flags.append(1.0)
            obs_rows.append(feat)
        elif exit_stamp > h_end or (exit_kind == 'open' and exit_stamp >= h_end):
            uncensored_idx.append(idx)
            y_fill.append(0.0)
            obs_flags.append(1.0)
            obs_rows.append(feat)
        else:
            censored_count += 1
            obs_flags.append(0.0)
            obs_rows.append(feat)
    return {
        'eligible': eligible_count,
        'censored': censored_count,
        'uncensored_idx': uncensored_idx,
        'y_fill': y_fill,
        'obs_X': obs_rows,
        'obs_observed': obs_flags,
    }


def score_window_data(window, symbol, begin, minutes, horizons_ms, view='block'):
    middle, end = begin + minutes * MINUTE_MS // 2, begin + minutes * MINUTE_MS
    fitting = dict(window, blocks=[b for b in window['blocks'] if b[1] < middle])
    fit = constants(queue_replay(fitting, begin, middle)[0])

    tr_obs, tr_exits, tr_end = collect_observations(fitting, begin, middle, middle, fit, view=view)
    te_obs, te_exits, te_end = collect_observations(window, middle, end + 1, end, fit, view=view)

    horizon_res = {}
    for h_ms in horizons_ms:
        tr_part = partition_horizon(tr_obs, tr_exits, h_ms, tr_end)
        te_part = partition_horizon(te_obs, te_exits, h_ms, te_end)
        if not tr_part['uncensored_idx'] or not te_part['uncensored_idx']:
            raise GapError(f'{symbol} {utc(begin)}: no uncensored observations at {h_ms}ms')

        X_tr_q = [tr_obs[i][2] + [tr_obs[i][3]] for i in tr_part['uncensored_idx']]
        X_tr_noq = [tr_obs[i][2] for i in tr_part['uncensored_idx']]
        w_fill = fit_logistic(X_tr_q, tr_part['y_fill'], l2=1.0)
        w_noq = fit_logistic(X_tr_noq, tr_part['y_fill'], l2=1.0)
        w_obs = fit_logistic(tr_part['obs_X'], tr_part['obs_observed'], l2=1.0)
        tr_prev = sum(tr_part['y_fill']) / len(tr_part['y_fill'])

        te_idx = te_part['uncensored_idx']
        y_te = te_part['y_fill']
        raw_ipow = [min(20.0, 1.0 / max(0.05, predict_logistic(w_obs, te_obs[i][2]))) for i in te_idx]
        mean_ipow = sum(raw_ipow) / len(raw_ipow)
        ipow_w = [wt / mean_ipow for wt in raw_ipow]
        ipow_ess = round((sum(ipow_w) ** 2) / sum(wt * wt for wt in ipow_w), 1)

        metrics = {}
        for base_name, probs in (
            ('train_prevalence', [tr_prev] * len(te_idx)),
            ('no_queue', [predict_logistic(w_noq, te_obs[i][2]) for i in te_idx]),
        ):
            raw = score_probs(probs, y_te)
            ipow = score_probs(probs, y_te, ipow_w)
            metrics[base_name] = {
                'brier': raw['brier'], 'ece': raw['ece'],
                'ipow_brier': ipow['brier'], 'ipow_ece': ipow['ece'],
            }

        for name in te_obs[te_idx[0]][4]:
            probs = [predict_logistic(w_fill, te_obs[i][2] + [te_obs[i][4][name]]) for i in te_idx]
            raw = score_probs(probs, y_te)
            ipow = score_probs(probs, y_te, ipow_w)
            metrics[name] = {
                'brier': raw['brier'], 'ece': raw['ece'],
                'ipow_brier': ipow['brier'], 'ipow_ece': ipow['ece'],
            }

        horizon_res[str(h_ms)] = {
            'eligible': te_part['eligible'],
            'uncensored': len(te_idx),
            'censored': te_part['censored'],
            'censored_rate': round(te_part['censored'] / max(1, te_part['eligible']), 4),
            'prevalence': round(sum(y_te) / len(y_te), 4),
            'ipow_ess': ipow_ess,
            'estimators': metrics,
        }

    return {'symbol': symbol, 'start': utc(begin), 'minutes': minutes, 'view': view, 'horizons': horizon_res}


def summarize_windows(windows, horizons_ms):
    out = {'windows': len(windows), 'horizons': {}}
    for h_ms in horizons_ms:
        hk = str(h_ms)
        names = list(windows[0]['horizons'][hk]['estimators'].keys())
        out['horizons'][hk] = {
            'eligible': sum(w['horizons'][hk]['eligible'] for w in windows),
            'uncensored': sum(w['horizons'][hk]['uncensored'] for w in windows),
            'censored': sum(w['horizons'][hk]['censored'] for w in windows),
            'mean_censored_rate': round(sum(w['horizons'][hk]['censored_rate'] for w in windows) / len(windows), 4),
            'mean_prevalence': round(sum(w['horizons'][hk]['prevalence'] for w in windows) / len(windows), 4),
            'estimators': {
                name: {
                    stat: round(sum(w['horizons'][hk]['estimators'][name][stat] for w in windows) / len(windows), 6)
                    for stat in ('brier', 'ece', 'ipow_brier', 'ipow_ece')
                }
                for name in names
            },
            'windows_beating_power_2_brier': {
                name: sum(
                    w['horizons'][hk]['estimators'][name]['brier']
                    < w['horizons'][hk]['estimators']['power_2']['brier']
                    for w in windows
                )
                for name in names
            },
            'windows_beating_no_queue_brier': {
                name: sum(
                    w['horizons'][hk]['estimators'][name]['brier']
                    < w['horizons'][hk]['estimators']['no_queue']['brier']
                    for w in windows
                )
                for name in names
            },
        }
    return out


def _round_metrics_for_json(total, windows, horizons_ms):
    for h_ms in horizons_ms:
        hk = str(h_ms)
        for name, stats in total['horizons'][hk]['estimators'].items():
            for stat in ('brier', 'ece', 'ipow_brier', 'ipow_ece'):
                stats[stat] = round(stats[stat], 6)
        for w in windows:
            for name, stats in w['horizons'][hk]['estimators'].items():
                for stat in ('brier', 'ece', 'ipow_brier', 'ipow_ece'):
                    stats[stat] = round(stats[stat], 6)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--symbol', default='SOL')
    parser.add_argument('--start', default='2026-12-22T12:00:00Z')
    parser.add_argument('--minutes', type=int, default=10)
    parser.add_argument('--published', action='store_true')
    parser.add_argument('--view', choices=('block', 'order'), default='block')
    parser.add_argument('--horizons', type=int, nargs='+', default=list(DEFAULT_HORIZONS_MS))
    parser.add_argument('--cache-dir', type=Path, default=HERE / 'data/cache')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()

    out = args.out or HERE / ('output' if args.published else 'data/run')
    client, windows = oxa.Client(args.cache_dir), []
    targets = PUBLISHED if args.published else [(args.symbol, args.start)]
    for symbol, start in targets:
        begin = millis(start)
        mins = 10 if args.published else args.minutes
        window = load(client, symbol, begin, mins)
        windows.append(score_window_data(window, symbol, begin, mins, args.horizons, view=args.view))
        w = windows[-1]
        h0 = str(args.horizons[0])
        print(
            f"{symbol} {w['start']} ({h0}ms): n={w['horizons'][h0]['uncensored']} "
            f"cens={w['horizons'][h0]['censored_rate']:.1%} prev={w['horizons'][h0]['prevalence']:.1%} | "
            f"brier noq={w['horizons'][h0]['estimators']['no_queue']['brier']:.5f} "
            f"p2={w['horizons'][h0]['estimators']['power_2']['brier']:.5f} "
            f"cb={w['horizons'][h0]['estimators']['cancels_behind']['brier']:.5f}",
            flush=True,
        )

    total = summarize_windows(windows, args.horizons)
    _round_metrics_for_json(total, windows, args.horizons)
    out.mkdir(parents=True, exist_ok=True)
    (out / f'fill_prob_{args.view}.json').write_text(json.dumps({'total': total, 'windows': windows}, indent=1) + '\n')
    print(f"\nWrote {out / f'fill_prob_{args.view}.json'}")


if __name__ == '__main__':
    main()
