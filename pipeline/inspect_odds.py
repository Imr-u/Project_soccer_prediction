"""Read-only look at the stored odds, fixtures and raw Odds API files. Run: python3 pipeline/inspect_odds.py"""
import csv
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def head(path, n=3):
    print(f"\n== {path.relative_to(ROOT)}")
    if not path.exists():
        print("   (missing)")
        return
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    print(f"   {max(len(rows) - 1, 0)} data rows")
    for r in rows[:n]:
        print("  ", r)


def events(obj):
    """Yield every dict that has a 'bookmakers' list, whatever the wrapping."""
    if isinstance(obj, dict):
        if isinstance(obj.get("bookmakers"), list):
            yield obj
        else:
            for v in obj.values():
                yield from events(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from events(v)


head(ROOT / "data" / "fixtures.csv")

print("\n== alpha_source/odds")
files = sorted((ROOT / "alpha_source" / "odds").glob("*/*.csv"))
print("   files:", [str(p.relative_to(ROOT)) for p in files] or "none")
for p in files:
    head(p, 3)

usage = ROOT / "enrichment" / "the_odds_api" / "usage.csv"
print("\n== usage.csv (last 5 lines)")
if usage.exists():
    for line in usage.read_text(encoding="utf-8").splitlines()[-5:]:
        print("  ", line)
else:
    print("   (missing)")

raw = ROOT / "enrichment" / "the_odds_api" / "raw"
print("\n== raw JSON corners lines")
paths = sorted(raw.rglob("*.json")) if raw.exists() else []
print(f"   {len(paths)} raw files")
lines, markets, n_events = Counter(), Counter(), 0
for p in paths:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        continue
    for ev in events(data):
        n_events += 1
        for bk in ev["bookmakers"]:
            for m in bk.get("markets", []):
                markets[(bk.get("key"), m.get("key"))] += 1
                if "corner" in str(m.get("key")):
                    pts = sorted({(o.get("name"), o.get("point")) for o in m.get("outcomes", [])}, key=str)
                    lines[(bk.get("key"), m.get("key"), tuple(pts))] += 1
print(f"   events seen: {n_events}")
print("   markets per bookmaker:")
for k, v in sorted(markets.items(), key=str):
    print("    ", k, v)
print("   corners lines (bookmaker, market, outcomes) -> count:")
for k, v in lines.most_common(15):
    print("    ", k, v)