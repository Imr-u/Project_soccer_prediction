"""ARCHIVE ONLY: backfill the odds of rounds ALREADY PLAYED from the OddsPapi files in enrichment/odds_api/.

Nothing live depends on this. Rounds announced after LAST_BACKFILL_BATCH are priced from The Odds API
(pipeline/fetch_odds.py), not from here. Run it by hand, once, after the last old round has finished and the
OddsPapi collector has fetched its games. It is not part of update.yml.

Output: enrichment/odds_api/backfill/<bookmaker>/<season>.csv, e.g. enrichment/odds_api/backfill/1xbet/2026-2027.csv

One row per picked leg per bookmaker. price = latest stored price already in effect at announced_at
(24h / 6h / 1h checkpoint, else first price). If none exists the price is blank and
missing_reason says why. over_price is the Over at the same line and time (for no-vig),
closing_price / closing_over_price are the last pre-kickoff Under / Over (for no-vig closing-line value).

A leg whose odds file has not arrived yet gets NO row (it is counted as "waiting"), so it can be filled in on a
later run. Rows already written are never changed, except that old "no_odds_file" placeholder rows from an earlier
version of this script are removed so they cannot block the real price.

Usage:  python pipeline/pick_odds.py [--now 2026-12-12T12:00:00Z]
"""
import argparse
import csv
import gzip
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from odds_coverage import read, ts, usable_price
from pick_model import kickoff_utc
from teams import canon

ROOT = Path(__file__).resolve().parent.parent
LINES = {"goals": ("totals", 4.5), "corners": ("totals-corners", 11.5)}
BOOKS = ["1xbet", "bet365", "pinnacle"]
REFERENCE = "1xbet"
LAST_BACKFILL_BATCH = "2026-12-12"      # rounds with a later batch id are priced from The Odds API, not here
FINISHED_BUFFER = timedelta(hours=3)
FIELDS = ["kind", "market", "model", "batch_id", "announced_at", "season", "date", "time", "home", "away",
          "fixture_id", "line", "bookmaker", "reference", "price", "price_source", "price_time",
          "over_price", "closing_price", "closing_time", "closing_over_price", "missing_reason"]


def find(rows, book, mtype, line, side):
    for r in rows:
        if r["bookmaker"] == book and r["market_type"] == mtype and r["period"] == "fulltime":
            try:
                if abs(float(r["handicap"]) - line) > 1e-9:
                    continue
            except (TypeError, ValueError):
                continue
            if r["outcome_name"].lower().replace(" ", "").startswith(side):
                return r
    return None


def price_time(source, row, ko):
    if source == "first":
        return row["first_created_at"]
    return (ko - timedelta(hours=int(source[:-1]))).isoformat()


def old_layout_present(root):
    """A backfill file still sitting in alpha_source/odds (that folder now holds The Odds API tables only)."""
    for path in sorted((root / "alpha_source" / "odds").glob("*/*.csv")):
        with open(path, encoding="utf-8", newline="") as f:
            if "kind" in next(csv.reader(f), []):
                return path
    return None


