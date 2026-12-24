"""One entry per league. Adding a league = one League(...) entry with its team map; no code edits elsewhere.

teams maps canonical name (football-data.co.uk spelling) -> other spellings. current = clubs in the 2026-27 data;
the rest of the map is clubs that only appear in older seasons. Case and accents are ignored when matching.
"""
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN_KEY = "THE_ODDS_API_KEY"
SECOND_KEY = "THE_ODDS_API_KEY_2"
UNIBET = {"twelve": "unibet", "goals": "unibet", "corners": "unibet"}   # enabled market -> Odds API bookmaker key


@dataclass(frozen=True)
class League:
    div: str                  # football-data code
    name: str
    sport_key: str            # The Odds API
    key_env: str              # which API key pays for this league
    results_dir: Path
    markets: dict
    teams: dict
    old: tuple = ()           # canonical names of clubs not in the current season
    season_start_month: int = 8

    @property
    def current(self):
        return set(self.teams) - set(self.old)


def _old(*names):
    return {n: [] for n in names}


EPL_OLD = ("Burnley", "Leicester", "Luton", "Norwich", "Sheffield United", "Southampton", "Watford",
           "West Brom", "West Ham", "Wolves")
EPL_TEAMS = {
    "Arsenal": ["Arsenal FC"], "Aston Villa": [], "Bournemouth": ["AFC Bournemouth"], "Brentford": ["Brentford FC"],
    "Brighton": ["Brighton & Hove Albion", "Brighton and Hove Albion"], "Chelsea": ["Chelsea FC"],
    "Coventry": ["Coventry City"], "Crystal Palace": [], "Everton": ["Everton FC"], "Fulham": ["Fulham FC"],
    "Hull": ["Hull City"], "Ipswich": ["Ipswich Town"], "Leeds": ["Leeds United"], "Liverpool": ["Liverpool FC"],
    "Man City": ["Manchester City"], "Man United": ["Manchester United", "Manchester Utd"],
    "Newcastle": ["Newcastle United"], "Nott'm Forest": ["Nottingham Forest", "Nottm Forest"],
    "Sunderland": ["Sunderland AFC"], "Tottenham": ["Tottenham Hotspur", "Spurs"],
    "Burnley": ["Burnley FC"], "Leicester": ["Leicester City"], "Luton": ["Luton Town"], "Norwich": ["Norwich City"],
    "Sheffield United": ["Sheffield Utd"], "Southampton": ["Southampton FC"], "Watford": ["Watford FC"],
    "West Brom": ["West Bromwich Albion"], "West Ham": ["West Ham United"],
    "Wolves": ["Wolverhampton Wanderers", "Wolverhampton"],
}

# Other spellings below for the four new leagues are expected, not yet checked against the API (run check_names.py).
D1_OLD = ("Bielefeld", "Bochum", "Darmstadt", "Greuther Furth", "Heidenheim", "Hertha", "Holstein Kiel",
          "St Pauli", "Wolfsburg")
D1_TEAMS = {
    "Augsburg": ["FC Augsburg"], "Bayern Munich": ["Bayern Munchen", "FC Bayern Munich"],
    "Dortmund": ["Borussia Dortmund"], "Ein Frankfurt": ["Eintracht Frankfurt"],
    "Elversberg": ["SV Elversberg", "SV 07 Elversberg"], "FC Koln": ["1. FC Koln", "FC Cologne"],
    "Freiburg": ["SC Freiburg"], "Hamburg": ["Hamburger SV"], "Hoffenheim": ["TSG Hoffenheim", "TSG 1899 Hoffenheim"],
    "Leverkusen": ["Bayer Leverkusen", "Bayer 04 Leverkusen"],
    "M'gladbach": ["Borussia Monchengladbach", "Monchengladbach"], "Mainz": ["FSV Mainz 05", "Mainz 05"],
    "Paderborn": ["SC Paderborn", "SC Paderborn 07"], "RB Leipzig": [], "Schalke 04": ["FC Schalke 04"],
    "Stuttgart": ["VfB Stuttgart"], "Union Berlin": ["1. FC Union Berlin"], "Werder Bremen": ["SV Werder Bremen"],
    **_old(*D1_OLD),
}

