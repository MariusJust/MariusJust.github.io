"""Fetch the prices once and write christmas_snapshot.json (run from a PythonAnywhere scheduled task).

    python3 update_prices.py                 # normal run
    python3 update_prices.py KIT.OL=85.7     # use a price typed in by hand for that ticker
    python3 update_prices.py --force         # fetch everything again, even if fetched <3 hours ago
"""
import sys
import leaderboard

manual = {}
force = "--force" in sys.argv
for arg in sys.argv[1:]:
    if "=" in arg:
        ticker, _, price = arg.partition("=")
        manual[ticker.upper()] = float(price)

rows = leaderboard.refresh_snapshot(manual=manual, force=force)
failed = [r["person"] for r in rows if r.get("stale") or "change" not in r]
for r in rows:
    print(r["person"], r["ticker"], f'{r.get("change", float("nan")):+.2f}%', r.get("error") or "ok", flush=True)
print("failed:", failed or "none", flush=True)
sys.exit(1 if failed else 0)
