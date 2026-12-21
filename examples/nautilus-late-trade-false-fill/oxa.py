"""Small 0xArchive REST helper: the API key from the environment, cursor
paging, retries on rate limits, a credit estimate and a local cache, so an
identical rerun reads data/cache and makes no API requests.

Docs: https://docs.0xarchive.io  Credits: https://docs.0xarchive.io/credits
"""
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import requests

from replay import GapError

# The key is only ever sent to this origin, over HTTPS, with redirects refused.
API = "https://api.0xarchive.io"

# Rows per credit by endpoint family (https://docs.0xarchive.io/credits).
ROWS_PER_CREDIT = {
    "rows": 1_000,      # trades, L2 history, funding, open interest, liquidations, Lighter L3
    "candles": 10_000,  # OHLCV candles
    "l4": 5_000,        # L4 books, diffs, orders
    "flat": None,       # single-value routes such as instruments: 1 credit per request
}

DAY_MS = 86_400_000
MAX_WAIT_S = 120


def window(days=29, end=None):
    """Return (start_ms, end_ms) for `days` whole UTC days before `end`.

    The window is half-open, [start_ms, end_ms). `end` is a YYYY-MM-DD date and
    defaults to today, so end_ms is 00:00 UTC today. API range ends are
    inclusive, so send end_ms - 1, never end_ms.

    Free keys read the most recent 30 days, measured to the second from the
    moment of each request, and after an account's first 30 days they cannot
    read today. The default, 29 whole days ending before today, fits both
    unless a run is still requesting its first day 24 hours after it started.
    """
    if not 1 <= days <= 30:
        sys.exit("--days must be 1 to 30. Free keys read the most recent 30 days; the default 29 fits.")
    if end is None:
        end_dt = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(end)):
            sys.exit(f"--end must be a date like 2026-12-01, not {end!r}.")
        try:
            d = date.fromisoformat(end)
        except ValueError:
            sys.exit(f"--end {end!r} is not a valid date.")
        end_dt = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        if end_dt > datetime.now(timezone.utc):
            sys.exit("--end is in the future; leave it unset to end before today.")
    start_dt = end_dt - timedelta(days=days)
    return int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000)


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _retry_after(value):
    """Seconds from a Retry-After value: delay seconds or an HTTP date."""
    if value in (None, ""):
        return None
    try:
        seconds = float(value)
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    except (TypeError, ValueError):
        pass
    try:
        when = parsedate_to_datetime(str(value))
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def _token(value):
    """A server-supplied code or id, printed only if it is a short plain token."""
    value = "" if value is None else str(value)
    return value if re.fullmatch(r"[A-Za-z0-9_.:+-]{1,80}", value) else None