F1_OLD = ("Ajaccio", "Bordeaux", "Clermont", "Metz", "Montpellier", "Nantes", "Reims", "St Etienne")
F1_TEAMS = {
    "Angers": ["Angers SCO"], "Auxerre": ["AJ Auxerre"], "Brest": ["Stade Brestois", "Stade Brestois 29"],
    "Le Havre": ["Le Havre AC"], "Le Mans": ["Le Mans FC"], "Lens": ["RC Lens"], "Lille": ["Lille OSC"],
    "Lorient": ["FC Lorient"], "Lyon": ["Olympique Lyonnais"], "Marseille": ["Olympique Marseille"],
    "Monaco": ["AS Monaco"], "Nice": ["OGC Nice"], "Paris FC": [],
    "Paris SG": ["Paris Saint Germain", "Paris Saint-Germain"], "Rennes": ["Stade Rennais", "Stade Rennes"],
    "Strasbourg": ["RC Strasbourg", "RC Strasbourg Alsace"], "Toulouse": ["Toulouse FC"], "Troyes": ["ESTAC Troyes"],
    **_old(*F1_OLD),
}

SP1_OLD = ("Almeria", "Cadiz", "Eibar", "Girona", "Granada", "Huesca", "Las Palmas", "Leganes", "Mallorca",
           "Oviedo", "Valladolid")
SP1_TEAMS = {
    "Alaves": ["Deportivo Alaves"], "Ath Bilbao": ["Athletic Bilbao", "Athletic Club"],
    "Ath Madrid": ["Atletico Madrid"], "Barcelona": ["FC Barcelona"], "Betis": ["Real Betis"],
    "Celta": ["Celta Vigo", "Celta de Vigo"], "Elche": ["Elche CF"], "Espanol": ["Espanyol"], "Getafe": ["Getafe CF"],
    "La Coruna": ["Deportivo La Coruna", "Deportivo de La Coruna"], "Levante": ["Levante UD"],
    "Malaga": ["Malaga CF"], "Osasuna": ["CA Osasuna"], "Real Madrid": [],
    "Santander": ["Racing Santander", "Racing de Santander", "Real Racing Club de Santander"], "Sevilla": ["Sevilla FC"], "Sociedad": ["Real Sociedad"],
    "Valencia": ["Valencia CF"], "Vallecano": ["Rayo Vallecano"], "Villarreal": ["Villarreal CF"],
    **_old(*SP1_OLD),
}

I1_OLD = ("Benevento", "Cremonese", "Crotone", "Empoli", "Pisa", "Salernitana", "Sampdoria", "Spezia", "Verona")
I1_TEAMS = {
    "Atalanta": ["Atalanta BC"], "Bologna": ["Bologna FC"], "Cagliari": ["Cagliari Calcio"], "Como": ["Como 1907"],
    "Fiorentina": ["ACF Fiorentina"], "Frosinone": ["Frosinone Calcio"], "Genoa": ["Genoa CFC"],
    "Inter": ["Inter Milan", "Internazionale"], "Juventus": ["Juventus FC"], "Lazio": ["SS Lazio"],
    "Lecce": ["US Lecce"], "Milan": ["AC Milan"], "Monza": ["AC Monza"], "Napoli": ["SSC Napoli"],
    "Parma": ["Parma Calcio"], "Roma": ["AS Roma"], "Sassuolo": ["Sassuolo Calcio"], "Torino": ["Torino FC"],
    "Udinese": ["Udinese Calcio"], "Venezia": ["Venezia FC"],
    **_old(*I1_OLD),
}

_A = ROOT / "alpha_source"
LEAGUES = {
    lg.div: lg for lg in (
        League("E0", "Premier League", "soccer_epl", MAIN_KEY, _A, UNIBET, EPL_TEAMS, EPL_OLD),
        League("D1", "Bundesliga", "soccer_germany_bundesliga", MAIN_KEY, _A / "D1", UNIBET, D1_TEAMS, D1_OLD),
        League("F1", "Ligue 1", "soccer_france_ligue_one", MAIN_KEY, _A / "F1", UNIBET, F1_TEAMS, F1_OLD),
        League("SP1", "La Liga", "soccer_spain_la_liga", SECOND_KEY, _A / "SP1", UNIBET, SP1_TEAMS, SP1_OLD),
        League("I1", "Serie A", "soccer_italy_serie_a", SECOND_KEY, _A / "I1", UNIBET, I1_TEAMS, I1_OLD),
    )
}