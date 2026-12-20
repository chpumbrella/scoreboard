"""Generate a fake but realistic 2026-27 season in the CollegeBasketballData.com format.

Used only for testing.  Uses the real draft teams (in the data source's spelling),
Division I filler teams, non-Division I opponents, a full 68-team NCAA bracket
(only some games labeled "NCAA"), and an NIT.  Returns the "truth" of the
bracket so tests can check the NCAA logic independently.

    python tests/synthetic.py OUTDIR
"""
import csv
import datetime as dt
import json
import os
import random
import sys
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
HERE = os.path.dirname(os.path.abspath(__file__))
LEAGUE = os.path.join(HERE, "..", "league")


def _utc(date, hour, minute=0):
    local = dt.datetime(date.year, date.month, date.day, hour, minute, tzinfo=ET)
    return local.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def generate(seed=7, league_dir=LEAGUE):
    rnd = random.Random(seed)
    with open(os.path.join(league_dir, "team_names.csv"), encoding="utf-8") as f:
        tn = {r["our_name"]: r["data_name"] for r in csv.DictReader(f)}
    with open(os.path.join(league_dir, "draft.csv"), encoding="utf-8") as f:
        drafted = sorted({t for r in csv.DictReader(f) for t in (r["team"], r["second_half_team"]) if t})
    d1 = sorted({tn.get(t, t) for t in drafted}) + [f"Filler University {i}" for i in range(1, 121)]
    rating = {t: rnd.gauss(0, 1.1) for t in d1}
    smalls = [f"Small College {i}" for i in range(1, 41)]
    games, gid = [], [1000]

    def add(date, hour, home, away, hp, ap, home_d1=True, away_d1=True, tourn="", notes=""):
        gid[0] += 1
        games.append({
            "id": gid[0], "startDate": _utc(date, hour, rnd.choice([0, 30])), "status": "final",
            "homeTeam": home, "homePoints": hp, "homeConference": "Conf" if home_d1 else None,
            "awayTeam": away, "awayPoints": ap, "awayConference": "Conf" if away_d1 else None,
            "tournament": tourn, "gameNotes": notes,
        })

    def play(date, a, b, hour=None, tourn="", notes="", a_d1=True, b_d1=True, p_a=None):
        p = p_a if p_a is not None else 1 / (1 + 2.718 ** (-(rating.get(a, 0) - rating.get(b, 0))))
        a_wins = rnd.random() < p
        hi, lo = sorted([rnd.randint(58, 95), rnd.randint(50, 90)], reverse=True)
        if hi == lo:
            hi += 1
        hp, ap = (hi, lo) if a_wins else (lo, hi)
        add(date, hour if hour is not None else rnd.choice([12, 14, 17, 19, 20, 21, 22]),
            a, b, hp, ap, a_d1, b_d1, tourn, notes)
        return a if a_wins else b

    day = dt.date(2026, 11, 1)
    while day <= dt.date(2027, 3, 14):
        for _ in range(45 if day.month != 3 else 30):
            a, b = rnd.sample(d1, 2)
            if rnd.random() < 0.12:
                play(day, a, rnd.choice(smalls), b_d1=False, p_a=0.93)
            else:
                play(day, a, b)
        day += dt.timedelta(days=1)

    # ---- NCAA bracket: 60 direct entries + 4 First Four winners (8 teams) ----
    pool = rnd.sample(d1, 68)
    ff_teams, field = pool[:8], pool[8:]
    d = dt.date(2027, 3, 16)
    truth = {"wins": {}, "lost": set(), "champion": None, "ff_losers": []}
    ncaa_wins = {t: 0 for t in pool}
    lab = "NCAA Tournament"
    ff_winners = []
    for i in range(4):
        w = play(d + dt.timedelta(days=i // 2), ff_teams[2 * i], ff_teams[2 * i + 1],
                 tourn=lab if i == 0 else "", notes="First Four" if i == 0 else "")
        ff_winners.append(w)
        truth["ff_losers"].append(ff_teams[2 * i] if w == ff_teams[2 * i + 1] else ff_teams[2 * i + 1])
    live = field + ff_winners
    rnd.shuffle(live)
    schedule = [(dt.date(2027, 3, 18), 32, 2), (dt.date(2027, 3, 20), 16, 2), (dt.date(2027, 3, 25), 8, 2),
                (dt.date(2027, 3, 27), 4, 2), (dt.date(2027, 4, 3), 2, 1), (dt.date(2027, 4, 5), 1, 1)]
    for start_day, n_games, n_days in schedule:
        nxt = []
        for i in range(n_games):
            a, b = live[2 * i], live[2 * i + 1]
            w = play(start_day + dt.timedelta(days=i % n_days), a, b,
                     tourn=lab if i == 0 else "")
            ncaa_wins[w] += 1
            truth["lost"].add(b if w == a else a)
            nxt.append(w)
        live = nxt
    truth["champion"] = live[0]
    truth["wins"] = ncaa_wins

    # ---- NIT (labeled) among teams outside the NCAA field ----
    nit = [t for t in d1 if t not in pool][:8]
    cur = nit
    day = dt.date(2027, 3, 18)
    while len(cur) > 1:
        cur = [play(day, cur[2 * i], cur[2 * i + 1], tourn="NIT") for i in range(len(cur) // 2)]
        day += dt.timedelta(days=3)

    teams = [{"school": t, "conference": "Conf"} for t in d1]
    teams.append({"school": "Independent Club", "conference": None})
    return games, teams, truth


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(out, exist_ok=True)
    g, t, truth = generate()
    json.dump(g, open(os.path.join(out, "games.json"), "w"))
    json.dump(t, open(os.path.join(out, "teams.json"), "w"))
    print(len(g), "games written to", out)
