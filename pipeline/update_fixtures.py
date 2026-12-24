"""Download the upcoming-fixtures file from football-data.co.uk, keep only the
rows of each league in leagues.py that haven't been played yet, and save them to
data/fixtures.csv (EPL) and data/fixtures_<code>.csv (other leagues).

Usage (from anywhere):  python pipeline/update_fixtures.py

The site's file only ever lists the next round of matches, refreshed about
Friday (weekend games) and Tuesday (midweek games). An empty result is normal
during international breaks and the off-season, so it is not an error.

Exit codes:
  0  ok: updated, unchanged, or no upcoming matches
  1  the download failed, the file doesn't look like a fixtures file, or a league has an unknown team name
"""
import csv
import io
import sys
from pathlib import Path

from leagues import LEAGUES
from update_results import LEAGUE, NotPublished, check_teams, current_season, download

FIXTURES_URL = "https://www.football-data.co.uk/fixtures.csv"
REQUIRED_COLUMNS = ["Div", "Date", "Time", "HomeTeam", "AwayTeam"]
DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def read_fixtures(raw, league=LEAGUE):
    """Return (column names, rows of one league) from the raw fixtures download."""
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    fields = [f for f in (reader.fieldnames or []) if f]
    missing = [c for c in REQUIRED_COLUMNS if c not in fields]
    if missing:
        raise ValueError(f"fixtures file is missing expected columns: {missing}")
    rows = [
        r
        for r in reader
        if (r.get("Div") or "").strip() == league
        and (r.get("HomeTeam") or "").strip()
    ]
    return fields, rows


def read_results(results_path):
    """Return (played, teams) from the season results file.

    played: set of (home, away) pairs that already have a result.
    teams:  every team name that appears in the file.
    """
    played, teams = set(), set()
    if not Path(results_path).exists():
        return played, teams
    with open(results_path, encoding="utf-8-sig", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            home = (r.get("HomeTeam") or "").strip()
            away = (r.get("AwayTeam") or "").strip()
            if not home:
                continue
            teams.update([home, away])
            if (r.get("FTR") or "").strip():  # has a result = already played
                played.add((home, away))
    return played, teams


def fixtures_name(league):
    return "fixtures.csv" if league == LEAGUE else f"fixtures_{league}.csv"


def update_fixtures(results_path, out_dir=DATA_DIR, fetch=download, league=LEAGUE):
    try:
        raw = fetch(FIXTURES_URL)
    except NotPublished:
        raise RuntimeError(f"fixtures file not found at {FIXTURES_URL}")

    fields, rows = read_fixtures(raw, league)
    check_teams(rows, league)
    played, _ = read_results(results_path)

    upcoming = [
        r for r in rows
        if ((r["HomeTeam"].strip(), r["AwayTeam"].strip())) not in played
    ]

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore",
                            lineterminator="\n")
    writer.writeheader()
    writer.writerows(upcoming)
    new_text = buf.getvalue()

    dest = Path(out_dir) / fixtures_name(league)
    summary = (f"fixtures: {len(rows)} {league} rows in download, "
               f"{len(rows) - len(upcoming)} already played, "
               f"{len(upcoming)} upcoming")

    if dest.exists() and dest.read_text(encoding="utf-8") == new_text:
        print(f"{summary} (unchanged)")
        return "unchanged"

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(new_text, encoding="utf-8")
    print(f"{summary} (written to {dest.name})")
    return "updated"


def main():
    try:
        raw = download(FIXTURES_URL)          # one file holds every league
    except (NotPublished, RuntimeError) as e:
        print(f"ERROR: fixtures download failed: {e}", file=sys.stderr)
        return 1
    failed = 0
    for lg in LEAGUES.values():
        season, _ = current_season(start_month=lg.season_start_month)
        try:
            update_fixtures(lg.results_dir / f"{season}.csv", fetch=lambda url: raw, league=lg.div)
        except (ValueError, RuntimeError, OSError) as e:
            print(f"ERROR: {lg.name}: {e}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())