class Client:
    def __init__(self, cache_dir="data/cache"):
        self.key = os.environ.get("OXARCHIVE_API_KEY")
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "0xarchive-example"})
        if self.key:
            self.session.headers.update({"X-API-Key": self.key})
        self.http_attempts = 0
        self.cache_dir = cache_dir
        self.requests = 0         # pages a run from an empty cache requests
        self.credits = 0          # estimated credits for those pages
        self.fresh_credits = 0    # estimated credits for pages fetched by this run
        self.fetched = 0          # pages fetched from the API by this run
        self.cache_hits = 0       # pages read from data/cache by this run
        self.remaining = None
        os.makedirs(cache_dir, mode=0o700, exist_ok=True)
        if os.name == "posix":
            os.chmod(cache_dir, 0o700)

    # One page -------------------------------------------------------------
    def get(self, path, params=None, kind="rows"):
        if not re.fullmatch(r"/v1/[A-Za-z0-9_./:%@-]+", path) or "//" in path or ".." in path:
            sys.exit(f"Refusing to send the API key to an unexpected path: {path!r}")
        params = {k: v for k, v in (params or {}).items() if v is not None}
        tag = hashlib.sha1(json.dumps([path, params], sort_keys=True).encode()).hexdigest()[:16]
        cached = os.path.join(self.cache_dir, f"{tag}.json")
        if os.path.exists(cached):
            try:
                with open(cached) as fh:
                    body = json.load(fh)
                self._check(body, path)
                self._tally(body, kind)
                self.cache_hits += 1
                return body
            except (ValueError, SystemExit):
                os.remove(cached)  # unreadable entry: fetch it again

        if not self.key:
            sys.exit("Set OXARCHIVE_API_KEY to fetch an uncached page.")
        for attempt in range(6):
            last = attempt == 5
            self.http_attempts += 1
            try:
                r = self.session.get(API + path, params=params, timeout=90, allow_redirects=False)
            except (requests.ConnectionError, requests.Timeout):
                if last:
                    break
                time.sleep(2 ** attempt)
                continue
            request_id = r.headers.get("x-request-id")
            if 300 <= r.status_code < 400:
                sys.exit(f"{r.status_code} redirect on {path}; refusing to resend the API key.")
            if r.status_code == 200:
                try:
                    body = r.json()
                except ValueError:
                    sys.exit(f"Invalid JSON on {path} (request {request_id}).")
                self._check(body, path)
                self.fresh_credits += self._tally(body, kind)
                self.fetched += 1
                self.remaining = r.headers.get("x-credits-remaining", self.remaining)
                fd, tmp = tempfile.mkstemp(dir=self.cache_dir, suffix=".tmp")
                with os.fdopen(fd, "w") as fh:
                    json.dump(body, fh)
                os.replace(tmp, cached)
                return body
            try:
                err = r.json()
                err = err if isinstance(err, dict) else {}
            except ValueError:
                err = {}
            code = _token(err.get("error_code") or err.get("code"))
            reason = _token(err.get("reason"))
            request_id = _token(err.get("request_id") or request_id)
            if r.status_code == 429 and code == "insufficient_credits":
                reset = _token(r.headers.get("x-credits-reset")) or "the start of your next billing month"
                sys.exit(f"Out of monthly credits; they reset at {reset}. See https://0xarchive.io/pricing")
            if r.status_code == 403 and "today_needs_build" in (reason, code):
                sys.exit("This window reaches into today. Free keys read through yesterday UTC: "
                         "leave --end unset, or use a Build key.")
            if r.status_code == 403 and code in ("historical_depth_exceeded", "history_window_exceeded"):
                sys.exit("This window starts more than 30 days before now. Free keys read the most recent "
                         "30 days, measured to the second: use --days 29 or fewer with --end unset, "
                         "or a Build key for the full archive.")
            if (r.status_code == 429 or r.status_code >= 500) and not last:
                wait = _retry_after(r.headers.get("Retry-After"))
                if wait is None:
                    wait = _retry_after(err.get("retry_after"))
                wait = 2 ** attempt if wait is None else wait
                if wait > MAX_WAIT_S:
                    sys.exit(f"The API asked us to wait {wait:.0f}s on {path}; try again later.")
                time.sleep(wait)
                continue
            sys.exit(f"HTTP {r.status_code} on {path}: {code or 'error'} (request {request_id or 'unknown'})")
        sys.exit(f"Gave up after retries on {path}")

    @staticmethod
    def _check(body, path):
        if not isinstance(body, dict) or body.get("success") is False or "data" not in body:
            raise SystemExit(f"Unexpected response shape on {path}")

    def _tally(self, body, kind):
        rows = (body.get("meta") or {}).get("count")
        if rows is None:
            data = body.get("data")
            rows = len(data) if isinstance(data, list) else 1
        per = ROWS_PER_CREDIT[kind]
        cost = 1 if per is None else max(1, math.ceil(rows / per))
        self.requests += 1
        self.credits += cost
        return cost

    # Every page -----------------------------------------------------------
    def pages(self, path, params=None, kind="rows"):
        """Yield every row in the window, following meta.next_cursor."""
        params = dict(params or {})
        seen = set()
        while True:
            try:
                body = self.get(path, params, kind)
            except SystemExit as exc:
                if seen:
                    raise GapError(f"Pagination failed on {path}: {exc}") from exc
                raise
            data = body.get("data")
            meta = body.get("meta") or {}
            if not isinstance(data, list):
                raise GapError(f"Expected a page of rows on {path}")
            if meta.get("count") is not None and meta["count"] != len(data):
                raise GapError(f"Page row count mismatch on {path}")
            cursor = meta.get("next_cursor")
            more = meta.get("has_more")
            if (more is False and cursor) or (more is True and not cursor) or (cursor and not data):
                raise GapError(f"Inconsistent pagination on {path}")
            if cursor and cursor in seen:
                raise GapError(f"Repeated cursor on {path}")
            yield from data
            if not cursor:
                return
            seen.add(cursor)
            params["cursor"] = cursor

    def receipt(self):
        """Estimated cost of this run from an empty cache, and where pages came from."""
        pg = "page" if self.requests == 1 else "pages"
        cr = "credit" if self.credits == 1 else "credits"
        text = f"{self.requests:,} API {pg}, about {self.credits:,} {cr} from an empty cache"
        if self.cache_hits:
            text += f" ({self.fetched:,} fetched this run, {self.cache_hits:,} read from data/cache)"
        return text


# Charts ---------------------------------------------------------------------
GREEN = "#16A34A"
AMBER = "#D97706"
RED = "#DC2626"
INK = "#111111"
MUTED = "#6B7280"
GRID = "#E5E7EB"


def style():
    import matplotlib
    from matplotlib import font_manager

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    names = {f.name for f in font_manager.fontManager.ttflist}
    family = "Geist" if "Geist" in names else "DejaVu Sans"
    plt.rcParams.update({
        "font.family": family,
        "font.size": 12,
        "axes.edgecolor": GRID,
        "axes.labelcolor": INK,
        "axes.labelsize": 12,
        "axes.titlesize": 15,
        "axes.titleweight": "bold",
        "axes.titlelocation": "left",
        "axes.titlepad": 12,
        "axes.grid": True,
        "axes.grid.axis": "y",
        "grid.color": GRID,
        "grid.linewidth": 0.8,
        "xtick.labelsize": 11,
        "ytick.labelsize": 11,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "savefig.dpi": 160,
        "savefig.bbox": "tight",
        "legend.frameon": False,
    })
    return plt


def date_axis(ax):
    """Readable UTC dates: 'Nov 09' style, weekly ticks."""
    import matplotlib.dates as mdates

    ax.xaxis.set_major_locator(mdates.WeekdayLocator(byweekday=mdates.MO))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))


def thousands(ax, axis="y", prefix=""):
    from matplotlib.ticker import FuncFormatter

    fmt = FuncFormatter(lambda v, _: f"{prefix}{v:,.0f}")
    (ax.yaxis if axis == "y" else ax.xaxis).set_major_formatter(fmt)


def source_note(fig, text):
    """Source line under the chart, aligned with the title."""
    fig.text(0.0, -0.01, text, fontsize=10, color="#4B5563", ha="left", va="top",
             transform=fig.transFigure)
