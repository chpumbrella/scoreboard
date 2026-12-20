#!/usr/bin/env python3
"""CHP college basketball wins pool: build script.

Standard library only (Python 3.12). Downloads game results from
CollegeBasketballData.com, computes every standing and prize, and writes
site/data.json for site/index.html to display.

Usage:
    python build.py                       # normal run (needs CBBD_API_KEY)
    python build.py --today 2026-12-19    # pretend it is another day
    python build.py --games-file g.json --teams-file t.json --out /tmp/data.json
                                          # use saved API responses, no key needed
"""
import argparse
import csv
import datetime as dt
import difflib
import json
import os
import re
import sys
import time
import tomllib
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from fractions import Fraction
from zoneinfo import ZoneInfo

API = "https://api.collegebasketballdata.com"
TBD = "TBD"

# Short built-in list of spellings the data source is known to use.
ALIASES = {
    "Connecticut": ["UConn"],
    "Miami FL": ["Miami"],
    "Mississippi": ["Ole Miss"],
    "Massachusetts": ["UMass"],
    "Penn": ["Pennsylvania"],
    "IL Chicago": ["UIC", "Illinois Chicago"],
    "NC State": ["North Carolina State", "N.C. State"],
    "UCF": ["Central Florida"],
    "SMU": ["Southern Methodist"],
    "USC": ["Southern California"],
    "VCU": ["Virginia Commonwealth"],
    "UNLV": ["Nevada-Las Vegas", "Nevada Las Vegas"],
    "UAB": ["Alabama-Birmingham"],
    "LSU": ["Louisiana State"],
    "FL Atlantic": ["Florida Atlantic"],
    "Loy Marymount": ["Loyola Marymount"],
}


class BuildError(Exception):
    """A problem the commissioner can understand and fix."""


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = []
        for r in csv.DictReader(f):
            if r is None or not any((v or "").strip() for v in r.values() if isinstance(v, str)):
                continue
            rows.append({(k or "").strip(): (v or "").strip() if isinstance(v, str) else v
                         for k, v in r.items()})
        return rows


def frac(w, l):
    return Fraction(w, w + l) if w + l else Fraction(0)


def pct_num(w, l):
    return round(w / (w + l), 4) if w + l else None


def money(x):
    return round(x + 1e-9, 2)


def norm_name(s):
    """Lowercase, no accents or punctuation; & = and; trailing St = State; leading Saint = St."""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[.'’`]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    parts = s.split()
    if len(parts) > 1 and parts[-1] == "st":
        parts[-1] = "state"
    if parts and parts[0] == "saint":
        parts[0] = "st"
    return " ".join(parts)


def parse_amount(s):
    s = (s or "").replace("$", "").replace(",", "").strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def ordinal(n):
    if 10 <= n % 100 <= 20:
        suf = "th"
    else:
        suf = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


# --------------------------------------------------------------------------
# Ranking and prize splitting
# --------------------------------------------------------------------------

def rank_entries(entries, tie_rule="record"):
    """Sort entries best to worst and assign places.

    entries: dicts with player, w, l, house.  Players with no games sort last.
    Real players are ranked without house entries.  Ties are never broken:
    with tie_rule "record" only identical W-L records tie; with "pct" any
    equal win % ties.  Adds place (int or None), tied (bool), label.
    """
    def sort_key(e):
        played = e["w"] + e["l"] > 0
        return (0 if played else 1, -frac(e["w"], e["l"]), -e["w"])

    def tie_id(e):
        if e["w"] + e["l"] == 0:
            return ("none",)
        return ("pct", frac(e["w"], e["l"])) if tie_rule == "pct" else ("rec", e["w"], e["l"])

    ordered = sorted(entries, key=sort_key)  # stable: ties keep input order
    real = [e for e in ordered if not e.get("house")]
    place_of = {}
    i = 0
    while i < len(real):
        j = i
        while j + 1 < len(real) and tie_id(real[j + 1]) == tie_id(real[i]):
            j += 1
        for k in range(i, j + 1):
            place_of[id(real[k])] = (i + 1, j > i)
        i = j + 1
    for e in ordered:
        if e.get("house"):
            e["place"], e["tied"], e["label"] = None, False, "—"
        else:
            p, t = place_of[id(e)]
            e["place"], e["tied"] = p, t
            e["label"] = f"{p}-T" if t else str(p)
    return ordered


def split_prizes(ranked, prizes):
    """Tied players split the combined money for the places they occupy.

    ranked: output of rank_entries.  Returns {player: amount}.  Players with
    no games never win; house entries never win.
    """
    out = {}
    real = [e for e in ranked if not e.get("house")]
    i = 0
    while i < len(real):
        j = i
        while j + 1 < len(real) and real[j + 1]["place"] == real[i]["place"]:
            j += 1
        group = real[i:j + 1]
        start = real[i]["place"] - 1
        total = sum(prizes[k] for k in range(start, start + len(group)) if k < len(prizes))
        for e in group:
            if e["w"] + e["l"] > 0 and total:
                out[e["player"]] = money(total / len(group))
        i = j + 1
    return out


# --------------------------------------------------------------------------
# Talking to CollegeBasketballData.com
# --------------------------------------------------------------------------

def http_get_json(path, params, key):
    url = f"{API}{path}?{urllib.parse.urlencode(params)}" if params else f"{API}{path}"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        "User-Agent": "chp-pool-site/1.0",
    })
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise BuildError(
                    "CollegeBasketballData.com rejected the API key (error %d). Check that the "
                    "CBBD_API_KEY secret in GitHub (Settings > Secrets and variables > Actions) "
                    "holds your key exactly, with no extra spaces." % e.code)
            if e.code == 429:
                raise BuildError(
                    "CollegeBasketballData.com says the monthly request limit has been reached "
                    "(error 429). The site will keep showing the last good results; the limit "
                    "resets next month.")
            last = f"HTTP error {e.code}"
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            last = str(e)
        time.sleep(3 * (attempt + 1))
    raise BuildError(
        f"Could not reach CollegeBasketballData.com after several tries ({last}). "
        "The site will keep showing the last good results; the next scheduled run will try again.")


