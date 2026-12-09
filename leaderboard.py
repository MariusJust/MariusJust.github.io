"""Prices and standings for the Christmas stock picking competition (no web code here)."""
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


START = date(2026, 12, 3)   # entry price = this day's opening price, unless a fixed one is given
FIXED_START = date(2026, 11, 30)  # picks with a fixed entry price count moves after this day
END = date(2026, 12, 23)    # final price = this day's close
OFFICE = ZoneInfo("Europe/Copenhagen")  # time zone shown on the board
FRESH = timedelta(minutes=20)  # newest 1-minute bar younger than this counts as live
CACHE_SECONDS = 60             # Yahoo is asked at most this often, however many visitors
SNAPSHOT = Path(__file__).with_name("christmas_snapshot.json")  # written by update_prices.py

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


def _clean(text):
    """Never show an API key on the public page (Alpha Vantage repeats it in some messages)."""
    return re.sub(r"(API key as )\S+", r"\1***", str(text) if text is not None else text)


def _short(exc):
    return f"{type(exc).__name__}: {str(exc)[:70]}"


def fetch(ticker, tz_name, now=None, backup=True):
    """One plain Yahoo chart request first (light on rate limits); yfinance only as a backup."""
    now = now or datetime.now(timezone.utc)
    try:
        return _fetch_chart_api(ticker, tz_name, now)
    except Exception as first:
        if not backup:
            raise RuntimeError(f"chart api: {_short(first)}")
        try:
            return _fetch_yfinance(ticker, tz_name, now)
        except Exception as second:
            raise RuntimeError(f"chart api: {_short(first)} | yfinance: {_short(second)}")


def _fetch_chart_api(ticker, tz_name, now, hosts=("query1", "query2")):
    """Same result as _fetch_yfinance from one plain HTTPS request (honours proxy settings)."""
    import requests  # imported here so a missing package can only affect this fallback

    resp = None
    for host in hosts:  # the second host has its own rate limit
        time.sleep(0.25)  # never fire requests in a burst
        resp = requests.get(
            f"https://{host}.finance.yahoo.com/v8/finance/chart/{ticker}",
            params={"range": "3mo", "interval": "1d"},
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"},
            timeout=15,
        )
        if resp.status_code not in (429, 403) and resp.status_code < 500:
            break
        time.sleep(1.5)
    resp.raise_for_status()
    result = resp.json()["chart"]["result"][0]
    meta = result["meta"]
    tz = ZoneInfo(meta.get("exchangeTimezoneName") or tz_name)
    quote = result["indicators"]["quote"][0]

    opens, closes = {}, {}
    for stamp, o, c in zip(result["timestamp"], quote["open"], quote["close"]):
        day = datetime.fromtimestamp(stamp, tz).date()
        if o is not None and c is not None and FIXED_START <= day <= END:
            opens[day], closes[day] = float(o), float(c)
    if not closes:
        raise ValueError("no daily prices returned")

    last_day = max(closes)
    out = {"open": opens.get(START), "price": closes[last_day],
           "when": f"last, {last_day.day} {last_day:%b}", "live": False, "closes": closes}
    moment_ts, price = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
    if moment_ts and price and now.astimezone(tz).date() <= END:
        moment = datetime.fromtimestamp(moment_ts, timezone.utc)
        if now - moment <= FRESH:
            closes[moment.astimezone(tz).date()] = float(price)
            out.update(price=float(price), live=True, when=moment.astimezone(OFFICE).strftime("%H:%M"))
    return out


def _fetch_yfinance(ticker, tz_name, now):
    """Opening price on START, latest price and daily closes since FIXED_START for one ticker."""
    import yfinance as yf  # only the backup path needs it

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


KEY_FILE = Path(__file__).with_name("alphavantage.key")  # free key from alphavantage.co (not in git)


def _alphavantage_key():
    key = os.environ.get("ALPHAVANTAGE_KEY", "")
    if not key and KEY_FILE.exists():
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    return key


def _fetch_alphavantage(ticker, key):
    """Daily bars from Alpha Vantage: one request per ticker (free key: 25 a day, 5 a minute)."""
    import requests

    resp = requests.get("https://www.alphavantage.co/query", timeout=30,
                        params={"function": "TIME_SERIES_DAILY", "symbol": ticker,
                                "outputsize": "compact", "apikey": key})
    resp.raise_for_status()
    data = resp.json()
    series = data.get("Time Series (Daily)")
    if not series:  # the reason (rate limit, bad key, unknown symbol) is in one of these fields
        why = str(data.get("Note") or data.get("Information") or data.get("Error Message") or "no data")
        if "per day" in why or "rate limit" in why.lower():
            raise ValueError("Alpha Vantage daily limit (25 requests) used up, it resets every day")
        raise ValueError(_clean(why)[:120])
    opens, closes = {}, {}
    for day, bar in series.items():
        d = date.fromisoformat(day)
        if FIXED_START <= d <= END:
            opens[d], closes[d] = float(bar["1. open"]), float(bar["4. close"])
    if not closes:
        raise ValueError("no daily prices returned")
    last_day = max(closes)
    return {"open": opens.get(START), "price": closes[last_day],
            "when": f"last, {last_day.day} {last_day:%b}", "live": False, "closes": closes}


def fetch_daily(ticker, tz_name):
    """For the once-a-day job, as few Yahoo requests as possible.
    US tickers go to Alpha Vantage when there is a key; the rest (Oslo) get one Yahoo request."""
    key = _alphavantage_key()
    if key and "." not in ticker:
        time.sleep(13)  # free key allows 5 requests a minute
        return _fetch_alphavantage(ticker, key)
    return _fetch_chart_api(ticker, tz_name, datetime.now(timezone.utc), hosts=("query1",))


