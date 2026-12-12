"""A3: backfill the pick odds from the OddsPapi files already in the repo. No API calls.

Output: alpha_source/odds/<bookmaker>/<season>.csv, e.g. alpha_source/odds/1xbet/2026-2027.csv.

One row per picked leg per bookmaker. price = latest stored price already in effect at announced_at
(24h / 6h / 1h checkpoint, else first price). If none exists the price is blank and
missing_reason says why. over_price is the Over at the same line and time (for no-vig),
closing_price / closing_over_price are the last pre-kickoff Under / Over (for no-vig closing-line value).

Append-only: a row already in a file is never changed. Picks that kicked off less than 3h ago are
skipped until their odds file exists.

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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--now")
    args = ap.parse_args()
    root = Path(args.root)
    odds_dir = root / "alpha_source" / "odds"
    now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc))

    old_combined = odds_dir / "pick_odds_log.csv"
    if old_combined.exists():
        sys.exit(f"ERROR: {old_combined} is the old single-file layout. Delete it and run again; "
                 "the per-bookmaker files are rebuilt from the stored odds files.")

    fixtures = {}
    for r in read(root / "enrichment/odds_api/fixture_status.csv"):
        if r["status"] == "COMPLETE":
            fixtures.setdefault((canon(r["home_team"], "oddspapi"), canon(r["away_team"], "oddspapi")), []).append(r)

    existing = []
    for book in BOOKS:
        for path in sorted((odds_dir / book).glob("*.csv")):
            part = read(path)
            if part and "closing_over_price" not in part[0]:
                sys.exit(f"ERROR: {path} was written by an older version (no closing_over_price column). "
                         "Delete the odds folder's csv files and run again.")
            existing += part
    have = {(r["kind"], r["model"], r["batch_id"], r["home"], r["away"], r["bookmaker"]) for r in existing}

    legs = []
    for market, name in (("goals", "picks_log.csv"), ("corners", "corner_picks_log.csv")):
        legs += [{**r, "market": market} for r in read(root / "data" / name) if r["picked"] == "1"]
    if not legs:
        sys.exit("ERROR: no picked legs found; is the repo up to date (git pull)?")

    new = []
    for L in legs:
        d = date.fromisoformat(L["date"])
        log_ko = kickoff_utc(d, L["time"])
        if log_ko + FINISHED_BUFFER > now:
            continue                                         # not finished yet
        mtype, line = LINES[L["market"]]
        cands = [f for f in fixtures.get((canon(L["home"]), canon(L["away"])), [])
                 if abs((date.fromisoformat(f["date"]) - d).days) <= 1]
        file_rows = []
        if cands:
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
                   "home": L["home"], "away": L["away"], "fixture_id": cands[0]["fixture_id"] if cands else "",
                   "line": line, "bookmaker": book, "reference": int(book == REFERENCE),
                   "price": "", "price_source": "", "price_time": "", "over_price": "", "closing_price": "",
                   "closing_time": "", "closing_over_price": "", "missing_reason": ""}
            under = find(file_rows, book, mtype, line, "under") if file_rows else None
            if not cands:
                row["missing_reason"] = "no_odds_file"
            elif under is None:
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
        path = odds_dir / book / f"{season}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not path.exists()
        with open(path, "a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
            if fresh:
                w.writeheader()
            w.writerows(part)

    allrows = existing + new
    print(f"{len(new)} rows added, {len(allrows)} in {odds_dir}/<bookmaker>/<season>.csv")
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