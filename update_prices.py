"""Fetch the prices once and write christmas_snapshot.json (run from a PythonAnywhere scheduled task).

    python3 update_prices.py                 # normal run
    python3 update_prices.py KIT.OL=85.7     # use a price typed in by hand for that ticker
"""
import sys
import leaderboard

manual = {}
for arg in sys.argv[1:]:
    ticker, _, price = arg.partition("=")
    manual[ticker.upper()] = float(price)

rows = leaderboard.refresh_snapshot(manual=manual)
failed = [r["person"] for r in rows if r.get("stale") or "change" not in r]
for r in rows:
    print(r["person"], r["ticker"], f'{r.get("change", float("nan")):+.2f}%', r.get("error") or "ok", flush=True)
print("failed:", failed or "none", flush=True)
sys.exit(1 if failed else 0)
