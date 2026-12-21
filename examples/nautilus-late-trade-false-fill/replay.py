"""Run the two arrival sequences through a new BacktestEngine each time."""
from decimal import Decimal
import nautilus_trader as nt
from book import GapError, non_negative  # GapError is re-exported for the sibling oxa.py helper

SUPPORTED = ("2.0.0rc11", "1.231.0")
if nt.__version__ not in SUPPORTED:
    raise ImportError(f"Tested with NautilusTrader {' and '.join(SUPPORTED)}, not {nt.__version__}")
SAME_TIME = "same_arrival_time_trade_first"
STABLE = nt.__version__ == "1.231.0"
if STABLE:
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
    from nautilus_trader.model.data import BookOrder, OrderBookDelta, TradeTick
    from nautilus_trader.model.enums import (AccountType, AggressorSide, BookAction,
                                              BookType, OmsType, OrderSide, RecordFlag)
    from nautilus_trader.model.identifiers import InstrumentId, Symbol, TradeId
    from nautilus_trader.model.instruments import CryptoPerpetual
    from nautilus_trader.model.objects import Currency, Money, Price, Quantity
    from nautilus_trader.trading.strategy import Strategy
else:
    from nautilus_trader.backtest import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.model import (AccountType, AggressorSide, BookAction, BookOrder,
        BookType, CryptoPerpetual, Currency, InstrumentId, Money, OmsType, OrderBookDelta,
        OrderSide, Price, Quantity, RecordFlag, Symbol, TradeId, TradeTick)
    from nautilus_trader.trading import Strategy
    from nautilus_trader.execution import MakerTakerFeeModel


