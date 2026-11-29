"""Shared reader/writer for data/live_results.csv.

This file holds results of PICKED games, fetched from Highlightly soon after full time, before
football-data.co.uk has published them. The validators use a live result only when football-data
does not have the game yet, and football-data always wins once it does.
"""
import csv
from pathlib import Path

LIVE = Path(__file__).resolve().parent.parent / "data" / "live_results.csv"
FIELDS = ["season", "date", "home", "away", "hg", "ag", "corners", "fetched_at"]


def _int(text):
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def read_live(path=LIVE):
    """{(season, home, away): {"date", "hg", "ag", "corners", "fetched_at"}} with ints or None."""
    if not Path(path).exists():
        return {}
    out = {}
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            out[(r["season"], r["home"], r["away"])] = {
                "date": r["date"], "hg": _int(r["hg"]), "ag": _int(r["ag"]),
                "corners": _int(r["corners"]), "fetched_at": r["fetched_at"]}
    return out


def write_live(rows, path=LIVE):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    blank = lambda v: "" if v is None else v
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        w.writeheader()
        for (season, home, away), v in sorted(rows.items(), key=lambda kv: (kv[1]["date"], kv[0])):
            w.writerow({"season": season, "date": v["date"], "home": home, "away": away,
                        "hg": blank(v["hg"]), "ag": blank(v["ag"]), "corners": blank(v["corners"]),
                        "fetched_at": v["fetched_at"]})