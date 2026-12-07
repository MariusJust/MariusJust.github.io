"""Prices and standings for the Christmas stock picking competition (no web code here)."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import yfinance as yf

START = date(2026, 12, 3)   # entry price = this day's opening price, unless a fixed one is given
FIXED_START = date(2026, 11, 30)  # picks with a fixed entry price count moves after this day
END = date(2026, 12, 23)    # final price = this day's close
OFFICE = ZoneInfo("Europe/Copenhagen")  # time zone shown on the board
FRESH = timedelta(minutes=20)  # newest 1-minute bar younger than this counts as live
CACHE_SECONDS = 60             # Yahoo is asked at most this often, however many visitors

PICKS = [  # person, stock, ticker, currency, exchange time zone, fixed entry price or None
    # Fixed entry prices as given (6 of 7 equal the 30 Nov close on Yahoo)
    ("Casper", "Sandisk", "SNDK", "USD", "America/New_York", 89.83),
    ("Iben", "Marvell", "MRVL", "USD", "America/New_York", 144.93),
    ("Jakob", "Exelixis", "EXEL", "USD", "America/New_York", 67.38),
    ("Virginia", "Moderna", "MRNA", "USD", "America/New_York", 243.80),
    ("Louise", "Eli Lilly", "LLY", "USD", "America/New_York", 1394.32),
    ("Mikeela", "Kitron", "KIT.OL", "NOK", "Europe/Oslo", 89.90),
    ("Nanna", "Snowflake", "SNOW", "USD", "America/New_York", 291.21),
]


def fetch(ticker, tz_name, now=None):
    """Opening price on START, latest price and daily closes since FIXED_START for one ticker."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo(tz_name)).date()
    stock = yf.Ticker(ticker)

    # Re-read every time so that stock splits are handled.
    daily = stock.history(start=FIXED_START, end=END + timedelta(days=1),
                          interval="1d", auto_adjust=False).dropna(subset=["Open", "Close"])
    opens = {stamp.date(): float(o) for stamp, o in daily["Open"].items()}
    if START not in opens:
        raise ValueError(f"no opening price for {START}")

    closes = {stamp.date(): float(close) for stamp, close in daily["Close"].items()}
    last_day = max(closes)
    result = {"open": opens[START], "price": closes[last_day],
              "when": f"last, {last_day.day} {last_day:%b}", "live": False, "closes": closes}

    if today <= END:
        intraday = stock.history(period="1d", interval="1m",
                                 prepost=False, auto_adjust=False).dropna(subset=["Close"])
        if not intraday.empty:
            stamp = intraday.index[-1]
            moment = stamp.to_pydatetime()
            if stamp.date() >= START and now - moment <= FRESH:
                price = float(intraday["Close"].iloc[-1])
                closes[stamp.date()] = price
                result.update(price=price, live=True,
                              when=moment.astimezone(OFFICE).strftime("%H:%M"))
    return result


def standings(previous=None, fetcher=fetch):
    """Ranked rows. A ticker that fails keeps its previous values and is marked stale."""
    before = {row["person"]: row for row in previous or []}

    def get(item):  # each ticker once, even if several people picked it
        ticker, tz_name = item
        try:
            return ticker, fetcher(ticker, tz_name)
        except Exception as exc:  # keep the board up if one ticker fails
            print(f"{ticker}: {exc}", flush=True)
            return ticker, None

    tickers = {pick[2]: pick[4] for pick in PICKS}
    with ThreadPoolExecutor(max_workers=4) as pool:  # few workers: be gentle with Yahoo
        quotes = dict(pool.map(get, tickers.items()))

    rows = []
    for person, stock, ticker, currency, _tz, fixed in PICKS:
        row = {"person": person, "stock": stock, "ticker": ticker, "currency": currency,
               "fixed": fixed is not None}
        quote = quotes[ticker]
        if quote is None:
            row = dict(before.get(person, row), live=False, stale=True)
        else:
            since = FIXED_START if fixed is not None else START - timedelta(days=1)
            row.update(entry=fixed if fixed is not None else quote["open"],
                       price=quote["price"], when=quote["when"], live=quote["live"],
                       closes={d: c for d, c in quote["closes"].items() if d > since}, stale=False)
            row["change"] = (row["price"] / row["entry"] - 1) * 100
        rows.append(row)

    rows.sort(key=lambda r: r.get("change", float("-inf")), reverse=True)
    rank, last = 0, None
    for position, row in enumerate(rows, 1):
        if "change" not in row:
            row["rank"] = None
            continue
        shown = round(row["change"], 2)
        if shown != last:
            rank, last = position, shown
        row["rank"] = rank
    return rows


def to_json(rows, updated):
    """What the page needs, as plain JSON types."""
    out = []
    for r in rows:
        item = {k: r.get(k) for k in ("rank", "person", "stock", "ticker", "currency",
                                      "entry", "price", "change", "when", "live", "stale", "fixed")}
        item["series"] = [
            {"day": d.isoformat(), "label": f"{d.day} {d:%b}",
             "change": round((c / r["entry"] - 1) * 100, 2)}
            for d, c in sorted(r.get("closes", {}).items())
        ]
        out.append(item)
    return {"rows": out, "updated": f"{updated:%d %b %H:%M:%S}", "refresh": CACHE_SECONDS,
            "end": f"{END.day} {END:%b}",
            "final": updated.date() > END}


_cache = {"rows": [], "at": 0.0, "when": None}
_lock = threading.Lock()


def board():
    """Cached JSON for all visitors. While one request refreshes, others get the old data."""
    def snapshot():
        return to_json(_cache["rows"], _cache["when"]) if _cache["rows"] else None

    if time.time() - _cache["at"] < CACHE_SECONDS and _cache["rows"]:
        return snapshot()
    if not _lock.acquire(blocking=not _cache["rows"]):
        return snapshot()  # someone else is refreshing and we have something to show
    try:
        if time.time() - _cache["at"] >= CACHE_SECONDS or not _cache["rows"]:
            rows = standings(previous=_cache["rows"])
            _cache.update(rows=rows, at=time.time(), when=datetime.now(OFFICE))
        return snapshot()
    finally:
        _lock.release()
