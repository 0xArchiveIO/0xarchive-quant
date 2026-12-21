"""One fixed-window cross-section. Never use the live active flag to select history."""
import json
import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import requests

import oxa

START = date(2026, 1, 1)
STOP = date(2026, 12, 20)  # exclusive
DAY = timedelta(days=1)
SNAPSHOT = json.loads(Path(__file__).with_name('universe.json').read_text())
INFO = 'https://api.hyperliquid.xyz/info'


def ms(day):
    return int(datetime.combine(day, datetime.min.time(), UTC).timestamp() * 1000)


def require(ok, message):
    if not ok:
        raise ValueError(message)


class Archive(oxa.Client):
    @staticmethod
    def _check(body, path):
        if path == '/v1/symbols':  # this catalog uses symbols, not data
            require(body['success'] is True and isinstance(body['symbols'], list), path)
        else:
            oxa.Client._check(body, path)

    def series(self, kind, symbol, **params):
        path = f'/v1/hyperliquid/{kind}/{symbol}'
        page = self.get(path, params, 'candles' if kind == 'candles' else 'rows')
        meta, rows = page['meta'], page['data']
        require(meta['symbol'] == symbol and meta['venue'] == 'hyperliquid'
                and meta['has_more'] is False and not meta.get('next_cursor')
                and meta['count'] == len(rows), f'{symbol}: incomplete or wrong {kind} page')
        return rows


def daily(client, symbol):
    rows = client.series('candles', symbol, interval='1d', limit=1000,
                         start=ms(START - DAY), end=ms(STOP) - 1)
    bars = {}
    for row in rows:
        stamp = datetime.fromisoformat(row['timestamp'])
        day = stamp.date()
        require(stamp.timestamp() * 1000 == ms(day) and START - DAY <= day < STOP
                and day not in bars and row['trade_count'] > 0
                and all(math.isfinite(row[k]) and row[k] > 0 for k in ('open', 'close')),
                f'{symbol}: invalid daily candle on {day}')
        bars[day] = row
    if bars:
        require(len(bars) == (max(bars) - min(bars)).days + 1, f'{symbol}: interior gap')
    return bars


def native_last(symbol):
    # Delisted markets retain their last trades. Keep the response local.
    file = Path('data/cache') / f'last-{symbol}.json'
    if not file.exists():
        response = requests.post(INFO, json={'type': 'recentTrades', 'coin': symbol},
                                 allow_redirects=False, timeout=30)
        require(response.status_code == 200, f'{symbol}: native trade query failed')
        rows = response.json()
        require(rows and all(x['coin'] == symbol for x in rows), f'{symbol}: native symbol')
        file.write_text(json.dumps([{k: x[k] for k in ('coin', 'time', 'tid', 'px', 'sz')}
                                    for x in rows]))
    rows = json.loads(file.read_text())
    require(rows and all(x['coin'] == symbol for x in rows), f'{symbol}: native symbol')
    t = max(x['time'] for x in rows)
    return t, {(x['tid'], Decimal(x['px']), Decimal(x['sz'])) for x in rows if x['time'] == t}


def terminal(client, symbol, day, close):
    t, native = native_last(symbol)
    require(ms(day) <= t < ms(day + DAY), f'{symbol}: wrong final candle date')
    rows = client.series('trades', symbol, start=t - 1, end=ms(day + DAY) - 1, limit=10000)
    matches, settlements = set(), set()
    for row in rows:
        stamp = round(datetime.fromisoformat(row['timestamp']).timestamp() * 1000)
        require(row['symbol'] == row['coin'] == symbol and t - 1 <= stamp < ms(day + DAY),
                f'{symbol}: wrong terminal trade window')
        price = Decimal(row['price'])
        if row['direction'] == 'Settlement':
            require(stamp >= t, f'{symbol}: settlement before last trade')
            settlements.add(price)
        else:
            require(stamp <= t, f'{symbol}: later trade than venue')
            if stamp == t:
                matches.add((row['trade_id'], price, Decimal(row['size'])))
    require(native <= matches and Decimal(str(close)) in {p for _, p, _ in native},
            f'{symbol}: terminal trade mismatch')
    require(len(settlements) == 1 and min(settlements) > 0, f'{symbol}: settlement missing or ambiguous')
    return float(settlements.pop())


def load(client):
    names = SNAPSHOT['survivors'] + SNAPSHOT['delisted']
    require(set(SNAPSHOT['omitted']) <= set(SNAPSHOT['delisted']), 'invalid omission list')
    require(len(names) == len(set(names)), 'duplicate snapshot symbol')
    caps = client.get('/v1/capabilities', kind='catalog')['data']
    floors = {x['datatype']: x['available_from'] for x in caps if x['venue'] == 'hyperliquid'
              and x['datatype'] in ('trades', 'candles')}
    require(set(floors) == {'trades', 'candles'} and all(
        datetime.fromisoformat(x).date() <= START - DAY for x in floors.values()), 'coverage floor')
    registry = client.get('/v1/symbols', {'exchange': 'hyperliquid'}, kind='catalog')['symbols']
    coverage = {x['symbol']: x['coverage_by_type'] for x in registry if x['exchange'] == 'hyperliquid'}
    require(len(coverage) == len(registry) and set(names) <= coverage.keys(), 'incomplete catalog')
    prices, exits = {}, {}
    for symbol in sorted(names):
        bars = daily(client, symbol)
        if not bars:
            require(symbol in SNAPSHOT['delisted'] and symbol not in SNAPSHOT['omitted'],
                    f'{symbol}: absent history')
            continue
        # In this snapshot the per-symbol catalog has trades, but no candle date.
        floor = datetime.fromisoformat(coverage[symbol]['trades']).date()
        require(min(bars) == max(START - DAY, floor), f'{symbol}: bad first day')
        require(max(bars) >= START, f'{symbol}: no in-window history')
        prices[symbol] = bars
        if symbol in SNAPSHOT['delisted']:
            last = max(bars)
            exits[symbol] = (last, terminal(client, symbol, last, bars[last]['close']))
        else:
            require(max(bars) == STOP - DAY, f'{symbol}: missing survivor tail')
    return prices, exits, floors