def standings(previous=None, fetcher=fetch, workers=2):
    """Ranked rows. A ticker that fails keeps its previous values and is marked stale."""
    before = {row["person"]: row for row in previous or []}

    def get(item):  # each ticker once, even if several people picked it
        ticker, tz_name = item
        try:
            return ticker, fetcher(ticker, tz_name)
        except Exception as exc:  # keep the board up if one ticker fails
            print(f"{ticker}: {exc}", flush=True)
            return ticker, str(exc)[:200]

    tickers = {pick[2]: pick[4] for pick in PICKS}
    with ThreadPoolExecutor(max_workers=workers) as pool:  # few workers: be gentle with Yahoo
        quotes = dict(pool.map(get, tickers.items()))

    rows = []
    for person, stock, ticker, currency, _tz, fixed in PICKS:
        row = {"person": person, "stock": stock, "ticker": ticker, "currency": currency,
               "fixed": fixed is not None}
        quote = quotes[ticker]
        if isinstance(quote, dict) and fixed is None and quote["open"] is None:
            quote = f"no opening price for {START}"
        if isinstance(quote, str):  # fetching failed: keep the last values, remember why
            row = dict(before.get(person, row), live=False, stale=True, error=quote)
        else:
            since = FIXED_START if fixed is not None else START - timedelta(days=1)
            row.update(entry=fixed if fixed is not None else quote["open"],
                       price=quote["price"], when=quote["when"], live=quote["live"],
                       closes={d: c for d, c in quote["closes"].items() if d > since}, stale=False, error=None)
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
                                      "entry", "price", "change", "when", "live", "stale", "fixed", "error")}
        if item["error"]:
            item["error"] = _clean(item["error"])
        item["series"] = [
            {"day": d.isoformat(), "label": f"{d.day} {d:%b}",
             "change": round((c / r["entry"] - 1) * 100, 2)}
            for d, c in sorted(r.get("closes", {}).items())
        ]
        out.append(item)
    return {"rows": out, "updated": f"{updated:%d %b %H:%M:%S}", "refresh": CACHE_SECONDS,
            "end": f"{END.day} {END:%b}",
            "final": updated.date() > END}


_ROW_KEYS = ("rank", "person", "stock", "ticker", "currency", "fixed", "entry", "price",
             "change", "when", "live", "stale", "error")


def save_snapshot(rows, updated, path=SNAPSHOT):
    """Write the standings to a file that the web page reads (atomic, so never half written)."""
    data = {"updated": updated.isoformat(),
            "rows": [dict({k: r.get(k) for k in _ROW_KEYS},
                          closes={d.isoformat(): c for d, c in r.get("closes", {}).items()})
                     for r in rows]}
    tmp = Path(f"{path}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def load_snapshot(path=SNAPSHOT):
    """(rows, updated) from the snapshot file, or None if there is no usable one."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        rows = [dict({k: v for k, v in r.items() if v is not None and k != "closes"},  # no empty fields
                     closes={date.fromisoformat(d): c for d, c in (r.get("closes") or {}).items()})
                for r in data["rows"]]
        return rows, datetime.fromisoformat(data["updated"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


SKIP_IF_YOUNGER = timedelta(hours=3)  # a run soon after a good one does not spend requests again


def refresh_snapshot(fetcher=fetch_daily, path=SNAPSHOT, manual=None, force=False):
    """Fetch every price once, keep old values for tickers that fail, write the snapshot file.
    manual = {ticker: price} uses a price typed in by hand instead of fetching that ticker.
    Tickers fetched successfully less than 3 hours ago are reused unless force is set."""
    loaded = load_snapshot(path)
    old_closes = {r["ticker"]: r.get("closes", {}) for r in loaded[0]} if loaded else {}
    recent = {}
    if loaded and not force and datetime.now(OFFICE) - loaded[1] < SKIP_IF_YOUNGER:
        recent = {r["ticker"]: r for r in loaded[0] if not r.get("stale") and "change" in r}
    manual = manual or {}

    def pick(ticker, tz_name):
        if ticker in recent and ticker not in manual:
            r = recent[ticker]
            return {"open": r.get("entry"), "price": r["price"], "when": r.get("when", ""),
                    "live": False, "closes": r["closes"]}
        if ticker in manual:
            today = datetime.now(ZoneInfo(tz_name)).date()
            closes = dict(old_closes.get(ticker, {}))
            closes[today] = manual[ticker]
            return {"open": None, "price": manual[ticker], "when": f"manual, {today.day} {today:%b}",
                    "live": False, "closes": closes}
        return fetcher(ticker, tz_name)

    rows = standings(previous=loaded[0] if loaded else None, fetcher=pick, workers=1)
    save_snapshot(rows, datetime.now(OFFICE), path)
    return rows


_cache = {"rows": [], "at": 0.0, "when": None}
_lock = threading.Lock()


def board():
    """JSON for the page: the snapshot file if update_prices.py has written one, else live from Yahoo."""
    loaded = load_snapshot()
    if loaded:
        rows, updated = loaded
        if datetime.now(OFFICE) - updated > FRESH:  # a price from hours ago is not a live price
            rows = [dict(r, live=False) for r in rows]
        return to_json(rows, updated.astimezone(OFFICE))
    return live_board()


def live_board():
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
