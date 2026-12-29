"""Helpers for picking across every league in leagues.py: all results, announce days, log writing, 12 history."""
import csv
import math
from pathlib import Path

from build_fixtures import window_end
from corner_model import load_corner_results
from leagues import LEAGUES
from pick_12 import LEGS, evaluate, history_cutoff, load_matches
from pick_model import load_results

MIN_GAMES = 8


def _tagged(loader):
    rows = []
    for lg in LEAGUES.values():
        rows += [{**m, "league": lg.div} for m in loader(lg.results_dir)]
    return sorted(rows, key=lambda m: m["date"])


def all_results():
    return _tagged(load_results)


def all_corner_results():
    return _tagged(load_corner_results)


def announce_day(now):
    """Rounds go out on the first run of Tuesday and Friday: the Odds API already lists the whole window."""
    return now.weekday() in (1, 4)


def history_rounds(matches):
    """Past pooled rounds: the same Fri-Mon / Tue-Thu windows as live, all leagues together, per season."""
    groups = {}
    for m in matches:
        d = m["date"]
        monday = d.toordinal() - d.weekday()
        groups.setdefault((m["season"], monday, d.weekday() in (1, 2, 3)), []).append(m)
    ordered = sorted(groups.values(), key=lambda g: min(x["date"] for x in g))
    out = []
    for i, games in enumerate(ordered):
        if sum(g["p"] is not None for g in games) >= MIN_GAMES:
            out.append({"season": games[0]["season"], "week": i, "games": [g for g in games if g["p"] is not None]})
    return out


def pooled_cutoff(divs=None):
    """Median 4-leg win chance over past pooled rounds (None until there is enough history)."""
    matches = []
    for lg in [l for d, l in LEAGUES.items() if not divs or d in divs]:
        matches += load_matches(lg.results_dir)
    return history_cutoff(evaluate(history_rounds(matches)))


def append_log(path, fields, rows):
    """Append rows. A log written with fewer columns gets the new ones added, blank; old values are not changed."""
    path = Path(path)
    old = []
    header = None
    if path.exists():
        with open(path, encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            header = reader.fieldnames
            old = list(reader) if header != fields else []
    rewrite = header != fields
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w" if rewrite else "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n", restval="")
        if rewrite:
            w.writeheader()
            w.writerows(old)
        w.writerows(rows)
