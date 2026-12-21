"""Project typed Hyperliquid rows before the shared client decodes or caches them."""
from decimal import Decimal
from pathlib import Path
import time
from urllib.parse import urlsplit

import msgspec as ms

import oxa
from book import Book, GapError, millis


class Leg(ms.Struct):
    coin: str
    symbol: str
    trade_id: int
    order_id: int
    bn: int
    event_index: int
    crossed: bool
    side: str
    price: str
    size: str
    timestamp: str
    block_time: str


class Diff(ms.Struct):
    coin: str
    timestamp: str
    block_number: int
    seq: int
    oid: int
    side: str
    price: Decimal
    diff_type: str
    new_size: Decimal | None
    insert_before: int | None = None


class Rest(ms.Struct):
    oid: int
    side: str
    price: Decimal
    size: Decimal


class Snapshot(ms.Struct):
    coin: str
    timestamp: str
    last_block_number: int
    bid_count: int
    ask_count: int
    bids: list[Rest]
    asks: list[Rest]


class Level(ms.Struct):
    px: str
    sz: str


class Native(ms.Struct):
    coin: str
    symbol: str
    timestamp: str
    source: str
    bids: list[Level]
    asks: list[Level]


class Meta(ms.Struct):
    venue: str
    symbol: str
    count: int
    next_cursor: str | None = None
    has_more: bool = False


def schema(path):
    if '/trades/' in path:
        return list[Leg]
    if path.endswith('/l4/diffs'):
        return list[Diff]
    if path.endswith('/l4'):
        return Snapshot
    if path.endswith('/history'):
        return list[Native]
    raise ValueError('Unknown path')


def project(payload, path):
    # Skip unrequested fields in the decoder, not after building Python rows.
    raw = ms.json.decode(payload, type=dict[str, ms.Raw])
    meta = ms.json.decode(raw['meta'], type=Meta)
    data = ms.json.decode(raw['data'], type=schema(path))
    symbol = path.split('/')[4]
    if (not ms.json.decode(raw['success'], type=bool) or meta.venue != 'hyperliquid'
            or meta.symbol != symbol):
        raise GapError('Wrong market or unsuccessful response')
    if isinstance(data, Snapshot):
        if (data.coin != symbol or len(data.bids) != data.bid_count
                or len(data.asks) != data.ask_count or meta.count != data.bid_count + data.ask_count):
            raise GapError('Incomplete L4 snapshot')
    elif (len(data) != meta.count or meta.has_more != bool(meta.next_cursor)
          or any(r.coin != symbol or getattr(r, 'symbol', symbol) != symbol for r in data)):
        raise GapError('Inconsistent page or market')
    return ms.to_builtins(dict(success=True, data=data, meta=meta))


def hook(response, **kwargs):
    if response.status_code == 200:
        body = project(response.content, urlsplit(response.url).path)
        response.json = lambda: body


class Archive(oxa.Client):
    def __init__(self, root='data/cache'):
        super().__init__(str(Path(root) / 'projected-v1'))
        self.session.hooks['response'].append(hook)
        self.last = 0

    def get(self, path, params=None, kind='rows'):
        if self.credits + (100 if path.endswith('/l4') else 10) > 2500:
            raise GapError('Credit limit reached; try a quieter window')
        time.sleep(max(0, self.last + 0.08 - time.monotonic()))
        fetched = self.fetched
        body = super().get(path, params, kind)
        if self.fetched != fetched:
            self.last = time.monotonic()
        return project(ms.json.encode(body), path)

    def snapshot(self, symbol, at):
        data = self.get(f'/v1/hyperliquid/orderbook/{symbol}/l4', {'timestamp': at}, 'l4')['data']
        if millis(data['timestamp']) != at:
            raise GapError('Unexpected snapshot time')
        return data['last_block_number'], Book.from_snapshot(data['bids'] + data['asks'])

    def rows(self, route, start, end):
        native = route.endswith('/history')
        # Native history has an exclusive lower bound. Keep this small lookup
        # on one page: a timestamp-only cursor can split equal-time records.
        params = dict(start=start - int(native), end=end - 1, limit=1000 if native else 10000)
        kind = 'l4' if route.endswith('/diffs') else 'rows'
        path = '/v1/hyperliquid/' + route
        if native:
            page = self.get(path, params, kind)
            if page['meta']['has_more']:
                raise GapError('Native comparison exceeds one page')
            rows = page['data']
        else:
            rows = self.pages(path, params, kind)
        for row in rows:
            if not start <= millis(row['timestamp']) < end:
                raise GapError('Row outside requested window')
            yield row
