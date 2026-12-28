import oxarchive_backtest as oxb
from oxarchive_backtest import x


def strategy(lookback="1d"):
    return oxb.Strategy(
        universe=["BTC"],
        clock="1d",
        signal=lambda h: h.funding_rate.mean("30d") - h.funding_rate.mean(lookback),
        weights=x.sign(),
    )
