"""Fetch the prices once and write christmas_snapshot.json (run from a PythonAnywhere scheduled task)."""
import sys
import leaderboard

rows = leaderboard.refresh_snapshot()
failed = [r["person"] for r in rows if r.get("stale") or "change" not in r]
for r in rows:
    print(r["person"], r["ticker"], f'{r.get("change", float("nan")):+.2f}%', r.get("error") or "ok", flush=True)
print("failed:", failed or "none", flush=True)
sys.exit(1 if failed else 0)
