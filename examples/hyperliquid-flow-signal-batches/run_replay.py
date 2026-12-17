"""Compare signals after each trade and once per execution millisecond.

python run_replay.py
python run_replay.py --symbol BTC --days 1 --end 2026-12-17
python run_replay.py --thresholds 1000000 3000000 --shuffles 20 --page-limit 5000

Both detectors start armed with zero history. State carries across days in
one run; separate daily replays need not match a continuous replay. Only
trade times are checked. Outputs go in data/ after validation and rendering.
"""
import argparse
from contextlib import contextmanager
from decimal import Inexact, localcontext
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import flow_signal as f
import oxa
from charts import draw, usd


@contextmanager
def run_lock(out):
    """Serialize replays without ever taking over a pre-existing lock."""
    out.mkdir(parents=True, exist_ok=True)
    lock = out / 'replay.lock'
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise SystemExit(f'{lock} exists. Check for another replay before retrying.') from None
    try:
        os.write(fd, f'{os.getpid()}\n'.encode())
        yield
    finally:
        try:
            if os.path.samestat(os.fstat(fd), lock.lstat()):
                lock.unlink()
        except FileNotFoundError:
            pass
        finally:
            os.close(fd)


def publish(summary, out):
    """Stage all files before replacing charts; publish the summary last."""
    out.mkdir(exist_ok=True, parents=True)
    failure = out / 'failed_proof.json'
    with TemporaryDirectory(dir=out) as d:
        stage = Path(d)
        result = stage / 'summary.json'
        result.write_text(json.dumps(summary, indent=2, allow_nan=False) + '\n')
        if not summary['grouping_proof']['passed']:
            result.replace(failure)
            raise SystemExit(f'Grouping or paging proof failed; see {failure}')
        draw(summary, stage)
        (stage / 'signals_vs_blocks.png').replace(out / 'signals_vs_blocks.png')
        chart = out / 'example_block.png'
        if summary['example'] is not None:
            (stage / chart.name).replace(chart)
        else:
            chart.unlink(missing_ok=True)
        failure.unlink(missing_ok=True)
        result.replace(out / result.name)


def describe(row, repeats):
    pct = row['unmatched_pct']
    rate = 'n/a' if pct is None else f'{pct:.1f}%'
    shuffle = row['shuffle']
    if not shuffle['identical_block_events']:
        raise ValueError('Grouped signals changed')
    reset_word = 'difference' if row['state_diverged'] == 1 else 'differences'
    return (f"{usd(row['threshold'])}: {row['per_fill']:,} per trade, {row['block_group']:,} grouped. "
            f"{row['unmatched_per_fill']:,} unmatched ({rate}): "
            f"{row['not_confirmed']:,} shortfall, {row['reversed']:,} opposite, "
            f"{row['state_diverged']:,} reset {reset_word}. {row['block_missed']:,} grouped only. "
            f"Changed sequences: {shuffle['changed_time_or_side']:,}/{repeats:,} per trade, "
            f"{shuffle['grouped_changed_time_or_side']:,}/{repeats:,} grouped.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--symbol', default=f.SYMBOL,
                   help='Uppercase Hyperliquid core perp symbol. Default BTC.')
    p.add_argument('--days', type=int, default=f.DAYS,
                   help='1 to 30 whole UTC days (default 1); use at most 29 on Free with --end unset')
    p.add_argument('--end', help='Exclusive YYYY-MM-DD, no later than today UTC (default)')
    p.add_argument('--thresholds', type=int, nargs='+', default=f.THRESHOLDS, help='Whole USD')
    p.add_argument('--shuffles', type=int, default=f.SHUFFLES)
    p.add_argument('--page-limit', type=int, default=f.PAGE_LIMIT,
                   help='1 to 50000 rows on the main trade query. Checks have fixed limits. '
                        'The 2500-credit guard counts cached pages and reserves a full next page.')
    p.add_argument('--allow-single-leg', action='store_true',
                   help='Accept incomplete trades; infer taker direction from a lone maker')
    a = p.parse_args()
    if not re.fullmatch(r'[A-Z0-9]+', a.symbol) or not a.symbol.isupper():
        p.error('--symbol must be an uppercase Hyperliquid core perp symbol, e.g. BTC.')
    if not 1 <= a.days <= 30:
        p.error('--days must be 1 to 30 (default 1).')
    if not 1 <= a.page_limit <= 50_000 or a.shuffles < 1 or min(a.thresholds) < 1:
        p.error('Use positive thresholds, positive shuffles and page limit 1 to 50000')
    start, end = oxa.window(a.days, a.end)
    out = Path('data')
    with run_lock(out):
        run(a, start, end, out)


def run(a, start, end, out):
    client = f.Archive()
    with localcontext() as ctx:
        ctx.prec = 50
        ctx.traps[Inexact] = True
        summary = f.replay(client, a.symbol, start, end, sorted(set(a.thresholds)),
                           a.shuffles, a.page_limit, allow_single_leg=a.allow_single_leg)
    print(client.receipt())
    summary['usage'] = dict(empty_cache_credits=client.credits, empty_cache_pages=client.requests,
                            fetched=client.fetched, cache_hits=client.cache_hits,
                            fresh_credits=client.fresh_credits)
    if not client.fetched:
        summary['usage'].update(rerun_requests=client.fetched, rerun_credits=client.fresh_credits)
    publish(summary, out)
    print(f"{a.symbol} [{summary['start']}, {summary['end_exclusive']}): "
          f"{summary['trades']:,} trades, {summary['block_groups']:,} timestamp groups.")
    print(summary['coverage'])
    if a.allow_single_leg:
        print(f"Single-leg trades allowed: {summary['single_leg']:,}, inferred from maker: {summary['maker_only']:,}.")
    for row in summary['thresholds']:
        print(describe(row, a.shuffles))
    print('Wrote data/summary.json and data/signals_vs_blocks.png.')
    print('Wrote data/example_block.png.' if summary['example'] else 'No qualifying aggregate example.')


if __name__ == '__main__':
    main()