def pick(d, *keys):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def to_int(v):
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f)


def norm_api_game(g):
    """Reduce an API game to the fields we use (camelCase or snake_case accepted)."""
    return {
        "id": pick(g, "id", "gameId", "game_id"),
        "start": pick(g, "startDate", "start_date"),
        "status": pick(g, "status") or "",
        "home": pick(g, "homeTeam", "home_team"),
        "home_pts": to_int(pick(g, "homePoints", "home_points")),
        "home_conf": pick(g, "homeConference", "home_conference") or "",
        "away": pick(g, "awayTeam", "away_team"),
        "away_pts": to_int(pick(g, "awayPoints", "away_points")),
        "away_conf": pick(g, "awayConference", "away_conference") or "",
        "tournament": pick(g, "tournament") or "",
        "notes": pick(g, "gameNotes", "game_notes") or "",
    }


def unwrap_list(data):
    if isinstance(data, dict):
        for k in ("games", "teams", "data", "results"):
            if isinstance(data.get(k), list):
                return data[k]
    return data if isinstance(data, list) else []


def et_date(start, tz):
    if "T" not in str(start):
        return dt.date.fromisoformat(str(start)[:10])  # a plain date has no time to convert
    d = dt.datetime.fromisoformat(str(start).replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(tz).date()


def is_finished(g):
    """A normalized game with both scores and a final (or blank) status."""
    if g.get("home_pts") is None or g.get("away_pts") is None:
        return False
    st = (g.get("status") or "").lower()
    return (not st) or "final" in st


def et_time(start, tz):
    """'7:00 PM' in Eastern time, or None when the source gave only a date."""
    s = str(start)
    if "T" not in s:
        return None
    d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    d = d.astimezone(tz)
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"


def fetch_end(weeks, today):
    """Last date to request: two days past the end of the current week (dates are midnight UTC)."""
    cur = weeks[0]
    for w in weeks:
        if today >= w["start"]:
            cur = w
    last = cur["end"] or today
    return max(last, today) + dt.timedelta(days=2)


def team_names_from_api(data):
    out = []
    for t in unwrap_list(data):
        school = pick(t, "school", "name")
        if school and (pick(t, "conference") or ""):
            out.append(school)
    return sorted(set(out))


def load_games_and_teams(args, season_start, today, cache_dir, end=None):
    """Return (list of normalized games, list of Division I school names)."""
    if args.games_file:
        with open(args.games_file, encoding="utf-8") as f:
            games = [norm_api_game(g) for g in unwrap_list(json.load(f))]
        teams = []
        if args.teams_file:
            with open(args.teams_file, encoding="utf-8") as f:
                teams = team_names_from_api(json.load(f))
        return games, teams

    key = os.environ.get("CBBD_API_KEY", "").strip()
    if not key:
        raise BuildError(
            "No API key found. In GitHub go to Settings > Secrets and variables > Actions, "
            "add a repository secret named CBBD_API_KEY, and paste your free key from "
            "collegebasketballdata.com/key.")
    os.makedirs(cache_dir, exist_ok=True)
    gpath = os.path.join(cache_dir, "games.json")
    tpath = os.path.join(cache_dir, "teams.json")

    cache = {"season_start": None, "games": []}
    if os.path.exists(gpath):
        try:
            with open(gpath, encoding="utf-8") as f:
                cache = json.load(f)
        except (OSError, json.JSONDecodeError):
            cache = {"season_start": None, "games": []}
    if cache.get("season_start") != season_start.isoformat():
        cache = {"season_start": season_start.isoformat(), "games": []}  # new season: fresh cache
    by_id = {str(g["id"]): g for g in cache["games"] if g.get("id") is not None}

    if by_id:
        last = max((dt.datetime.fromisoformat(str(g["start"]).replace("Z", "+00:00")).date()
                    for g in by_id.values() if g.get("start") and is_finished(g)), default=None)
        start = last - dt.timedelta(days=3) if last else season_start - dt.timedelta(days=1)
    else:
        start = season_start - dt.timedelta(days=1)
    # Dates are read as midnight UTC, so end two days out to include tonight's late games.
    end = end or today + dt.timedelta(days=2)
    fresh = http_get_json("/games", {"startDateRange": start.isoformat(),
                                     "endDateRange": end.isoformat()}, key)
    for g in unwrap_list(fresh):
        ng = norm_api_game(g)
        if ng["id"] is not None:
            by_id[str(ng["id"])] = ng
    games = sorted(by_id.values(), key=lambda g: (g.get("start") or "", str(g["id"])))
    with open(gpath, "w", encoding="utf-8") as f:
        json.dump({"season_start": season_start.isoformat(), "games": games}, f,
                  ensure_ascii=False, separators=(",", ":"))

    teams = None
    if os.path.exists(tpath):
        try:
            with open(tpath, encoding="utf-8") as f:
                tc = json.load(f)
            age = (today - dt.date.fromisoformat(tc["fetched"])).days
            if age < 7 and tc.get("teams"):
                teams = tc["teams"]
        except (OSError, ValueError, KeyError):
            teams = None
    if teams is None:
        teams = team_names_from_api(http_get_json("/teams", {}, key))
        with open(tpath, "w", encoding="utf-8") as f:
            json.dump({"fetched": today.isoformat(), "teams": teams}, f, ensure_ascii=False)
    return games, teams


# --------------------------------------------------------------------------
# Team names
# --------------------------------------------------------------------------

def resolve_team_names(drafted, data_names, csv_map):
    """Map each drafted (pool-spelling) team to the data source's spelling.

    team_names.csv always wins.  Otherwise match only when confident (same
    name, built-in alias, or normalized comparison).  Never fuzzy-guess: a
    near miss only produces a note naming the closest school.
    Returns (our_to_data, notes).
    """
    data_set = set(data_names)
    by_norm = defaultdict(set)
    for d in data_names:
        by_norm[norm_name(d)].add(d)
    mapping, notes = {}, []
    for our in sorted(drafted):
        if our in csv_map:
            mapping[our] = csv_map[our]
            if data_set and csv_map[our] not in data_set:
                notes.append(f"team_names.csv maps \"{our}\" to \"{csv_map[our]}\", but no school "
                             f"with that name appears in the data. Check the spelling.")
            continue
        if our in data_set:
            mapping[our] = our
            continue
        alias = next((a for a in ALIASES.get(our, []) if a in data_set), None)
        if alias:
            mapping[our] = alias
            continue
        cands = by_norm.get(norm_name(our), set())
        if len(cands) == 1:
            mapping[our] = next(iter(cands))
            continue
        if data_set:
            close = difflib.get_close_matches(our, sorted(data_set), n=1, cutoff=0.7)
            hint = f" The closest school in the data is \"{close[0]}\"." if close else ""
            notes.append(f"Possible spelling difference: \"{our}\" was not matched to any school in "
                         f"the data.{hint} If it is the same school, add a line to league/team_names.csv.")
    return mapping, notes


# --------------------------------------------------------------------------
# The pool
# --------------------------------------------------------------------------

def load_league(league_dir):
    p = lambda n: os.path.join(league_dir, n)
    if not os.path.exists(p("settings.toml")):
        raise BuildError(f"Could not find {p('settings.toml')}. Run build.py from the repository folder.")
    with open(p("settings.toml"), "rb") as f:
        settings = tomllib.load(f)
    weeks = []
    for r in read_csv(p("weeks.csv")):
        weeks.append({
            "id": r["week"], "start": dt.date.fromisoformat(r["start_date"]),
            "half": int(r["half"]),
            "prize": r.get("weekly_prize", "").upper() in ("Y", "YES", "TRUE", "1"),
        })
    if not weeks:
        raise BuildError("league/weeks.csv is empty.")
    for i, w in enumerate(weeks):
        w["end"] = weeks[i + 1]["start"] - dt.timedelta(days=1) if i + 1 < len(weeks) else None
        w["label"] = f"Week {w['id']}" if w["id"].isdigit() else w["id"]
        if i and w["start"] <= weeks[i - 1]["start"]:
            raise BuildError(f"league/weeks.csv: {w['label']} must start after the week before it.")
    draft = read_csv(p("draft.csv"))
    misc_md = ""
    if os.path.exists(p("misc_prizes.md")):
        with open(p("misc_prizes.md"), encoding="utf-8") as f:
            misc_md = f.read()
    return {
        "settings": settings, "weeks": weeks, "draft": draft,
        "cup": read_csv(p("cup.csv")),
        "team_names": {r["our_name"]: r["data_name"] for r in read_csv(p("team_names.csv"))
                       if r.get("our_name") and r.get("data_name")},
        "payouts": read_csv(p("payouts.csv")),
        "cup_overrides": read_csv(p("cup_overrides.csv")),
        "guillotine_overrides": read_csv(p("guillotine_overrides.csv")),
        "hall": read_csv(p("hall_of_fame.csv")),
        "misc_md": misc_md,
    }


def is_ncaa_label(g):
    text = f"{g['tournament']} {g['notes']}"
    return bool(re.search(r"ncaa", text, re.I)) and not re.search(r"\bnit\b", text, re.I)


def analyze_ncaa(post_games, cfg):
    """Find NCAA tournament games and each team's round reached."""
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for g in post_games:
        parent[find(g["winner"])] = find(g["loser"])
    labeled = {find(g["winner"]) for g in post_games if is_ncaa_label(g)}
    ncaa = [g for g in post_games if find(g["winner"]) in labeled]
    per_day = Counter(g["date"] for g in ncaa)
    big_days = sorted(d for d, n in per_day.items() if n >= 8)
    first_day = big_days[0] if big_days else None
    wins, lost, in_field = Counter(), set(), set()
    for g in ncaa:
        in_field.update([g["winner"], g["loser"]])
        lost.add(g["loser"])
        if first_day is not None and g["date"] >= first_day:
            wins[g["winner"]] += 1
    champion = next((t for t, n in wins.items() if n >= 6), None)
    rounds = {2: "sweet_16", 3: "elite_8", 4: "final_four", 5: "runner_up"}
    labels = {"sweet_16": "Sweet 16 loser", "elite_8": "Elite 8 loser", "final_four": "Final Four loser",
              "runner_up": "Runner-up", "champion": "Champion"}
    alive_text = {2: "In the Sweet 16", 3: "In the Elite 8", 4: "In the Final Four", 5: "In the title game"}
    teams = {}
    for t in in_field:
        w = wins[t]
        if t == champion:
            rnd, decided, status = "champion", True, labels["champion"]
        elif t in lost:
            rnd, decided = rounds.get(w), True
            status = labels[rnd] if rnd else "Out before the Sweet 16"
        else:
            rnd, decided = None, False
            status = alive_text.get(w, "Still playing")
        teams[t] = {"wins": w, "round": rnd, "status": status, "decided": decided}
    return {"teams": teams, "champion": champion, "games": len(ncaa)}


def compute(L, games_raw, teams, today):
    S = L["settings"]
    tz = ZoneInfo(S.get("timezone", "America/New_York"))
    tie_rule = S.get("tie_rule", "record")
    weeks = L["weeks"]
    week_idx = {w["id"]: i for i, w in enumerate(weeks)}
    house = set(S.get("house_players", []))
    notes = []

    # ---- rosters ----
    roster, order = defaultdict(list), []
    for r in L["draft"]:
        p = r["player"]
        if p not in roster:
            order.append(p)
        t1, t2 = r["team"], (r.get("second_half_team") or "").strip()
        roster[p].append({"pick": r.get("pick", ""), "team1": t1, "team2": t2 or t1,
                          "redraft": bool(t2) and t2 != t1})
    for p in order:
        if len(roster[p]) != 10:
            notes.append(f"{p} has {len(roster[p])} teams in draft.csv (expected 10).")
    for r in L["cup"]:
        for k in ("player1", "player2"):
            if r.get(k) and r[k] not in roster:
                notes.append(f"cup.csv names \"{r[k]}\", who is not in draft.csv.")

    drafted = {x for p in order for row in roster[p] for x in (row["team1"], row["team2"])}

    # ---- team names ----
    data_names = set(teams)
    for g in games_raw:
        data_names.update(x for x in (g["home"], g["away"]) if x)
    our_to_data, name_notes = resolve_team_names(drafted, data_names, L["team_names"])
    notes.extend(name_notes)
    data_to_our = {d: o for o, d in our_to_data.items()}
    teams_set = set(teams)

    # ---- finished games ----
    def week_of(d):
        for w in reversed(weeks):
            if d >= w["start"]:
                return w["id"]
        return None

    games, seen = [], set()
    for g in games_raw:
        gid = g["id"] if g["id"] is not None else (g["start"], g["home"], g["away"])
        if gid in seen:
            continue
        seen.add(gid)
        hp, ap = g["home_pts"], g["away_pts"]
        if hp is None or ap is None or hp == ap or not g["home"] or not g["away"] or not g["start"]:
            continue
        st = (g["status"] or "").lower()
        if st and "final" not in st:
            continue
        home_wins = hp > ap
        wd, ld = (g["home"], g["away"]) if home_wins else (g["away"], g["home"])
        lconf = g["away_conf"] if home_wins else g["home_conf"]
        d = et_date(g["start"], tz)
        if d > today:
            continue  # a game dated after "today" cannot be finished yet (matters with --today)
        games.append({
            "date": d, "week": week_of(d),
            "winner": data_to_our.get(wd, wd), "loser": data_to_our.get(ld, ld),
            "wp": max(hp, ap), "lp": min(hp, ap),
            "loser_d1": (ld in teams_set) or bool(lconf),
            "tournament": g["tournament"], "notes": g["notes"],
        })
    last_game_date = max((g["date"] for g in games), default=None)

    # ---- team records by week and by half ----
    tws = defaultdict(dict)
    for g in games:
        if g["week"] is None:
            continue
        margin = g["wp"] - g["lp"]
        for team, won in ((g["winner"], True), (g["loser"], False)):
            rec = tws[g["week"]].setdefault(team, {"w": 0, "l": 0, "diff": 0, "games": []})
            if won:
                rec["w"] += 1 if g["loser_d1"] else 0
                rec["diff"] += margin
                rec["games"].append({"d": g["date"].isoformat(), "o": g["loser"],
                                     "r": "W" if g["loser_d1"] else "W*", "s": f"{g['wp']}-{g['lp']}"})
            else:
                rec["l"] += 1
                rec["diff"] -= margin
                rec["games"].append({"d": g["date"].isoformat(), "o": g["winner"],
                                     "r": "L", "s": f"{g['lp']}-{g['wp']}"})
    team_half = {1: defaultdict(lambda: [0, 0]), 2: defaultdict(lambda: [0, 0])}
    for w in weeks:
        for team, rec in tws.get(w["id"], {}).items():
            team_half[w["half"]][team][0] += rec["w"]
            team_half[w["half"]][team][1] += rec["l"]

    # ---- NCAA tournament (needed to know when the season is over) ----
    post = weeks[-1] if not weeks[-1]["id"].isdigit() else None
    post_games = [g for g in games if post and g["date"] >= post["start"]]
    ncaa = analyze_ncaa(post_games, S.get("ncaa", {}))
    season_final = bool(S.get("season_final", False)) or ncaa["champion"] is not None

    def status_of(i):
        w = weeks[i]
        if today < w["start"]:
            return "upcoming"
        if i + 1 < len(weeks):
            return "final" if today >= weeks[i + 1]["start"] else "live"
        return "final" if ncaa["champion"] else "live"

    for i, w in enumerate(weeks):
        w["status"] = status_of(i)
    live = [w for w in weeks if w["status"] == "live"]
    if live:
        current = live[0]
    else:
        up = [w for w in weeks if w["status"] == "upcoming"]
        current = up[0] if up else weeks[-1]

    # ---- games still to play (feeds the "Still to play" lists) ----
    skip_status = re.compile(r"cancel|postpon|suspend|forfeit|no contest", re.I)
    up_by_team, seen_up = defaultdict(list), set()
    for g in games_raw:
        if not (g["home"] and g["away"] and g["start"]):
            continue
        if skip_status.search(g["status"] or ""):
            continue
        try:
            d = et_date(g["start"], tz)
        except ValueError:
            continue
        # not finished yet, or dated after "today" (a finished game after --today is "not played yet")
        if d < today or (is_finished(g) and d == today):
            continue
        gid = g["id"] if g["id"] is not None else (g["start"], g["home"], g["away"])
        if gid in seen_up:
            continue
        seen_up.add(gid)
        tm = et_time(g["start"], tz)
        for me, opp, opp_conf in ((g["home"], g["away"], g["away_conf"]), (g["away"], g["home"], g["home_conf"])):
            up_by_team[data_to_our.get(me, me)].append({
                "d": d.isoformat(), "tm": tm, "o": data_to_our.get(opp, opp),
                "d1": (opp in teams_set) or bool(opp_conf), "wk": week_of(d), "_k": str(g["start"])})
    for lst in up_by_team.values():
        lst.sort(key=lambda x: (x["d"], x["_k"]))

    def clean(x, **extra):
        return {k: v for k, v in x.items() if k not in ("_k", "wk")} | extra

    def upcoming_for(p, wid):
        half = weeks[week_idx[wid]]["half"]
        out = []
        for row in roster[p]:
            team = row["team2"] if half == 2 else row["team1"]
            out.extend(clean(x, t=team) | {"_k": x["_k"]} for x in up_by_team.get(team, []) if x["wk"] == wid)
        out.sort(key=lambda x: (x["d"], x["_k"], x["t"]))
        return [{k: v for k, v in x.items() if k != "_k"} for x in out]

    # ---- player x week ----
    pw_cache = {}

    def pweek(p, wid):
        k = (p, wid)
        if k in pw_cache:
            return pw_cache[k]
        half = weeks[week_idx[wid]]["half"]
        slots, W, Lo, D, glist = [], 0, 0, 0, []
        for row in roster[p]:
            team = row["team2"] if half == 2 else row["team1"]
            rec = tws.get(wid, {}).get(team)
            w_, l_, d_ = (rec["w"], rec["l"], rec["diff"]) if rec else (0, 0, 0)
            slots.append(Fraction(w_, w_ + l_) if w_ + l_ else Fraction(0))
            W, Lo, D = W + w_, Lo + l_, D + d_
            if rec:
                glist.extend(dict(x, t=team) for x in rec["games"])
        glist.sort(key=lambda x: (x["d"], x["t"]))
        pw_cache[k] = {"w": W, "l": Lo, "diff": D, "slots": slots, "games": glist}
        return pw_cache[k]

    def prior_week(wid):
        i = week_idx[wid]
        return weeks[i - 1]["id"] if i > 0 else None

    def strength_key(p, wid):
        """Higher is better: win %, wins, prior week win %, point diff, #10 pick, #9 pick ..."""
        r = pweek(p, wid)
        pr = prior_week(wid)
        prior = pweek(p, pr) if pr else None
        prior_pct = frac(prior["w"], prior["l"]) if prior else Fraction(0)
        return [frac(r["w"], r["l"]), r["w"], prior_pct, r["diff"]] + list(reversed(r["slots"]))

    def key_labels(p):
        n = len(roster[p])
        return ["win %", "wins", "prior week win %", "point differential"] + \
               [f"#{k} pick" for k in range(n, 0, -1)]

    # ---- weekly standings and prizes ----
    weekly_prizes = S.get("weekly_prizes", [35, 25, 15, 10])
    weekly_out, weekly_money = [], defaultdict(list)
    for w in weeks:
        entries = []
        for p in order:
            r = pweek(p, w["id"])
            entries.append({"player": p, "w": r["w"], "l": r["l"], "house": p in house})
        ranked = rank_entries(entries, tie_rule)
        prizes = split_prizes(ranked, weekly_prizes) if (w["prize"] and w["status"] != "upcoming") else {}
        rows = []
        for e in ranked:
            r = pweek(e["player"], w["id"])
            ups = upcoming_for(e["player"], w["id"]) if w["status"] == "live" else []
            rows.append({"player": e["player"], "house": e["house"], "label": e["label"], "place": e["place"],
                         "w": e["w"], "l": e["l"], "pct": pct_num(e["w"], e["l"]),
                         "prize": prizes.get(e["player"], 0), "games": r["games"],
                         "up": ups, "left": len(ups)})
            if w["status"] == "final" and prizes.get(e["player"]):
                place_txt = ordinal(e["place"]) + (" (tied)" if e["tied"] else "")
                weekly_money[e["player"]].append({
                    "cat": "Weekly prize", "desc": f"{w['label']} – {place_txt}",
                    "amount": prizes[e["player"]], "auto": True, "kind": "weekly"})
        weekly_out.append({
            "id": w["id"], "label": w["label"], "start": w["start"].isoformat(),
            "end": w["end"].isoformat() if w["end"] else None, "half": w["half"],
            "prize": w["prize"], "status": w["status"], "rows": rows,
            "winners": [{"player": r["player"], "w": r["w"], "l": r["l"], "prize": r["prize"]}
                        for r in rows if r["prize"]],
        })

    # ---- halves and season ----
    def half_player(p, half):
        slots = []
        for idx, row in enumerate(roster[p]):
            team = row["team2"] if half == 2 else row["team1"]
            w_, l_ = team_half[half].get(team, [0, 0])
            slots.append({"team": team, "w": w_, "l": l_, "pick": idx + 1,
                          "redraft": half == 2 and row["redraft"], "dropped": False})
        if slots:
            drop = min(range(len(slots)),
                       key=lambda i: (frac(slots[i]["w"], slots[i]["l"]), -slots[i]["l"], -i))
            slots[drop]["dropped"] = True
        W = sum(s["w"] for s in slots if not s["dropped"])
        Lo = sum(s["l"] for s in slots if not s["dropped"])
        return {"w": W, "l": Lo, "slots": slots}

    hp = {p: {1: half_player(p, 1), 2: half_player(p, 2)} for p in order}
    season_prizes = S.get("season_prizes", [])
    views = {}
    season_would = {}
    for view in ("season", "h1", "h2"):
        entries = []
        for p in order:
            if view == "season":
                w_, l_ = hp[p][1]["w"] + hp[p][2]["w"], hp[p][1]["l"] + hp[p][2]["l"]
            else:
                h = hp[p][1 if view == "h1" else 2]
                w_, l_ = h["w"], h["l"]
            entries.append({"player": p, "w": w_, "l": l_, "house": p in house})
        ranked = rank_entries(entries, tie_rule)
        prizes = split_prizes(ranked, season_prizes) if view == "season" else {}
        if view == "season":
            season_ranked = ranked
            season_would = prizes
        rows = []
        for e in ranked:
            p = e["player"]
            rows.append({
                "player": p, "house": e["house"], "label": e["label"], "place": e["place"],
                "w": e["w"], "l": e["l"], "pct": pct_num(e["w"], e["l"]),
                "h1": [hp[p][1]["w"], hp[p][1]["l"]], "h2": [hp[p][2]["w"], hp[p][2]["l"]],
                "would_win": prizes.get(p, 0),
                "r1": hp[p][1]["slots"], "r2": hp[p][2]["slots"],
            })
        views[view] = rows

    season_money = defaultdict(list)
    if season_final:
        for e in season_ranked:
            amt = season_would.get(e["player"])
            if amt:
                txt = ordinal(e["place"]) + (" (tied)" if e["tied"] else "")
                season_money[e["player"]].append({
                    "cat": "Season standings", "desc": f"Season standings – {txt}",
                    "amount": amt, "auto": True, "kind": "other"})

    # ---- Hebert Cup ----
    cup = play_cup(L, S, roster, order, house, weeks, week_idx, pweek, strength_key, key_labels, notes)
    cup_money = defaultdict(list)
    cp = S.get("cup_prizes", [40, 20, 10, 10])
    if cup["champion"] and cup["champion"] not in house:
        cup_money[cup["champion"]].append({"cat": "Hebert Cup", "desc": "Hebert Cup champion",
                                           "amount": cp[0], "auto": True, "kind": "other"})
    if cup["runner_up"] and cup["runner_up"] not in house:
        cup_money[cup["runner_up"]].append({"cat": "Hebert Cup", "desc": "Hebert Cup runner-up",
                                            "amount": cp[1], "auto": True, "kind": "other"})
    for p in cup["semifinalists"]:
        if p not in house:
            cup_money[p].append({"cat": "Hebert Cup", "desc": "Hebert Cup semifinalist",
                                 "amount": cp[2], "auto": True, "kind": "other"})

    # ---- Guillotine ----
    guil = play_guillotine(L, S, order, house, weeks, week_idx, pweek, strength_key, notes)
    guil_money = defaultdict(list)
    gp = S.get("guillotine", {}).get("prizes", [40, 10, 10, 10])
    if guil["champion"]:
        guil_money[guil["champion"]].append({"cat": "Napoleon Dynamite", "desc": "Guillotine champion",
                                             "amount": gp[0], "auto": True, "kind": "other"})
        for p in guil["runners_up"]:
            guil_money[p].append({"cat": "Napoleon Dynamite", "desc": "Guillotine runner-up",
                                  "amount": gp[1], "auto": True, "kind": "other"})

    # ---- NCAA tournament prizes ----
    ncaa_money = defaultdict(list)
    ncaa_table = pay_ncaa(S.get("ncaa", {}), roster, order, house, ncaa, season_final,
                          season_ranked, ncaa_money)

    # ---- Money tab ----
    manual = defaultdict(list)
    for r in L["payouts"]:
        player, amt = r.get("player", ""), parse_amount(r.get("amount"))
        if not player or amt is None:
            continue
        cat = r.get("category", "")
        credit = cat.lower().startswith("credit")
        if not credit and re.search(r"hebert|napoleon|guillotine|\bcup\b", f"{cat} {r.get('description','')}", re.I):
            notes.append(f"payouts.csv row \"{r.get('description','')}\" for {player} looks like a Hebert Cup or "
                         "guillotine prize. Those are paid automatically now, so this may be a double payment.")
        manual[player].append({"cat": cat, "desc": r.get("description", ""), "amount": amt,
                               "auto": False, "kind": "credit" if credit else "other",
                               "note": r.get("notes", "")})
    for r in L["payouts"]:
        if r.get("player") and r["player"] not in roster:
            notes.append(f"payouts.csv names \"{r['player']}\", who is not in draft.csv.")

    money_rows = []
    for p in order + [x for x in manual if x not in roster]:
        items = (weekly_money[p] + season_money[p] + ncaa_money[p] + cup_money[p]
                 + guil_money[p] + manual[p])
        if p in house and not items:
            continue
        weekly = money(sum(i["amount"] for i in items if i["kind"] == "weekly"))
        other = money(sum(i["amount"] for i in items if i["kind"] == "other"))
        credit = money(sum(i["amount"] for i in items if i["kind"] == "credit"))
        money_rows.append({"player": p, "house": p in house, "weekly": weekly, "other": other,
                           "winnings": money(weekly + other), "credit": credit,
                           "net": money(weekly + other + credit), "items": items})

    # ---- Teams tab ----
    team_rows = []
    for t in sorted(drafted, key=str.lower):
        o1 = [p for p in order if any(r["team1"] == t for r in roster[p])]
        o2 = [p for p in order if any(r["team2"] == t for r in roster[p])]
        owners = [{"player": p, "halves": ("both" if p in o1 and p in o2 else "1" if p in o1 else "2")}
                  for p in order if p in o1 or p in o2]
        nxt = up_by_team.get(t)
        team_rows.append({"team": t, "h1": list(team_half[1].get(t, [0, 0])),
                          "h2": list(team_half[2].get(t, [0, 0])), "owners": owners,
                          "next": clean(nxt[0]) if nxt else None})
        if games and today >= weeks[0]["start"] and t not in team_half[1] and t not in team_half[2]:
            who = ", ".join(sorted({p for p in order for r in roster[p] if t in (r["team1"], r["team2"])}))
            notes.append(f"No games found for {t} (drafted by {who}). Check the spelling in "
                         "league/team_names.csv.")

    # ---- Hall of fame ----
    titles = Counter(r["first"] for r in L["hall"] if r.get("first"))
    hall = {"rows": sorted(L["hall"], key=lambda r: r["season"], reverse=True),
            "multi": [{"name": n, "titles": c,
                       "seasons": [r["season"] for r in L["hall"] if r.get("first") == n]}
                      for n, c in titles.most_common() if c >= 2]}

    return {
        "league": {"name": S.get("league_name", "Pool"), "season": S.get("season", "")},
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "today": today.isoformat(),
        "last_game_date": last_game_date.isoformat() if last_game_date else None,
        "game_count": len(games),
        "players": [{"name": p, "house": p in house} for p in order],
        "weeks": weekly_out, "current_week": current["id"],
        "standings": views, "season_final": season_final,
        "teams": team_rows, "money": money_rows,
        "cup": cup, "guillotine": guil,
        "ncaa": {"champion": ncaa["champion"], "teams": ncaa_table, "games": ncaa["games"]},
        "misc_md": L["misc_md"], "hall": hall, "notes": notes,
    }


# --------------------------------------------------------------------------
# Hebert Cup
# --------------------------------------------------------------------------

def play_cup(L, S, roster, order, house, weeks, week_idx, pweek, strength_key, key_labels, notes):
    cup_weeks = [str(x) for x in S.get("cup_weeks", [])]
    overrides = {(r["week"], r["player"]) for r in L["cup_overrides"] if r.get("week") and r.get("player")}
    entries = [(r.get("player1") or None, r.get("player2") or None) for r in L["cup"]]
    rounds, champion, runner_up, semis = [], None, None, []
    for ri, wk in enumerate(cup_weeks):
        if wk not in week_idx:
            notes.append(f"cup_weeks lists week \"{wk}\", which is not in weeks.csv.")
            break
        wstatus = weeks[week_idx[wk]]["status"]
        matches, winners = [], []
        for a, b in entries:
            m = cup_match(a, b, wk, wstatus, house, pweek, strength_key, key_labels, overrides)
            if m["flag"]:
                notes.append(f"Hebert Cup, Week {wk}: {a} and {b} are still tied after every tiebreaker. "
                             "Add the winner to league/cup_overrides.csv.")
            matches.append(m)
            winners.append(m["winner"] if m["advanced"] else TBD)
        rounds.append({"week": wk, "label": f"Week {wk}", "status": wstatus, "matches": matches})
        # next round: pair winners 1+2, 3+4 ...; an odd one out gets a bye
        entries = []
        for i in range(0, len(winners), 2):
            entries.append((winners[i], winners[i + 1] if i + 1 < len(winners) else None))
        if len(matches) == 1:
            break
    if rounds and len(rounds[-1]["matches"]) != 1:
        notes.append("The Hebert Cup bracket does not reach a single final in the weeks listed in "
                     "cup_weeks. Check cup.csv and cup_weeks in settings.toml.")
    if rounds:
        final = rounds[-1]["matches"][0] if len(rounds[-1]["matches"]) == 1 else None
        if final and final["advanced"] and not final["bye"]:
            champion = final["winner"]
            runner_up = final["a"]["player"] if final["winner"] == final["b"]["player"] else final["b"]["player"]
        if len(rounds) >= 2 and final:
            for m in rounds[-2]["matches"]:
                if m["advanced"] and not m["bye"]:
                    loser = m["a"]["player"] if m["winner"] == m["b"]["player"] else m["b"]["player"]
                    semis.append(loser)
    return {"rounds": rounds, "champion": champion, "runner_up": runner_up, "semifinalists": semis}


def cup_match(a, b, wk, wstatus, house, pweek, strength_key, key_labels, overrides):
    def side(p):
        if p in (None, TBD):
            return {"player": p, "w": None, "l": None, "pct": None}
        r = pweek(p, wk)
        return {"player": p, "w": r["w"], "l": r["l"], "pct": pct_num(r["w"], r["l"])}

    m = {"a": side(a), "b": side(b), "winner": None, "advanced": False, "bye": False,
         "leader": None, "decided_by": None, "flag": False, "status": wstatus}
    if a == TBD or b == TBD:
        m["status"] = "tbd"
        return m
    if a is None and b is None:
        m["status"] = "empty"
        return m
    # byes: blank opponent, or a house entry (which loses every matchup)
    for x, y in ((a, b), (b, a)):
        if y is None or (y in house and x not in house and x is not None):
            m.update(winner=x, advanced=True, bye=True, decided_by="bye", status="bye")
            return m
    if a in house and b in house:
        m.update(winner=a, advanced=True, bye=True, decided_by="bye", status="bye")
        return m
    if wstatus == "upcoming":
        return m
    ov = [p for p in (a, b) if (wk, p) in overrides]
    ka, kb = strength_key(a, wk), strength_key(b, wk)
    labels = key_labels(a)
    played = m["a"]["w"] + m["a"]["l"] + m["b"]["w"] + m["b"]["l"] > 0
    decider = None
    leader = None
    if ka != kb:
        for i, (x, y) in enumerate(zip(ka, kb)):
            if x != y:
                leader = a if x > y else b
                decider = labels[i] if i < len(labels) else "tiebreaker"
                break
    if ov:
        leader, decider = ov[0], "commissioner decision"
    if wstatus == "live":
        if played and leader:
            m["leader"] = leader
            m["decided_by"] = decider if decider != "win %" else None
        return m
    if leader:
        m.update(winner=leader, advanced=True, decided_by=decider)
    else:
        m["flag"] = True
        m["decided_by"] = "tie"
    return m


# --------------------------------------------------------------------------
# Napoleon Dynamite guillotine
# --------------------------------------------------------------------------

def play_guillotine(L, S, order, house, weeks, week_idx, pweek, strength_key, notes):
    G = S.get("guillotine", {})
    out = {"weeks": [], "champion": None, "runners_up": [], "final_four": []}
    if not G:
        return out
    start, final = str(G.get("start_week")), str(G.get("final_week"))
    per = int(G.get("eliminate_per_week", 3))
    if start not in week_idx or final not in week_idx:
        notes.append("settings.toml [guillotine] start_week/final_week are not in weeks.csv.")
        return out
    excluded = set(G.get("exclude", [])) | house
    alive = [p for p in order if p not in excluded]
    forced_all = defaultdict(list)
    for r in L["guillotine_overrides"]:
        if r.get("week") and r.get("player"):
            forced_all[r["week"]].append(r["player"])
    known = True
    for i in range(week_idx[start], week_idx[final] + 1):
        w = weeks[i]
        wid, is_final = w["id"], w["id"] == final
        entry = {"week": wid, "label": w["label"], "status": w["status"], "final": is_final,
                 "rows": [], "eliminated": [], "flag": False}
        if not known or not alive:
            entry["rows"] = None
            out["weeks"].append(entry)
            continue
        forced = [p for p in forced_all.get(wid, []) if p in alive]
        by_key = {p: strength_key(p, wid) for p in alive}
        best_first = sorted(alive, key=lambda p: by_key[p], reverse=True)
        eliminated, flag = [], False
        if w["status"] != "upcoming":
            rest = [p for p in reversed(best_first) if p not in forced]  # worst first
            if is_final:
                # forced players (commissioner decision) are removed from title contention
                contenders = [p for p in best_first if p not in forced]
                if len(contenders) > 1 and by_key[contenders[0]] == by_key[contenders[1]]:
                    flag = True
                eliminated = [p for p in best_first if p != contenders[0]] if contenders else []
            else:
                n = max(per - len(forced), 0)
                if 0 < n < len(rest) and by_key[rest[n - 1]] == by_key[rest[n]]:
                    flag = True
                eliminated = (forced + rest[:n])[:per]
            if flag:
                notes.append(f"Guillotine, {w['label']}: a tie at the cutoff remains after every tiebreaker. "
                             "Add the eliminated player to league/guillotine_overrides.csv.")
        decided = w["status"] == "final" and not flag
        block = set(sorted(alive, key=lambda q: by_key[q])[:per]) if (w["status"] == "live" and not is_final) else set()
        rows = []
        for p in best_first:
            r = pweek(p, wid)
            if p in block:
                state = "block"
            elif decided and p in eliminated:
                state = "out"
            elif decided and is_final and p not in eliminated:
                state = "champion"
            else:
                state = "alive"
            rows.append({"player": p, "w": r["w"], "l": r["l"], "pct": pct_num(r["w"], r["l"]), "state": state})
        entry["rows"], entry["flag"] = rows, flag
        entry["eliminated"] = eliminated if decided else []
        if is_final:
            out["final_four"] = list(alive)
            if decided and eliminated is not None and best_first:
                champ = next(p for p in best_first if p not in eliminated)
                out["champion"] = champ
                out["runners_up"] = [p for p in best_first if p != champ]
        elif decided:
            alive = [p for p in alive if p not in eliminated]
        else:
            known = False
        out["weeks"].append(entry)
    if not out["final_four"] and alive and len(alive) <= 2 * per + 2:
        out["final_four"] = list(alive)
    return out


# --------------------------------------------------------------------------
# NCAA tournament prizes
# --------------------------------------------------------------------------

def pay_ncaa(N, roster, order, house, ncaa, season_final, season_ranked, ncaa_money):
    amounts = {"sweet_16": N.get("sweet_16", 6), "elite_8": N.get("elite_8", 12),
               "final_four": N.get("final_four", 18), "runner_up": N.get("runner_up", 24),
               "champion": N.get("champion", 36)}
    names = {"sweet_16": "Sweet 16 loser", "elite_8": "Elite 8 loser", "final_four": "Final Four loser",
             "runner_up": "Runner-up", "champion": "Champion"}
    min_wins, share = N.get("redraft_min_wins", 4), N.get("redraft_share", 0.5)
    owners = defaultdict(list)  # second-half owners
    for p in order:
        for row in roster[p]:
            owners[row["team2"]].append({"player": p, "redraft": row["redraft"]})
    # last place in the season standings (ties split), house entries excluded
    real = [e for e in season_ranked if not e.get("house")]
    last = [e["player"] for e in real if real and e["place"] == real[-1]["place"]] if real else []
    table = []
    for team, info in ncaa["teams"].items():
        real_owners = [o for o in owners.get(team, []) if o["player"] not in house]
        row = {"team": team, "status": info["status"], "wins": info["wins"], "owners": [],
               "decided": info["decided"], "round": info["round"], "unowned": not real_owners}
        rnd = info["round"]
        if rnd and info["decided"]:
            if real_owners:
                for o in real_owners:
                    amt = amounts[rnd]
                    if o["redraft"]:
                        amt = amt * share if info["wins"] >= min_wins else 0
                    if amt:
                        ncaa_money[o["player"]].append({
                            "cat": "NCAA tournament", "desc": f"NCAA – {team} ({names[rnd]})",
                            "amount": money(amt), "auto": True, "kind": "other"})
                    row["owners"].append({"player": o["player"], "amount": money(amt), "redraft": o["redraft"]})
            elif season_final and last:
                each = money(amounts[rnd] / len(last))
                for p in last:
                    ncaa_money[p].append({
                        "cat": "NCAA tournament", "desc": f"NCAA – {team} unowned ({names[rnd]}), to last place",
                        "amount": each, "auto": True, "kind": "other"})
                    row["owners"].append({"player": p, "amount": each, "redraft": False, "last_place": True})
        else:
            row["owners"] = [{"player": o["player"], "amount": 0, "redraft": o["redraft"]} for o in real_owners]
        if real_owners or (rnd and info["decided"]) or info["wins"] >= 2:
            table.append(row)
    table.sort(key=lambda r: (-r["wins"], r["team"]))
    return table


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def run(args):
    L = load_league(args.league_dir)
    S = L["settings"]
    tz = ZoneInfo(S.get("timezone", "America/New_York"))
    today = dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(tz).date()
    games, teams = load_games_and_teams(args, L["weeks"][0]["start"], today, args.cache_dir,
                                        end=fetch_end(L["weeks"], today))
    data = compute(L, games, teams, today)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"), default=str)
    print(f"Wrote {args.out}: {data['game_count']} finished games, "
          f"last game {data['last_game_date']}, {len(data['notes'])} note(s) for the commissioner.")
    for n in data["notes"]:
        print("  NOTE:", n)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--today", help="pretend today is this date (YYYY-MM-DD), for testing")
    ap.add_argument("--out", default="site/data.json", help="where to write the data file")
    ap.add_argument("--games-file", help="read a saved /games API response instead of downloading")
    ap.add_argument("--teams-file", help="read a saved /teams API response instead of downloading")
    ap.add_argument("--league-dir", default="league")
    ap.add_argument("--cache-dir", default="cache")
    args = ap.parse_args()
    try:
        run(args)
    except BuildError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
