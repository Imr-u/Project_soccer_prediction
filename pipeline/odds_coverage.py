"""A1 data spike: for every picked leg, which OddsPapi lines and bookmakers exist, and which price
is usable at announced_at. Writes data/odds_coverage_report.csv and prints a summary.

Usage:  python pipeline/odds_coverage.py [--root .]
Reads only files already in the repo; makes no API calls.
"""
import argparse
import csv
import gzip
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from teams import canon

# key -> (market_type, line, kind)
TARGETS = {"under_4.5": ("totals", 4.5, "under"),
           "corners_11.5": ("totals-corners", 11.5, "under"),
           "dc_12": ("doublechance", None, "12")}
OWN = {"goals": "under_4.5", "corners": "corners_11.5"}
DC12_NAMES = {"12", "1or2", "homeoraway", "1-2"}


def ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def is_target(row, key):
    mtype, line, kind = TARGETS[key]
    if row["market_type"] != mtype or row["period"] != "fulltime":
        return False
    if line is not None:
        try:
            if abs(float(row["handicap"]) - line) > 1e-9:
                return False
        except (TypeError, ValueError):
            return False
    name = row["outcome_name"].lower().replace(" ", "")
    return name in DC12_NAMES if kind == "12" else name.startswith("under")


def usable_price(row, announced, kickoff):
    """Latest stored price that was already in effect at announced_at -> (price, source).

    Files keep only first / 24h / 6h / 1h / last, so a checkpoint at KO-h is usable iff
    KO-h <= announced_at, i.e. h >= hours between announcement and kickoff.
    """
    hrs = (kickoff - announced).total_seconds() / 3600
    if hrs <= 0:
        return None, "announced_after_kickoff"
    for h in (1, 6, 24):
        v = row.get(f"price_{h}h_before")
        if h >= hrs and v not in (None, ""):
            return float(v), f"{h}h"
    if row.get("first_created_at") and ts(row["first_created_at"]) <= announced:
        return float(row["first_price"]), "first"
    return None, "no_price_before_announcement"


def read(path):
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    root = Path(ap.parse_args().root)

    fixtures = {}
    for r in read(root / "enrichment/odds_api/fixture_status.csv"):
        if r["status"] == "COMPLETE":
            key = (canon(r["home_team"], "oddspapi"), canon(r["away_team"], "oddspapi"))
            fixtures.setdefault(key, []).append(r)

    legs = []
    for model, name in (("goals", "picks_log.csv"), ("corners", "corner_picks_log.csv")):
        legs += [{**r, "kind": model} for r in read(root / "data" / name) if r["picked"] == "1"]

    out, dc_names = [], set()
    for L in legs:
        d = datetime.fromisoformat(L["date"]).date()
        cands = [f for f in fixtures.get((canon(L["home"]), canon(L["away"])), [])
                 if abs((datetime.fromisoformat(f["date"]).date() - d).days) <= 1]
        row = {"model": L["model"], "batch": L["batch_id"], "date": L["date"], "home": L["home"],
               "away": L["away"], "fixture_id": cands[0]["fixture_id"] if cands else "",
               "own_line": OWN[L["kind"]], "own_usable": "", "note": ""}
        for k in TARGETS:
            row[f"books_{k}"] = ""
        if not cands:
            row["note"] = "no odds file (pending or outside window)"
            out.append(row)
            continue
        path = root / "enrichment/odds_api/odds" / f"{cands[0]['fixture_id']}.csv.gz"
        with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        dc_names |= {r["outcome_name"] for r in rows if r["market_type"] == "doublechance" and r["period"] == "fulltime"}
        for k in TARGETS:
            row[f"books_{k}"] = "|".join(sorted({r["bookmaker"] for r in rows if is_target(r, k)}))
        announced = ts(L["announced_at"])
        usable = []
        for r in rows:
            if is_target(r, OWN[L["kind"]]):
                price, src = usable_price(r, announced, ts(r["kickoff_utc"]))
                usable.append(f"{r['bookmaker']}:{src}:{price}")
        row["own_usable"] = ";".join(sorted(usable))
        if not usable:
            row["note"] = "own line missing in odds file"
        out.append(row)

    dest = root / "data" / "odds_coverage_report.csv"
    dest.parent.mkdir(exist_ok=True)
    with open(dest, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(out)

    print(f"{len(out)} picked legs, report: {dest}")
    for k in TARGETS:
        n = sum(1 for r in out if r[f"books_{k}"])
        print(f"  {k}: line present for {n} legs")
    print(f"  own line has a price usable at announced_at: {sum(1 for r in out if 'None' not in r['own_usable'] and r['own_usable'])}")
    print(f"  no odds file: {sum(1 for r in out if r['note'].startswith('no odds'))}")
    print(f"double chance outcome names seen (settle which one is '12'): {sorted(dc_names)}")


if __name__ == "__main__":
    main()