def simulate(case, ordering, delay_ns):
    synthetic = case["symbol"] == "ETHUSDT"
    base, quote = ("ETH", "USDT") if synthetic else (case["symbol"], "USDC")
    venue = "SIM" if synthetic else "HYPERLIQUID"
    instrument = InstrumentId.from_str(f"{case['symbol']}-PERP.{venue}")
    cash = Currency.from_str(quote)
    pp, sp = (2, 3) if synthetic else (1, 5)

    def exact(value, places):
        text = f"{Decimal(value):.{places}f}"
        if Decimal(text) != Decimal(value):
            raise ValueError(f"{value} would be rounded to {text}")
        return text

    def px(p):
        return Price.from_str(exact(p, pp))

    def qty(q):
        return Quantity.from_str(exact(q, sp))

    perp = CryptoPerpetual(instrument, Symbol(case["symbol"]), Currency.from_str(base),
                           cash, cash, False, pp, sp, px(Decimal(1).scaleb(-pp)),
                           qty(Decimal(1).scaleb(-sp)), 0, 0)
    side = OrderSide.BUY if case["maker"] == "B" else OrderSide.SELL
    sell, buy = ((AggressorSide.SELLER, AggressorSide.BUYER) if STABLE else
                 (AggressorSide.SELL, AggressorSide.BUY))
    aggressor = sell if case["taker"] == "A" else buy
    price = px(case["price"])
    book = BookType.L2_MBP
    front = bool(case.get("front"))   # no displayed size ahead of our order at its price
    levels = [lv for lv in case["levels"]
              if not (front and lv[0] == case["maker"] and Decimal(lv[1]) == Decimal(case["price"]))]
    after = non_negative(case["after"])
    seen = []

    class RestingOrder(Strategy):
        def on_start(self):
            if STABLE:
                self.subscribe_order_book_deltas(instrument, book)
                self.subscribe_trade_ticks(instrument)
            else:
                self.subscribe_book_deltas(instrument, book)
                self.subscribe_trades(instrument)

        def on_book_deltas(self, event):
            if event.sequence == len(levels):
                order = self.order_factory.limit(instrument, side, qty(case["order"]),
                                                 price, post_only=True)
                self.submit_order(order)
            elif event.sequence > len(levels):
                seen.append("delta")

        def on_order_accepted(self, event):
            seen.append("accepted")

        def on_trade(self, event):
            seen.append("trade")

        on_order_book_deltas = on_book_deltas
        on_trade_tick = on_trade

    cfg = (BacktestEngineConfig(logging=LoggingConfig(bypass_logging=True), run_analysis=False)
           if STABLE else BacktestEngineConfig(bypass_logging=True, run_analysis=False))
    engine = BacktestEngine(config=cfg)
    try:
        engine.add_venue(venue=instrument.venue, oms_type=OmsType.NETTING,
                         account_type=AccountType.MARGIN, starting_balances=[Money(10000000, cash)],
                         book_type=book, trade_execution=True, liquidity_consumption=True,
                         queue_position=True, fee_model=None if STABLE else
                         MakerTakerFeeModel(maker_rate=Decimal(0), taker_rate=Decimal(0)))
        engine.add_instrument(perp)
        engine.add_strategy(RestingOrder())
        ts = case["time_ms"] * 1_000_000 if not synthetic else 10
        first = ts + (2 if synthetic else 0)
        late = ordering == "late"
        if ordering == SAME_TIME:  # one arrival time for both, trade first
            delay_ns = 0
        trade_rx, delta_rx = (first + delay_ns, first) if late else (first, first + delay_ns)
        flag = int(RecordFlag.F_LAST)
        deltas = []
        for i, (s, p, q) in enumerate(levels, 1):
            t = i if synthetic else ts - len(levels) - 1 + i
            order = BookOrder(OrderSide.BUY if s == "B" else OrderSide.SELL, px(p), qty(q), 1)
            deltas.append(OrderBookDelta(instrument, BookAction.ADD, order, flag, i, t, t))
        update = OrderBookDelta(instrument, (BookAction.ADD if front else BookAction.UPDATE) if after else BookAction.DELETE,
                                BookOrder(side, price, qty(case["after"]), 1), flag,
                                len(levels) + 1, ts + int(synthetic), delta_rx)
        trade = TradeTick(instrument, price, qty(case["size"]), aggressor,
                          TradeId(str(case["trade_id"])), ts, trade_rx)
        engine.add_data([trade])
        engine.add_data(deltas + [update])
        engine.run()
        orders = engine.cache.orders()
        expected = ["accepted"] + (["delta", "trade"] if late else ["trade", "delta"])
        if seen != expected or len(orders) != 1:
            raise RuntimeError((seen, expected, orders))
        return {"filled": str(orders[0].filled_qty), "submitted": str(orders[0].quantity), "events": seen,
                "trade_init_ns": trade_rx, "delta_init_ns": delta_rx, "delay_ns": delay_ns}
    finally:
        engine.dispose()


SYNTHETIC = dict(symbol="ETHUSDT", maker="B", taker="A", price="100", size="8",
                 after="2", order="5", trade_id="T1", levels=[("B", 100, 10), ("A", 101, 10)])


def issue():
    return {k: simulate(SYNTHETIC, k, 1) for k in ("normal", "late")}


def orderings(case, delays_ns):
    """Filled quantity for each arrival order: trade first and book update first per delay, plus equal arrival time."""
    out = {SAME_TIME: simulate(case, SAME_TIME, 0)}
    for name, delay in delays_ns.items():
        for order in ("normal", "late"):
            out[f"{order}_{name}"] = simulate(case, order, delay)
    return out


def settings():
    """Effective simulation settings for this installed version, for the summary."""
    return dict(version=nt.__version__, venue_config=dict(
        book_type="L2_MBP", trade_execution=True, liquidity_consumption=True, queue_position=True,
        oms_type="NETTING", account_type="MARGIN", starting_balance="10000000 USDC",
        fee_model=("default (MakerTakerFeeModel from the instrument's fees)" if STABLE else
                   "MakerTakerFeeModel(maker_rate=0, taker_rate=0)"), instrument_maker_taker_fee="0 / 0"),
        order=dict(type="limit", post_only=True, price_precision=1, size_precision=5),
        engine=dict(bypass_logging=True, run_analysis=False))


if __name__ == "__main__":
    print(nt.__version__, issue())
