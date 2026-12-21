"""Generate nautilus_late_trade_false_fill.ipynb from readable cells."""

from pathlib import Path
from textwrap import dedent

import nbformat as nb


def md(text):
    return nb.v4.new_markdown_cell(dedent(text).strip())


def code(text):
    return nb.v4.new_code_cell(dedent(text).strip())


cells = [
    md('''
        # Test NautilusTrader's late-trade fill on Hyperliquid data

        NautilusTrader issue [#6000](https://github.com/nautechsystems/nautilus_trader/issues/6000)
        reports that when a trade arrives after the book update for the same
        execution, the backtest engine can count that volume out of the queue
        twice and fill a resting order that should not fill. The issue uses a
        synthetic example. This notebook finds Hyperliquid BTC executions whose
        trade rows and L4 book diffs agree, replays one in NautilusTrader in five
        arrival sequences, and replays every execution in the hour that meets the
        replay condition.

        Use Python 3.13 or 3.14. Install with `python -m pip install -r requirements.txt`
        and put `OXARCHIVE_API_KEY` in this folder's `.env` or your environment.
        The run reads 146 pages, estimated at 325 credits from an empty cache.
        '''),
    code('''
    import json
    import os
    import platform
    from importlib import metadata
    from decimal import Decimal
    from pathlib import Path

    from dotenv import load_dotenv
    import nautilus_trader as nt

    import charts
    import late_fill as lf
    import oxa
    import pipeline as pl
    import replay
    from archive import Archive
    from book import utc

    load_dotenv()
    SYMBOL = "BTC"
    lf.require_btc(SYMBOL)
    DAY = "2026-12-20"  # published run. Free keys read the last 30 days to the second: after 2027-01-19 12:00 UTC, set a recent date
    START, END = lf.day_window(DAY)   # 12:00 to 13:00 UTC; lf.default_window() gives yesterday instead
    for stale in ("summary.json", "timeline.png", "filled_by_order.png"):
        Path(stale).unlink(missing_ok=True)   # outputs of an earlier run must not pass for this one
    client = Archive("data/cache")
    print(f"NautilusTrader {nt.__version__}")
    print(f"Snapshot at {utc(START)}; events from {utc(START + 1)} to {utc(END)} (exclusive); {SYMBOL}")
    '''),
    md('''
        ## 1. Fetch the hour

        The L4 book at 12:00:00.000 UTC, every trade row and L4 diff from
        12:00:00.001 up to 13:00:00.000 UTC, and the L4 book at 13:00 UTC to check
        the rebuild. Account fields are removed from each page as it is read.
        '''),
    code('''
    data = pl.fetch(client, SYMBOL, START, END)
    print(f"start snapshot block {data['snapshot_block']:,}: {len(data['book'].locations):,} resting orders")
    print(f"{len(data['trades']):,} trade legs, {len(data['diffs']):,} L4 diffs")
    print(f"end snapshot block {data['end_snapshot_block']:,}: {len(data['end_book'].locations):,} resting orders")
    print(client.receipt())
    '''),
    md('''
        ## 2. Pick one execution

        Steps, applied in block order:

        1. the two fill rows agree on block, price, size and exchange time, with one taker and one maker on opposite sides;
        2. in that block, the maker's order shrinks by exactly the trade size in the L4 diffs;
        3. no other L4 event or maker fill changes that side and price in the block;
        4. the level held more than the trade before the block, so an order at the back of the queue should not fill;
        5. the level left after the trade is smaller than the trade, so subtracting the trade a second time goes past the back of the queue.

        The overshoot is the trade size minus the level left after it. Among the
        executions that pass all five steps, the notebook takes the largest
        overshoot (ties by block, event index and trade ID). The test order is the
        overshoot rounded up to a lot (0.00001 BTC), capped at half the level left
        after the trade rounded down to a lot, and never below one lot. The rule
        uses the execution's outcome to build a test; it is not a trading rule.

        The cell also rebuilds the book to 13:00 UTC and compares every price level
        with the archive's 13:00 L4 snapshot.
        '''),
    code('''
    counts, eligible, times, final_book = pl.select(data)
    stages = [
        ("trade legs", counts["legs"]),
        ("distinct trades", counts["candidates"]),
        ("1. paired legs", counts["a"]),
        ("2. maker diff equals trade size", counts["b"]),
        ("3. level changes by exactly the trade size", counts["c"]),
        ("4. level larger than the trade before", counts["d"]),
        ("5. level smaller than the trade after", counts["e"]),
    ]
    for name, n in stages:
        print(f"{n:>8,}  {name}")
    pick = lf.choose(eligible)
    negative = lf.choose_negative(eligible)   # an execution with no positive excess
    delays, gaps = pl.delays_ns(times)
    reconciliation, unequal = pl.reconcile_end(data, final_book)
    book_exceptions = final_book.exceptions()
    print("rebuilt book vs end snapshot:", reconciliation)
    print("book exceptions:", book_exceptions)
    if not eligible:
        outcome = "no_eligible_executions"
    elif pick is None:
        outcome = "no_false_fill_capable_execution"
    elif delays is None:
        outcome = "no_block_gaps"
    else:
        outcome = "completed"
    print("outcome:", outcome)
    if pick is not None:
        pl.require_clean_at(unequal, pick)
        print()
        print("Selected:", {k: str(v) for k, v in pick.items() if k in
              ("block", "time_utc", "trade_id", "maker", "taker", "price", "size", "before", "after", "order")})
    '''),
    md('''
        ### Cross-check against the archive's L2 snapshots

        Each 20-level L2 snapshot within 3 seconds of the block (inside the hour)
        is compared with the level rebuilt from L4 diffs up to that time, at the
        selected price only. A price missing from a snapshot counts as empty only
        when it falls inside the snapshot's 20 levels; otherwise it is left out.
        '''),
    code('''
    checks, l2 = [], None
    if pick is not None:
        t = pick["time_ms"]
        lo, hi = max(t - 3000, START), min(t + 3000, END)
        native = list(client.rows(f"orderbook/{SYMBOL}/history", lo, hi))
        checks = lf.native_check(data["book"], data["diffs"], native, pick["maker"], pick["price"], t, lo=START, hi=END)
        l2 = lf.native_summary(checks)
        for c in checks:
            print(utc(c["time_ms"]), c["kind"], "native", c["native"], "L4", c["l4"], "match" if c["equal"] else "")
        print(l2)
    '''),
    md('''
        ## 3. Replay it in NautilusTrader

        NautilusTrader starts from the ten best rebuilt levels on each side just
        before the block (plus the execution price if it is deeper), then gets one
        aggregated level update and one trade. It does not replay the full L4 event
        sequence. The test order is a post-only limit at the execution price,
        behind all displayed size. Both events keep the same exchange time
        (`ts_event`, the block time); only the arrival time (`ts_init`) changes:

        - trade first, book update 1 ms or 69 ms later;
        - book update first, trade 1 ms or 69 ms later;
        - same arrival time, trade first.

        69 ms is the median time between successive blocks in the published hour's
        L4 diffs; the code computes it for whatever hour you choose.
        '''),
    code('''
    case = results = filled = books = extra = None
    if outcome == "completed":
        books, extra = pl.levels_before(data, [p for p in (pick, negative) if p is not None])
        case = pl.case_for(pick, books)
        print("block delays (ms):", gaps)
        results = replay.orderings(case, delays)
        filled = pl.fills(results)
        print(f"Queue ahead {case['before']}, trade {case['size']}, level after {case['after']}, "
              f"order {case['order']}, excess if subtracted twice {pick['late_excess']}")
        for k, v in results.items():
            print(f"{k:<30} filled {v['filled']} of {v['submitted']}  arrival: {' -> '.join(v['events'])}")
    '''),
    md('''
        ## 4. Regression check

        Counting the trade once leaves volume ahead of the test order, so the
        expected fill is zero. PASS means the test order got no fill in all five
        sequences; FAIL means at least one sequence filled it.

        Positive control: the same execution with nothing displayed ahead of the
        order. It should fill in every sequence, which shows the zeros are not an
        engine that ignores trades.
        '''),
    code('''
    passed = bad = positive = positive_case = None
    if outcome == "completed":
        bad = {k: v for k, v in filled.items() if Decimal(v) != 0}
        passed = not bad
        print(f"NautilusTrader {nt.__version__}:", "PASS" if passed else "FAIL")
        if not passed:
            print("arrival sequences with a simulated fill:", bad)
        # Positive control: the same execution, our order with nothing displayed ahead of it. It should fill.
        positive_case = pl.positive_case(case)
        positive = pl.positive_summary(replay.orderings(positive_case, delays), case["order"])
        print("positive control:", positive)
    '''),
    md('''
        ### Control: NautilusTrader 1.231.0

        The same case and the positive control run in a second environment through
        `control_run.py`. To include it, make a second virtual environment and
        point the notebook at its Python:

        ```
        python3.14 -m venv ../venv-control
        ../venv-control/bin/pip install nautilus_trader==1.231.0
        NAUTILUS_CONTROL_PYTHON=../venv-control/bin/python python -m jupyter lab nautilus_late_trade_false_fill.ipynb
        ```

        Without `NAUTILUS_CONTROL_PYTHON` this cell is skipped. If it is set and
        the control fails, the run stops.
        '''),
    code('''
    control, control_status = None, "not_requested"
    control_python = os.environ.get("NAUTILUS_CONTROL_PYTHON")
    if control_python and outcome != "completed":
        control_status = "not_run_no_execution"
    elif control_python:
        control = pl.control(case, delays, positive_case, control_python, str(Path.cwd()))
        control_status = control["status"]
        if control_status != "completed":
            raise RuntimeError(f"The requested control run failed: {control['error']}")
        print(f"{control['version']} (Python {control['python']}): " +
              ", ".join(f"{k} {v['filled']}" for k, v in control["orderings"].items()))
        print("positive control:", pl.positive_summary(control["positive"], case["order"]))
    else:
        print("NAUTILUS_CONTROL_PYTHON not set: control row skipped")
    '''),
    md('''
        ### Control: an execution with no overshoot

        The first execution that passes steps 1 to 4 and whose level after the
        trade is larger than the trade. A second subtraction cannot reach the
        back of the queue, so a one-lot order behind it should not fill in any
        sequence.
        '''),
    code('''
    negative_result = None
    if outcome == "completed" and negative is not None:
        case_n = pl.case_for(negative, books)
        results_n = replay.orderings(case_n, delays)
        negative_result = dict(block=negative["block"], size=str(negative["size"]), level_before=str(negative["before"]),
                               level_after=str(negative["after"]), submitted=case_n["order"], filled=pl.fills(results_n))
        print(f"block {negative['block']}: trade {case_n['size']}, level {case_n['before']} -> {case_n['after']}")
        print(negative_result["filled"])
    elif outcome == "completed":
        print("no execution with zero excess in this window")
    '''),
    md('''
        ## 5. Every execution in the hour that passes all five steps

        Each is replayed with its own test order, sized by the same rule, once with
        the book update 69 ms first and once with the trade 69 ms first. The
        archive does not show which arrival order a live feed delivered.
        '''),
    code('''
    how_often = dict(executions_passing_1_to_3=counts["c"], executions_passing_1_to_4=counts["d"],
                     executions_passing_1_to_5=counts["e"])
    extra_level_cases = len(extra) if extra else 0
    if outcome == "completed":
        wide = [e for e in eligible if e["late_excess"] > 0]
        wide_books, wide_extra = pl.levels_before(data, wide)
        sweep_summary, sweep_cases = pl.sweep(wide, wide_books, delays["block"])
        Path("data").mkdir(exist_ok=True)
        Path("data/sweep_cases.json").write_text(json.dumps(sweep_cases))   # per-case rows stay local
        how_often.update(sweep_summary)
        extra_level_cases = len(extra | wide_extra)
    print(how_often)
    '''),
    md('''
        ## 6. Charts
        '''),
    code('''
    control_ok = control_status == "completed"
    if outcome == "completed":
        s_chart = dict(filled=filled, submitted=case["order"], version=nt.__version__,
                       delay_ms={k: v // 1_000_000 for k, v in delays.items()},
                       control_filled=pl.fills(control["orderings"]) if control_ok else None,
                       control_version=control["version"] if control_ok else None)
        charts.timeline(case, s_chart, "timeline.png")
        charts.bars(s_chart, "filled_by_order.png")
        from IPython.display import Image, display
        display(Image("timeline.png", width=390))
        display(Image("filled_by_order.png", width=390))
    else:
        print("No execution to chart:", outcome)
    '''),
    md('''
        ## 7. Save the numbers
        '''),
    code('''
    this_run = dict(api_pages=client.requests, credits_estimated=client.credits,
                    pages_fetched=client.fetched, credits_fetched=client.fresh_credits,
                    pages_from_cache=client.cache_hits)
    kind = "warm" if not client.fetched else "cold" if not client.cache_hits else "mixed"
    receipt = Path("data") / f"cold_receipt_{SYMBOL}_{START}_{END}.json"   # one per window and symbol
    if kind == "cold":
        Path("data").mkdir(exist_ok=True)
        receipt.write_text(json.dumps(this_run))
    cold = json.loads(receipt.read_text()) if receipt.exists() else None
    done = outcome == "completed"
    summary = dict(
        outcome=outcome,
        versions=dict(nautilus_trader=nt.__version__, control=control["version"] if control_ok else None,
                      requires_python={nt.__version__: metadata.metadata("nautilus_trader")["Requires-Python"],
                                       **({control["version"]: control["requires_python"]} if control_ok else {})},
                      python=platform.python_version(), control_python=control["python"] if control_ok else None,
                      upstream=lf.UPSTREAM),
        window=dict(symbol=SYMBOL, **{k: data["window"][k] for k in ("snapshot_at", "events_from", "events_to_exclusive")}),
        selection_rule=lf.RULE + " " + lf.EXTRA_RULE, base_depth_per_side=lf.DEPTH, extra_level_cases=extra_level_cases,
        stage_counts=counts, book_exceptions=book_exceptions,
        reconciliation=dict(end_snapshot_at=data["window"]["end_snapshot_at"], **reconciliation),
        selected=dict(block=pick["block"], time_utc=pick["time_utc"], price=str(pick["price"]),
                      size=str(pick["size"]), maker_side=pick["maker"], taker_side=pick["taker"],
                      level_before=str(pick["before"]), level_after=str(pick["after"]),
                      queue_ahead=str(pick["queue_ahead"]), order_size=str(pick["order"]),
                      excess_if_subtracted_twice=str(pick["late_excess"]), event_index=pick["event_index"],
                      trade_id=str(pick["trade_id"])) if pick else None,
        delay_ms={k: v // 1_000_000 for k, v in delays.items()} if delays else None, block_gaps=gaps,
        filled=filled, submitted=case["order"] if done else None,
        regression=dict(passed=passed, failing_orderings=sorted(bad)) if done else None,
        positive_control=({nt.__version__: positive,
                           **({control["version"]: pl.positive_summary(control["positive"], case["order"])} if control_ok else {})}
                          if done else None),
        control=dict(status=control_status, version=control["version"], filled=pl.fills(control["orderings"])) if control_ok
                else dict(status=control_status),
        effective_settings={nt.__version__: replay.settings(), **({control["version"]: control["settings"]} if control_ok else {})},
        negative_control=negative_result,
        native_l2_check=l2, how_often=how_often,
        credits=dict(this_run_kind=kind, this_run=this_run, cold=cold),
    )
    Path("summary.json").write_text(json.dumps(summary, indent=2) + "\\n")
    print(client.receipt())
    print(json.dumps(summary["regression"]))
    '''),
]

notebook = nb.v4.new_notebook(cells=cells)
notebook.metadata["kernelspec"] = {"display_name": "Python 3", "language": "python", "name": "python3"}
nb.write(notebook, Path(__file__).with_name("nautilus_late_trade_false_fill.ipynb"))