def load_existing(backfill_dir):
    """Existing rows from every file; legacy no_odds_file placeholders are removed from the files."""
    existing, removed = [], 0
    for book in BOOKS:
        for path in sorted((backfill_dir / book).glob("*.csv")):
            part = read(path)
            if part and "closing_over_price" not in part[0]:
                sys.exit(f"ERROR: {path} was written by an older version (no closing_over_price column). "
                         "Delete the csv files in that folder and run again; they are rebuilt from the stored odds files.")
            keep = [r for r in part if r.get("missing_reason") != "no_odds_file"]
            if len(keep) != len(part):
                removed += len(part) - len(keep)
                with open(path, "w", encoding="utf-8", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
                    w.writeheader()
                    w.writerows(keep)
            existing += keep
    return existing, removed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--now")
    args = ap.parse_args()
    root = Path(args.root)
    backfill_dir = root / "enrichment" / "odds_api" / "backfill"
    now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc))

    stale = old_layout_present(root)
    if stale:
        sys.exit(f"ERROR: {stale} is an old backfill file. Move the folder first: "
                 "git mv alpha_source/odds enrichment/odds_api/backfill")

    fixtures = {}
    for r in read(root / "enrichment/odds_api/fixture_status.csv"):
        if r["status"] == "COMPLETE":
            fixtures.setdefault((canon(r["home_team"], "oddspapi"), canon(r["away_team"], "oddspapi")), []).append(r)

    existing, removed = load_existing(backfill_dir)
    have = {(r["kind"], r["model"], r["batch_id"], r["home"], r["away"], r["bookmaker"]) for r in existing}

    legs = []
    for market, name in (("goals", "picks_log.csv"), ("corners", "corner_picks_log.csv")):
        legs += [{**r, "market": market} for r in read(root / "data" / name)
                 if r["picked"] == "1" and r["batch_id"][:10] <= LAST_BACKFILL_BATCH]
    if not legs:
        sys.exit("ERROR: no picked legs found; is the repo up to date (git pull)?")

    new, waiting = [], 0
    for L in legs:
        d = date.fromisoformat(L["date"])
        log_ko = kickoff_utc(d, L["time"])
        if log_ko + FINISHED_BUFFER > now:
            continue                                         # not finished yet
        if all(("backfill", L["model"], L["batch_id"], L["home"], L["away"], b) in have for b in BOOKS):
            continue
        mtype, line = LINES[L["market"]]
        cands = [f for f in fixtures.get((canon(L["home"]), canon(L["away"])), [])
                 if abs((date.fromisoformat(f["date"]) - d).days) <= 1]
        if not cands:
            waiting += 1                                     # finished, but the OddsPapi file has not arrived yet
            continue
        path = root / "enrichment/odds_api/odds" / f"{cands[0]['fixture_id']}.csv.gz"
        if not path.exists():
            sys.exit(f"ERROR: {path} is listed as COMPLETE but missing; is the repo up to date (git pull)?")
        with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
            file_rows = list(csv.DictReader(f))
        announced = ts(L["announced_at"])
        for book in BOOKS:
            key = ("backfill", L["model"], L["batch_id"], L["home"], L["away"], book)
            if key in have:
                continue
            row = {"kind": "backfill", "market": L["market"], "model": L["model"], "batch_id": L["batch_id"],
                   "announced_at": L["announced_at"], "season": L["season"], "date": L["date"], "time": L["time"],
                   "home": L["home"], "away": L["away"], "fixture_id": cands[0]["fixture_id"],
                   "line": line, "bookmaker": book, "reference": int(book == REFERENCE),
                   "price": "", "price_source": "", "price_time": "", "over_price": "", "closing_price": "",
                   "closing_time": "", "closing_over_price": "", "missing_reason": ""}
            under = find(file_rows, book, mtype, line, "under")
            if under is None:
                row["missing_reason"] = "line_not_offered"
            else:
                ko = ts(under["kickoff_utc"])
                price, src = usable_price(under, announced, ko)
                over = find(file_rows, book, mtype, line, "over")
                if price is None:
                    row["missing_reason"] = src
                else:
                    row.update(price=price, price_source=src, price_time=price_time(src, under, ko))
                    if over is not None:
                        op, _ = usable_price(over, announced, ts(over["kickoff_utc"]))
                        row["over_price"] = "" if op is None else op
                row["closing_price"], row["closing_time"] = under["last_price"], under["last_created_at"]
                row["closing_over_price"] = over["last_price"] if over is not None else ""
            new.append(row)

    by_file = {}
    for r in new:
        by_file.setdefault((r["bookmaker"], r["season"]), []).append(r)
    for (book, season), part in sorted(by_file.items()):
        path = backfill_dir / book / f"{season}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not path.exists()
        with open(path, "a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
            if fresh:
                w.writeheader()
            w.writerows(part)

    allrows = existing + new
    print(f"{len(new)} rows added, {len(allrows)} in {backfill_dir}/<bookmaker>/<season>.csv")
    if removed:
        print(f"Removed {removed} old 'no_odds_file' placeholder rows")
    print(f"Legs waiting for their OddsPapi file: {waiting}")
    for book in BOOKS:
        mine = [r for r in allrows if r["bookmaker"] == book]
        print(f"  {book}: {sum(1 for r in mine if r['price'] != '')} priced of {len(mine)}")
    ref_missing = [r for r in allrows if r["reference"] in (1, "1") and r["price"] == ""]
    print(f"Reference bookmaker ({REFERENCE}) unpriced picks: {len(ref_missing)}")
    for r in ref_missing:
        print(f"  {r['market']} {r['batch_id']} {r['home']} v {r['away']}: {r['missing_reason']}")
    ref_no_over = [r for r in allrows if r["reference"] in (1, "1") and r["price"] != "" and r["closing_over_price"] == ""]
    print(f"Reference bookmaker priced picks without a closing Over (no no-vig CLV): {len(ref_no_over)}")


if __name__ == "__main__":
    main()