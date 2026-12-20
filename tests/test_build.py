"""Tests for build.py.  Run from the repository folder:

    python -m unittest discover -s tests -v

Three layers:
  1. Section 12 of the spec: the ranking and prize-splitting rules must turn the
     documented records into the documented places and prize money.
  2. Small hand-built leagues that exercise one rule at a time.
  3. A synthetic full season whose results are recomputed independently
     (plain loops, no shared code) and compared with build.py's output.
"""
import contextlib
import csv
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from collections import defaultdict
from unittest import mock
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import build  # noqa: E402
import synthetic  # noqa: E402
import section12_expected as X  # noqa: E402

ET = ZoneInfo("America/New_York")
LEAGUE = os.path.join(ROOT, "league")


# ----------------------------------------------------------------- helpers
def utc(date, hour=19):
    d = dt.date.fromisoformat(date)
    local = dt.datetime(d.year, d.month, d.day, hour, 0, tzinfo=ET)
    return local.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


_gid = [0]


def G(date, winner, loser, wp=70, lp=60, d1=True, hour=19, tourn="", notes=""):
    _gid[0] += 1
    return {"id": _gid[0], "startDate": utc(date, hour), "status": "final",
            "homeTeam": winner, "homePoints": wp, "homeConference": "C",
            "awayTeam": loser, "awayPoints": lp, "awayConference": "C" if d1 else "",
            "tournament": tourn, "gameNotes": notes}


def make_L(players, weeks=None, cup=(), settings=None, payouts=(), cup_over=(), guil_over=(),
           team_names=None):
    """players: {name: [team or (team, second_half_team), ...]}"""
    weeks = weeks or [("1", "2026-11-02", 1, True), ("2", "2026-11-09", 1, True),
                      ("3", "2026-11-16", 1, True), ("Postseason", "2027-03-15", 2, False)]
    wl = [{"id": i, "start": dt.date.fromisoformat(s), "half": h, "prize": p} for i, s, h, p in weeks]
    for i, w in enumerate(wl):
        w["end"] = wl[i + 1]["start"] - dt.timedelta(days=1) if i + 1 < len(wl) else None
        w["label"] = f"Week {w['id']}" if w["id"].isdigit() else w["id"]
    S = {"league_name": "T", "season": "t", "weekly_prizes": [35, 25, 15, 10], "tie_rule": "record",
         "house_players": [], "timezone": "America/New_York", "cup_weeks": [], "cup_prizes": [40, 20, 10, 10],
         "season_prizes": [150, 125, 100], "season_final": False, "guillotine": {},
         "ncaa": {"sweet_16": 6, "elite_8": 12, "final_four": 18, "runner_up": 24, "champion": 36,
                  "redraft_min_wins": 4, "redraft_share": 0.5}}
    S.update(settings or {})
    draft = []
    for p, teams in players.items():
        for i, t in enumerate(teams):
            t1, t2 = (t, "") if isinstance(t, str) else t
            draft.append({"player": p, "pick": str(i + 1), "team": t1, "second_half_team": t2})
    return {"settings": S, "weeks": wl, "draft": draft,
            "cup": [{"player1": a, "player2": b} for a, b in cup],
            "team_names": team_names or {}, "payouts": list(payouts),
            "cup_overrides": [{"week": w, "player": p} for w, p in cup_over],
            "guillotine_overrides": [{"week": w, "player": p} for w, p in guil_over],
            "hall": [], "misc_md": ""}


def read_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def run(L, games, today, teams=()):
    return build.compute(L, [build.norm_api_game(g) for g in games], list(teams), dt.date.fromisoformat(today))


def row(d, week, player):
    w = next(w for w in d["weeks"] if w["id"] == week)
    return next(r for r in w["rows"] if r["player"] == player)


# ------------------------------------------------- 1. section 12 of the spec
class Section12(unittest.TestCase):
    def test_weekly_prize_money_weeks_1_to_6(self):
        for wid, expected in X.WEEKLY_PRIZES.items():
            entries = [{"player": p, "w": w, "l": l, "house": False} for p, w, l, _ in expected]
            entries += [{"player": f"Filler {i}", "w": 10, "l": 10, "house": False} for i in range(20)]
            entries.reverse()  # input order must not matter
            ranked = build.rank_entries(entries, "record")
            got = build.split_prizes(ranked, [35, 25, 15, 10])
            self.assertEqual(got, {p: float(a) for p, _, _, a in expected}, f"week {wid}")
            self.assertEqual([e["player"] for e in ranked[:len(expected)]]
                             if wid not in ("1", "2", "3") else
                             sorted(e["player"] for e in ranked[:len(expected)]),
                             [p for p, *_ in expected] if wid not in ("1", "2", "3")
                             else sorted(p for p, *_ in expected), f"week {wid} order")

    def test_season_standings_places_and_ties(self):
        expected = X.SEASON_STANDINGS
        entries = [{"player": n, "w": w, "l": l, "house": n == "Joker J"} for _, n, w, l in reversed(expected)]
        ranked = build.rank_entries(entries, "record")
        self.assertEqual([(e["label"], e["w"], e["l"]) for e in ranked],
                         [(lab, w, l) for lab, _, w, l in expected])
        by_label = defaultdict(set)
        for e in ranked:
            by_label[e["label"]].add(e["player"])
        for lab, n, *_ in expected:
            self.assertIn(n, by_label[lab])
        self.assertEqual(ranked[-1]["player"], "Joker J")
        self.assertIsNone(ranked[-1]["place"])
        # Sean R (83-27) ranks below Wade O (80-26): win % .7545 vs .7547
        names = [e["player"] for e in ranked]
        self.assertLess(names.index("Wade O"), names.index("Sean R"))

    def test_more_wins_ranks_higher_at_equal_pct(self):
        r = build.rank_entries([{"player": "a", "w": 10, "l": 5, "house": False},
                                {"player": "b", "w": 12, "l": 6, "house": False}], "record")
        self.assertEqual([e["player"] for e in r], ["b", "a"])
        self.assertEqual([e["label"] for e in r], ["1", "2"])  # not tied under "record"
        r = build.rank_entries([{"player": "a", "w": 10, "l": 5, "house": False},
                                {"player": "b", "w": 12, "l": 6, "house": False}], "pct")
        self.assertEqual([e["label"] for e in r], ["1-T", "1-T"])

    def test_tie_money_splits(self):
        mk = lambda recs: build.rank_entries(
            [{"player": p, "w": w, "l": l, "house": False} for p, w, l in recs], "record")
        two_third = mk([("a", 9, 1), ("b", 8, 2), ("c", 7, 3), ("d", 7, 3), ("e", 1, 9)])
        self.assertEqual(build.split_prizes(two_third, [35, 25, 15, 10]),
                         {"a": 35, "b": 25, "c": 12.5, "d": 12.5})
        three_fourth = mk([("a", 9, 1), ("b", 8, 2), ("c", 7, 3), ("d", 6, 4), ("e", 6, 4), ("f", 6, 4)])
        self.assertEqual(build.split_prizes(three_fourth, [35, 25, 15, 10]),
                         {"a": 35, "b": 25, "c": 15, "d": 3.33, "e": 3.33, "f": 3.33})

    def test_nobody_played_nobody_wins(self):
        r = build.rank_entries([{"player": p, "w": 0, "l": 0, "house": False} for p in "abc"], "record")
        self.assertEqual(build.split_prizes(r, [35, 25, 15, 10]), {})

    def test_real_cup_csv_bracket_shape(self):
        d = run_synthetic("2026-12-19")
        sizes = [len(r["matches"]) for r in d["cup"]["rounds"]]
        self.assertEqual(sizes, [16, 8, 4, 2, 1])
        m = d["cup"]["rounds"][0]["matches"][1]
        self.assertEqual((m["a"]["player"], m["b"]["player"], m["winner"], m["bye"]),
                         ("Sean R", "Joker J", "Sean R", True))

    def test_guillotine_starts_31_and_ends_4(self):
        d = run_synthetic("2027-04-10")
        g = d["guillotine"]
        self.assertEqual(len(g["weeks"][0]["rows"]), 31)
        self.assertEqual(len(g["final_four"]), 4)
        self.assertEqual(sum(len(w["eliminated"]) for w in g["weeks"] if not w["final"]), 27)
        self.assertNotIn("Joker J", {r["player"] for w in g["weeks"] for r in (w["rows"] or [])})

    def test_week7_in_progress_marks_bottom_three(self):
        d = run_synthetic("2026-12-19")
        w7 = d["guillotine"]["weeks"][0]
        self.assertEqual(w7["status"], "live")
        self.assertEqual(sum(r["state"] == "block" for r in w7["rows"]), 3)
        self.assertEqual(w7["eliminated"], [])


_syn_cache = {}


def run_synthetic(today, league_dir=LEAGUE, key="base"):
    if "data" not in _syn_cache:
        _syn_cache["data"] = synthetic.generate()
    games, teams, truth = _syn_cache["data"]
    L = build.load_league(league_dir)
    return build.compute(L, [build.norm_api_game(g) for g in games],
                         build.team_names_from_api(teams), dt.date.fromisoformat(today))


# ------------------------------------------------------- 2. one rule at a time
class Rules(unittest.TestCase):
    def test_loss_to_non_d1_counts_win_over_non_d1_does_not(self):
        L = make_L({"P": ["A"], "Q": ["B"]})
        small_beats_b = G("2026-11-04", "Small U", "B")
        small_beats_b["homeConference"] = ""          # winner Small U is not Division I; loser B is
        games = [G("2026-11-03", "A", "Small U", d1=False),   # A beats a non-D1 team: not a win
                 small_beats_b,                                # B loses to a non-D1 team: still a loss
                 G("2026-11-05", "A", "Opp")]                  # A beats a D1 team: a win
        d = run(L, games, "2026-12-01")
        p, q = row(d, "1", "P"), row(d, "1", "Q")
        self.assertEqual((p["w"], p["l"]), (1, 0))
        self.assertEqual((q["w"], q["l"]), (0, 1))
        self.assertEqual([g["r"] for g in p["games"]], ["W*", "W"])

    def test_loser_in_teams_list_counts_even_without_conference(self):
        L = make_L({"P": ["A"]})
        g = G("2026-11-03", "A", "Quiet U", d1=False)
        d = run(L, [g], "2026-12-01", teams=["Quiet U"])
        self.assertEqual(row(d, "1", "P")["w"], 1)

    def test_late_game_counts_on_eastern_calendar_date(self):
        L = make_L({"P": ["A"]})
        g = G("2026-11-08", "A", "Opp", hour=21)  # Sunday 9 p.m. ET = Monday 02:00 UTC
        self.assertTrue(g["startDate"].startswith("2026-11-09T02"))
        d = run(L, [g], "2026-12-01")
        self.assertEqual(row(d, "1", "P")["w"], 1)
        self.assertEqual(row(d, "2", "P")["w"], 0)

    def test_games_before_week_1_ignored_and_unfinished_ignored(self):
        L = make_L({"P": ["A"]})
        early = G("2026-10-30", "A", "Opp")
        live = G("2026-11-03", "A", "Opp") | {"status": "in progress"}
        noscore = G("2026-11-03", "A", "Opp") | {"homePoints": None}
        tie = G("2026-11-03", "A", "Opp", wp=60, lp=60)
        dup = G("2026-11-04", "A", "Opp")
        d = run(L, [early, live, noscore, tie, dup, dup], "2026-12-01")
        self.assertEqual(row(d, "1", "P")["w"], 1)

    def test_snake_case_fields_accepted(self):
        g = {"id": 1, "start_date": utc("2026-11-03"), "status": "final", "home_team": "A", "home_points": 80,
             "home_conference": "C", "away_team": "B", "away_points": 70, "away_conference": "C"}
        d = run(make_L({"P": ["A"]}), [g], "2026-12-01")
        self.assertEqual(row(d, "1", "P")["w"], 1)

    def test_drop_worst_team_more_losses_breaks_equal_pct(self):
        L = make_L({"P": ["A", "B", "C"]})
        games = [G("2026-11-03", "A", f"o{i}") for i in range(3)]
        games += [G("2026-11-03", "B", "x1"), G("2026-11-04", "y1", "B")]          # B 1-1
        games += [G("2026-11-03", "C", f"c{i}") for i in range(2)] + \
                 [G("2026-11-04", f"d{i}", "C") for i in range(2)]                # C 2-2
        d = run(L, games, "2026-12-01")
        s = next(r for r in d["standings"]["h1"] if r["player"] == "P")
        dropped = [x["team"] for x in s["r1"] if x["dropped"]]
        self.assertEqual(dropped, ["C"])
        self.assertEqual((s["w"], s["l"]), (4, 1))

    def test_house_entry_listed_without_place_and_never_wins_money(self):
        L = make_L({"P": ["A"], "H": ["B"], "Q": ["C"]}, settings={"house_players": ["H"]})
        games = [G("2026-11-03", "B", f"o{i}") for i in range(5)] + [G("2026-11-03", "A", "o9")] + \
                [G("2026-11-03", "o8", "C")]
        d = run(L, games, "2026-12-01")
        rows = d["weeks"][0]["rows"]
        self.assertEqual(rows[0]["player"], "H")
        self.assertEqual((rows[0]["label"], rows[0]["prize"]), ("—", 0))
        self.assertEqual([r["label"] for r in rows[1:]], ["1", "2"])
        self.assertEqual(rows[1]["prize"], 35)
        self.assertNotIn("H", [m["player"] for m in d["money"] if m["winnings"]])

    def test_live_week_is_would_win_not_money(self):
        L = make_L({"P": ["A"], "Q": ["B"]})
        games = [G("2026-11-03", "A", "o1"), G("2026-11-03", "o2", "B")]
        live = run(L, games, "2026-11-05")
        self.assertEqual(row(live, "1", "P")["prize"], 35)
        self.assertEqual(next(m for m in live["money"] if m["player"] == "P")["weekly"], 0)
        final = run(L, games, "2026-11-09")
        self.assertEqual(next(m for m in final["money"] if m["player"] == "P")["weekly"], 35)
        self.assertEqual(next(w for w in final["weeks"] if w["id"] == "1")["status"], "final")

    def test_second_half_redraft_replaces_team(self):
        weeks = [("1", "2026-11-02", 1, True), ("2", "2027-01-04", 2, True), ("Postseason", "2027-03-15", 2, False)]
        L = make_L({"P": [("A", "B"), "Z"]}, weeks=weeks)
        games = [G("2026-11-03", "A", "o1"), G("2026-11-03", "B", "o2"), G("2027-01-05", "B", "o3"),
                 G("2027-01-05", "A", "o4"), G("2026-11-04", "o5", "Z"), G("2027-01-06", "o6", "Z")]
        d = run(L, games, "2027-01-20")
        s = d["standings"]["season"][0]
        self.assertEqual((s["h1"], s["h2"]), ([1, 0], [1, 0]))
        self.assertTrue(s["r2"][0]["redraft"] and s["r2"][0]["team"] == "B")

    def test_manual_payouts_credit_and_double_payment_warning(self):
        L = make_L({"P": ["A"]}, payouts=[
            {"category": "Misc prize", "description": "x", "player": "P", "amount": "$16", "notes": ""},
            {"category": "Misc prize", "description": "blank player", "player": "", "amount": "16"},
            {"category": "Misc prize", "description": "blank amount", "player": "P", "amount": ""},
            {"category": "Credit/(Debt)", "description": "Entry fee balance", "player": "P", "amount": "-100"},
            {"category": "Misc prize", "description": "Hebert Cup winner", "player": "P", "amount": "40"}])
        d = run(L, [], "2026-12-01")
        m = d["money"][0]
        self.assertEqual((m["other"], m["credit"], m["winnings"], m["net"]), (56, -100, 56, -44))
        self.assertEqual(len(m["items"]), 3)
        self.assertTrue(any("double payment" in n for n in d["notes"]))
        self.assertFalse(any(i["auto"] for i in m["items"]))

    def test_no_games_found_note(self):
        L = make_L({"P": ["A", "Ghost"]})
        d = run(L, [G("2026-11-03", "A", "o1")], "2026-12-01")
        self.assertTrue(any("No games found for Ghost" in n for n in d["notes"]))

    def test_pct_tie_rule_setting(self):
        L = make_L({"P": ["A"], "Q": ["B"]}, settings={"tie_rule": "pct"})
        games = [G("2026-11-03", "A", f"o{i}") for i in range(2)] + [G("2026-11-03", "B", "x")]
        d = run(L, games, "2026-11-20")
        self.assertEqual([r["label"] for r in d["weeks"][0]["rows"]], ["1-T", "1-T"])


class TeamNames(unittest.TestCase):
    def test_csv_always_wins(self):
        m, notes = build.resolve_team_names({"Iowa St"}, {"Iowa State", "Iowa Hawks"}, {"Iowa St": "Iowa Hawks"})
        self.assertEqual(m["Iowa St"], "Iowa Hawks")

    def test_confident_automatic_matches(self):
        data = {"Oregon State", "Saint Louis", "Connecticut Huskies", "UConn", "Texas A&M", "Miami (OH)", "San José State"}
        m, notes = build.resolve_team_names(
            {"Oregon St", "St Louis", "Connecticut", "Texas A&M", "San Jose St"}, data, {})
        self.assertEqual(m["Oregon St"], "Oregon State")
        self.assertEqual(m["St Louis"], "Saint Louis")
        self.assertEqual(m["Connecticut"], "UConn")      # built-in alias
        self.assertEqual(m["Texas A&M"], "Texas A&M")
        self.assertEqual(m["San Jose St"], "San José State")
        self.assertEqual(notes, [])

    def test_never_guess_morgan_state_is_not_oregon_st(self):
        data = {"Morgan State", "Oregon Ducks", "Orgeon State"}
        m, notes = build.resolve_team_names({"Oregon St"}, data, {})
        self.assertNotIn("Oregon St", m)
        self.assertTrue(any("Possible spelling difference" in n and "Oregon St" in n for n in notes))
        self.assertTrue(any('"Orgeon State"' in n for n in notes))  # closest school named, not assigned

    def test_normalization(self):
        self.assertEqual(build.norm_name("St. John's"), build.norm_name("St John's"))
        self.assertEqual(build.norm_name("Saint Mary's"), "st marys")
        self.assertEqual(build.norm_name("Iowa St"), build.norm_name("Iowa State"))
        self.assertEqual(build.norm_name("Texas A&M"), build.norm_name("Texas A and M"))
        self.assertEqual(build.norm_name("San José State"), build.norm_name("San Jose St"))

    def test_games_use_draft_spelling(self):
        L = make_L({"P": ["Iowa St"]}, team_names={"Iowa St": "Iowa State"})
        d = run(L, [G("2026-11-03", "Iowa State", "Opp")], "2026-12-01")
        self.assertEqual(row(d, "1", "P")["w"], 1)


class Cup(unittest.TestCase):
    def match(self, games, over=(), cup_week="2", today="2026-11-16"):
        L = make_L({"A": ["a1", "a2"], "B": ["b1", "b2"]}, cup=[("A", "B")], settings={"cup_weeks": [cup_week]},
                   cup_over=over)
        d = run(L, games, today)
        return d, d["cup"]["rounds"][0]["matches"][0]

    def week1_equal(self):
        return [G("2026-11-03", "a1", "x1"), G("2026-11-03", "y1", "a2"),
                G("2026-11-03", "b1", "x2"), G("2026-11-03", "y2", "b2")]

    def test_win_pct(self):
        d, m = self.match([G("2026-11-10", "a1", "x"), G("2026-11-10", "a2", "y"),
                           G("2026-11-10", "b1", "z"), G("2026-11-10", "w", "b2")])
        self.assertEqual((m["winner"], m["decided_by"]), ("A", "win %"))
        self.assertEqual((d["cup"]["champion"], d["cup"]["runner_up"]), ("A", "B"))

    def test_wins_at_equal_pct(self):
        _, m = self.match([G("2026-11-10", "a1", "x1"), G("2026-11-10", "a2", "x2"),
                           G("2026-11-10", "y1", "a1"), G("2026-11-10", "y2", "a2"),
                           G("2026-11-10", "b1", "z"), G("2026-11-10", "w", "b2")])
        self.assertEqual((m["winner"], m["decided_by"]), ("A", "wins"))

    def test_prior_week_win_pct(self):
        wk2 = [G("2026-11-10", "a1", "x"), G("2026-11-10", "y", "a2"),
               G("2026-11-10", "b1", "z"), G("2026-11-10", "w", "b2")]
        wk1 = [G("2026-11-03", "a1", "p1"), G("2026-11-03", "a2", "p2"),
               G("2026-11-03", "b1", "p3"), G("2026-11-03", "p4", "b2")]
        _, m = self.match(wk1 + wk2)
        self.assertEqual((m["winner"], m["decided_by"]), ("A", "prior week win %"))

    def test_point_differential_includes_non_d1(self):
        wk2 = [G("2026-11-10", "a1", "x", wp=90, lp=70, d1=False), G("2026-11-10", "y", "a2", wp=65, lp=60),
               G("2026-11-10", "b1", "z", wp=80, lp=70), G("2026-11-10", "w", "b2", wp=65, lp=60)]
        wk2[0]["awayConference"] = ""
        # A: the win over a non-D1 team does not count, so A is 0-1 and B is 1-1; give B the win % edge away:
        wk2 = [G("2026-11-10", "a1", "x", wp=90, lp=70), G("2026-11-10", "y", "a2", wp=65, lp=60),
               G("2026-11-10", "b1", "z", wp=80, lp=70), G("2026-11-10", "w", "b2", wp=65, lp=60)]
        wk1 = self.week1_equal()
        _, m = self.match(wk1 + wk2)
        self.assertEqual((m["winner"], m["decided_by"]), ("A", "point differential"))

    def test_last_pick_win_pct(self):
        wk2 = [G("2026-11-10", "a1", "x", wp=80, lp=70), G("2026-11-10", "y", "a2", wp=80, lp=70),
               G("2026-11-10", "z", "b1", wp=80, lp=70), G("2026-11-10", "b2", "w", wp=80, lp=70)]
        _, m = self.match(self.week1_equal() + wk2)
        self.assertEqual((m["winner"], m["decided_by"]), ("B", "#2 pick"))

    def test_unresolved_tie_flagged_then_commissioner_override(self):
        wk2 = [G("2026-11-10", "a1", "x", wp=80, lp=70), G("2026-11-10", "y", "a2", wp=80, lp=70),
               G("2026-11-10", "b1", "z", wp=80, lp=70), G("2026-11-10", "w", "b2", wp=80, lp=70)]
        d, m = self.match(self.week1_equal() + wk2)
        self.assertTrue(m["flag"])
        self.assertIsNone(m["winner"])
        self.assertTrue(any("cup_overrides.csv" in n for n in d["notes"]))
        d, m = self.match(self.week1_equal() + wk2, over=[("2", "B")])
        self.assertEqual((m["winner"], m["decided_by"], m["flag"]), ("B", "commissioner decision", False))

    def test_live_week_shows_leader_but_does_not_advance(self):
        games = [G("2026-11-10", "a1", "x"), G("2026-11-10", "w", "b1")]
        _, m = self.match(games, today="2026-11-11")
        self.assertEqual((m["leader"], m["winner"], m["advanced"], m["status"]), ("A", None, False, "live"))

    def test_house_opponent_is_automatic_bye_even_before_week_starts(self):
        L = make_L({"A": ["a1"], "H": ["h1"]}, cup=[("A", "H")], settings={"cup_weeks": ["2"], "house_players": ["H"]})
        d = run(L, [], "2026-11-03")
        m = d["cup"]["rounds"][0]["matches"][0]
        self.assertEqual((m["winner"], m["bye"], m["advanced"]), ("A", True, True))

    def test_blank_opponent_bye_and_odd_round_bye_and_money(self):
        players = {n: [f"{n.lower()}1"] for n in "ABCDE"}
        L = make_L(players, weeks=[("1", "2026-11-02", 1, True), ("2", "2026-11-09", 1, True),
                                   ("3", "2026-11-16", 1, True), ("4", "2026-11-23", 1, True),
                                   ("Postseason", "2027-03-15", 2, False)],
                   cup=[("A", "B"), ("C", "D"), ("E", "")], settings={"cup_weeks": ["1", "2", "3"]})
        games = [G("2026-11-03", "a1", "o"), G("2026-11-03", "o", "b1"), G("2026-11-03", "c1", "o"),
                 G("2026-11-03", "o", "d1"), G("2026-11-03", "e1", "o"),
                 G("2026-11-10", "a1", "o"), G("2026-11-10", "o", "c1"), G("2026-11-10", "e1", "o"),
                 G("2026-11-17", "a1", "o"), G("2026-11-17", "o", "e1")]
        d = run(L, games, "2026-12-01")
        r = d["cup"]["rounds"]
        self.assertEqual([len(x["matches"]) for x in r], [3, 2, 1])
        self.assertTrue(r[0]["matches"][2]["bye"])                 # blank opponent
        self.assertTrue(r[1]["matches"][1]["bye"])                 # odd number left: last player gets a bye
        self.assertEqual((d["cup"]["champion"], d["cup"]["runner_up"], d["cup"]["semifinalists"]), ("A", "E", ["C"]))
        total = sum(i["amount"] for m in d["money"] for i in m["items"] if i["cat"] == "Hebert Cup")
        self.assertEqual(total, 40 + 20 + 10)                      # champion, runner-up, one real semifinal loser


class Guillotine(unittest.TestCase):
    SETTINGS = {"guillotine": {"start_week": "2", "final_week": "3", "eliminate_per_week": 2,
                               "exclude": ["H"], "prizes": [40, 10, 10, 10]}, "house_players": ["H"]}

    def league(self, over=()):
        players = {"A": ["a"], "B": ["b"], "C": ["c"], "D": ["d"], "E": ["e"], "H": ["h"]}
        return make_L(players, settings=self.SETTINGS, guil_over=over)

    def wk2(self):
        g = []
        g += [G("2026-11-10", "a", "o1"), G("2026-11-10", "a", "o2")]                              # A 2-0
        g += [G("2026-11-10", "d", "o3"), G("2026-11-10", "d", "o4"), G("2026-11-10", "d", "o5"),
              G("2026-11-10", "o6", "d")]                                                          # D 3-1
        g += [G("2026-11-10", "b", "o7"), G("2026-11-10", "o8", "b")]                              # B 1-1
        g += [G("2026-11-10", "c", "o9"), G("2026-11-10", "c", "o10"),
              G("2026-11-10", "o11", "c"), G("2026-11-10", "o12", "c")]                            # C 2-2
        g += [G("2026-11-10", "o13", "e"), G("2026-11-10", "o14", "e")]                            # E 0-2
        g += [G("2026-11-10", "h", f"q{i}") for i in range(4)]                                     # house
        return g

    def wk3(self):
        return [G("2026-11-17", "c", "p1"), G("2026-11-17", "c", "p2"),
                G("2026-11-17", "a", "p3"), G("2026-11-17", "p4", "a"),
                G("2026-11-17", "d", "p5"), G("2026-11-17", "p6", "d"),
                G("2026-11-17", "b", "p7"), G("2026-11-17", "e", "p8")]

    def test_elimination_order_champion_and_money(self):
        d = run(self.league(), self.wk2() + self.wk3(), "2026-12-01") if False else None
        weeks = [("1", "2026-11-02", 1, True), ("2", "2026-11-09", 1, True), ("3", "2026-11-16", 1, True),
                 ("4", "2026-11-23", 1, True), ("Postseason", "2027-03-15", 2, False)]
        L = self.league()
        L["weeks"] = make_L({}, weeks=weeks)["weeks"]
        d = run(L, self.wk2() + self.wk3(), "2026-11-25")
        g = d["guillotine"]
        self.assertEqual(g["weeks"][0]["eliminated"], ["E", "B"])   # E 0-2; B 1-1 worse than C 2-2 (fewer wins)
        self.assertEqual({r["player"] for r in g["weeks"][1]["rows"]}, {"A", "C", "D"})
        self.assertEqual(g["champion"], "C")
        self.assertEqual(sorted(g["runners_up"]), ["A", "D"])
        got = {m["player"]: m["other"] for m in d["money"] if m["other"]}
        self.assertEqual(got, {"C": 40, "A": 10, "D": 10})
        self.assertNotIn("H", [r["player"] for w in g["weeks"] for r in w["rows"] or []])

    def test_live_week_marks_block_and_does_not_eliminate(self):
        d = run(self.league(), self.wk2(), "2026-11-11")
        w = d["guillotine"]["weeks"][0]
        self.assertEqual(w["status"], "live")
        self.assertEqual({r["player"] for r in w["rows"] if r["state"] == "block"}, {"E", "B"})
        self.assertEqual(w["eliminated"], [])
        self.assertIsNone(d["guillotine"]["weeks"][1]["rows"])
        self.assertIsNone(d["guillotine"]["champion"])

    def test_cutoff_tie_flagged_and_settled_by_override(self):
        games = [G("2026-11-10", "a", "o1"), G("2026-11-10", "b", "o2"),
                 G("2026-11-10", "o3", "c"), G("2026-11-10", "o4", "d"), G("2026-11-10", "o5", "e")]
        d = run(self.league(), games, "2026-11-16")
        w = d["guillotine"]["weeks"][0]
        self.assertTrue(w["flag"])
        self.assertTrue(any("guillotine_overrides.csv" in n for n in d["notes"]))
        self.assertIsNone(d["guillotine"]["weeks"][1]["rows"])           # waits for the commissioner
        d = run(self.league(over=[("2", "D"), ("2", "C")]), games, "2026-11-16")
        w = d["guillotine"]["weeks"][0]
        self.assertFalse(w["flag"])
        self.assertEqual(sorted(w["eliminated"]), ["C", "D"])
        self.assertEqual({r["player"] for r in d["guillotine"]["weeks"][1]["rows"]}, {"A", "B", "E"})


def mini_bracket(first, label_only_first=False, first_four=True):
    """8 first-round games feeding a connected bracket; `first` wins 3 games and loses in the Elite 8."""
    T = "NCAA Tournament"
    lab = lambda i: T if (not label_only_first or i == 0) else ""
    g = []
    n = [0]

    def add(date, w, l, labeled_first=False):
        g.append(G(date, w, l, tourn=lab(n[0])))
        n[0] += 1

    if first_four:
        g.append(G("2027-03-16", first, "ff_loser", tourn=T, notes="First Four"))
    r = [first] + [f"r{i}" for i in range(1, 8)]
    for i in range(8):
        add("2027-03-18", r[i], f"s{i}")
    for i in range(0, 8, 2):
        add("2027-03-20", r[i], r[i + 1])
    add("2027-03-25", r[0], r[2])
    add("2027-03-25", r[4], r[6])
    add("2027-03-27", r[4], r[0])          # `first` loses in the Elite 8
    return g


class NCAA(unittest.TestCase):
    def test_first_four_not_counted_and_rounds(self):
        L = make_L({"P": ["T1", "T2", "T3"], "Q": ["T4"]})
        d = run(L, mini_bracket("T1"), "2027-04-01")
        t = {x["team"]: x for x in d["ncaa"]["teams"]}
        self.assertEqual(t["T1"]["wins"], 3)               # First Four win excluded: R64, R32, S16 = 3 wins
        self.assertEqual(t["T1"]["status"], "Elite 8 loser")
        self.assertEqual(next(m for m in d["money"] if m["player"] == "P")["other"], 12)
        self.assertEqual(d["ncaa"]["games"], 1 + 8 + 4 + 2 + 1)

    def test_without_first_four_the_same_team_gets_the_same_round(self):
        L = make_L({"P": ["T1"]})
        d = run(L, mini_bracket("T1", first_four=False), "2027-04-01")
        self.assertEqual({x["team"]: x["wins"] for x in d["ncaa"]["teams"]}["T1"], 3)

    def test_one_labeled_game_makes_every_connected_postseason_game_ncaa(self):
        L = make_L({"P": ["T1"]})
        g = mini_bracket("T1", label_only_first=True)
        g += [G("2027-03-25", "n1", "n2", tourn="NIT"), G("2027-03-27", "n3", "n1", tourn="NIT")]
        d = run(L, g, "2027-04-01")
        names = {x["team"] for x in d["ncaa"]["teams"]}
        self.assertEqual(d["ncaa"]["games"], 16)
        self.assertIn("T1", names)
        self.assertFalse({"n1", "n2", "n3"} & names)       # NIT games are not NCAA games

    def test_redraft_team_pays_only_from_final_four_at_half(self):
        L = make_L({"P": [("old", "R3"), "keeps"], "Q": ["R3", "R4"]}, settings={"season_prizes": []})
        T = "NCAA Tournament"
        g = [G("2027-03-18", f"f{i}", f"g{i}", tourn=T) for i in range(6)]
        g += [G("2027-03-18", "R3", "g6", tourn=T), G("2027-03-18", "R4", "g7", tourn=T)]
        g += [G("2027-03-20", "R3", "h1", tourn=T), G("2027-03-20", "R4", "h2", tourn=T),
              G("2027-03-25", "R3", "h3", tourn=T), G("2027-03-25", "R4", "h4", tourn=T),
              G("2027-03-27", "z1", "R4", tourn=T), G("2027-03-27", "R3", "h5", tourn=T),
              G("2027-04-03", "R3", "h6", tourn=T), G("2027-04-05", "z2", "R3", tourn=T)]
        d = run(L, g, "2027-04-10")
        pay = {m["player"]: m["other"] for m in d["money"]}
        # R3: 5 wins then a loss = runner-up $24. R4: 3 wins then a loss = Elite 8 loser $12.
        self.assertEqual(pay["Q"], 24 + 12)    # owns both all year
        self.assertEqual(pay["P"], 12)         # added R3 at the redraft: half of $24

    def test_redraft_team_that_stops_before_final_four_pays_nothing(self):
        L = make_L({"P": [("old", "R4")], "Q": ["R4"]}, settings={"season_prizes": []})
        T = "NCAA Tournament"
        g = [G("2027-03-18", f"f{i}", f"g{i}", tourn=T) for i in range(7)] + [G("2027-03-18", "R4", "g7", tourn=T)]
        g += [G("2027-03-20", "R4", "h2", tourn=T), G("2027-03-25", "R4", "h4", tourn=T),
              G("2027-03-27", "z1", "R4", tourn=T)]
        d = run(L, g, "2027-04-10")
        pay = {m["player"]: m["other"] for m in d["money"]}
        self.assertEqual((pay["Q"], pay["P"]), (12, 0))

    def test_unowned_sweet_16_pays_last_place_once_final(self):
        L = make_L({"P": ["T1", "Pz"], "Q": ["T2", "Qz"]}, settings={"season_prizes": []})
        T = "NCAA Tournament"
        # each player's worst team (Pz, Qz) is dropped, so P stands 1-0 and Q 0-1: Q is last
        g = [G("2026-11-03", "T1", "o1"), G("2026-11-03", "o2", "T2"),
             G("2026-11-03", "o3", "Pz"), G("2026-11-03", "o4", "Qz")]
        g += [G("2027-03-18", f"f{i}", f"g{i}", tourn=T) for i in range(7)] + [G("2027-03-18", "U", "g7", tourn=T)]
        g += [G("2027-03-20", "U", "x", tourn=T), G("2027-03-25", "U", "y", tourn=T), G("2027-03-27", "z", "U", tourn=T)]
        not_final = run(L, g, "2027-04-01")
        self.assertEqual(sum(m["other"] for m in not_final["money"]), 0)
        L["settings"]["season_final"] = True
        final = run(L, g, "2027-04-01")
        got = {m["player"]: m["other"] for m in final["money"]}
        self.assertEqual(got, {"P": 0, "Q": 12})      # U lost in the Elite 8: $12 to last place (Q)

    def test_house_owned_team_counts_as_unowned(self):
        L = make_L({"H": ["T9"], "P": ["T1"]}, settings={"season_prizes": [], "house_players": ["H"], "season_final": True})
        d = run(L, mini_bracket("T9", first_four=False) + [G("2026-11-03", "T1", "o1")], "2027-04-01")
        got = {m["player"]: m["other"] for m in d["money"]}
        self.assertEqual(got.get("H", 0), 0)
        # T9 (Elite 8 loser, $12) plus two other unowned Sweet 16 losers ($6 each) all go to last place
        self.assertEqual(got["P"], 12 + 6 + 6)


# ------------------------------------------------------ plumbing: API and cache
class Plumbing(unittest.TestCase):
    def test_plain_english_errors(self):
        def boom(code):
            def f(*a, **k):
                raise urllib.error.HTTPError("u", code, "msg", {}, None)
            return f
        with mock.patch("urllib.request.urlopen", boom(401)):
            with self.assertRaisesRegex(build.BuildError, "rejected the API key.*CBBD_API_KEY"):
                build.http_get_json("/games", {}, "k")
        with mock.patch("urllib.request.urlopen", boom(429)):
            with self.assertRaisesRegex(build.BuildError, "monthly request limit"):
                build.http_get_json("/games", {}, "k")
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")), \
                mock.patch("time.sleep"):
            with self.assertRaisesRegex(build.BuildError, "Could not reach CollegeBasketballData.com"):
                build.http_get_json("/games", {}, "k")

    def test_missing_key_message_and_exit_code(self):
        env = {k: v for k, v in os.environ.items() if k != "CBBD_API_KEY"}
        r = subprocess.run([sys.executable, os.path.join(ROOT, "build.py"), "--out", "/tmp/x/data.json",
                            "--cache-dir", tempfile.mkdtemp()], capture_output=True, text=True, env=env, cwd=ROOT)
        self.assertEqual(r.returncode, 1)
        self.assertIn("CBBD_API_KEY", r.stderr)

    def test_cache_range_merge_dedupe_and_new_season(self):
        calls = []
        first = [{"id": 1, "startDate": "2026-11-03T00:00:00Z", "status": "final", "homeTeam": "A",
                  "homePoints": 70, "awayTeam": "B", "awayPoints": 60}]
        second = [dict(first[0], homePoints=71),
                  {"id": 2, "startDate": "2026-11-20T01:00:00Z", "status": "final", "homeTeam": "C",
                   "homePoints": 70, "awayTeam": "D", "awayPoints": 60}]
        teams = [{"school": "A", "conference": "X"}, {"school": "Indep", "conference": None}]

        def fake(path, params, key):
            calls.append((path, params))
            if path == "/teams":
                return teams
            return first if len(calls) == 1 else second

        cache = tempfile.mkdtemp()
        args = mock.Mock(games_file=None, teams_file=None)
        with mock.patch.dict(os.environ, {"CBBD_API_KEY": "k"}), mock.patch.object(build, "http_get_json", fake):
            season = dt.date(2026, 11, 1)
            g, t = build.load_games_and_teams(args, season, dt.date(2026, 11, 5), cache)
            self.assertEqual(calls[0][1], {"startDateRange": "2026-10-31", "endDateRange": "2026-11-07"})
            self.assertEqual(t, ["A"])
            g, t = build.load_games_and_teams(args, season, dt.date(2026, 11, 9), cache)
            self.assertEqual(calls[2][1], {"startDateRange": "2026-10-31", "endDateRange": "2026-11-11"})  # last cached Nov 3 - 3d
            self.assertEqual(sorted(x["id"] for x in g), [1, 2])
            self.assertEqual(next(x for x in g if x["id"] == 1)["home_pts"], 71)       # merged by id
            self.assertEqual(len([c for c in calls if c[0] == "/teams"]), 1)           # teams cached for a week
            g, t = build.load_games_and_teams(args, dt.date(2027, 11, 1), dt.date(2027, 11, 3), cache)
            self.assertEqual([c for c in calls if c[0] == "/games"][-1][1]["startDateRange"], "2027-10-31")             # new season: fresh start
            with open(os.path.join(cache, "games.json")) as f:
                self.assertEqual(len(json.load(f)["games"]), 2)


# ------------------------------------- 3. synthetic season vs independent reference
def reference(league_dir, games, teams, today):
    """Plain-loop recomputation of weekly records, halves and prize money."""
    rd = lambda n: read_rows(os.path.join(league_dir, n))
    tn = {r["our_name"]: r["data_name"] for r in rd("team_names.csv")}
    our_of = {v: k for k, v in tn.items()}
    weeks = [(r["week"], dt.date.fromisoformat(r["start_date"]), int(r["half"])) for r in rd("weeks.csv")]
    roster = defaultdict(list)
    for r in rd("draft.csv"):
        roster[r["player"]].append((r["team"], r["second_half_team"] or r["team"]))
    d1 = set(teams)
    rec = defaultdict(lambda: [0, 0])            # (week, team) -> w, l
    for g in games:
        day = dt.datetime.fromisoformat(g["startDate"].replace("Z", "+00:00")).astimezone(ET).date()
        if day > dt.date.fromisoformat(today):
            continue
        wk = None
        for wid, start, _ in weeks:
            if day >= start:
                wk = wid
        if wk is None:
            continue
        hw = g["homePoints"] > g["awayPoints"]
        win, lose = (g["homeTeam"], g["awayTeam"]) if hw else (g["awayTeam"], g["homeTeam"])
        lconf = g["awayConference"] if hw else g["homeConference"]
        if lose in d1 or lconf:
            rec[(wk, our_of.get(win, win))][0] += 1
        rec[(wk, our_of.get(lose, lose))][1] += 1
    half_of = {wid: h for wid, _, h in weeks}
    out = {"week": {}, "half": {1: {}, 2: {}}}
    for wid, _, h in weeks:
        for p, rows in roster.items():
            ts = [(a if h == 1 else b) for a, b in rows]
            out["week"][(wid, p)] = (sum(rec[(wid, t)][0] for t in ts), sum(rec[(wid, t)][1] for t in ts))
    for h in (1, 2):
        for p, rows in roster.items():
            recs = []
            for a, b in rows:
                t = a if h == 1 else b
                w = sum(rec[(wid, t)][0] for wid, _, hh in weeks if hh == h)
                l = sum(rec[(wid, t)][1] for wid, _, hh in weeks if hh == h)
                recs.append((w, l))
            worst = None
            for i, (w, l) in enumerate(recs):
                pct = w / (w + l) if w + l else 0
                key = (pct, -l, -i)
                if worst is None or key < worst[0]:
                    worst = (key, i)
            keep = [r for i, r in enumerate(recs) if i != worst[1]]
            out["half"][h][p] = (sum(r[0] for r in keep), sum(r[1] for r in keep))
    return out, roster, our_of, rec


def ref_prizes(recs, prizes):
    recs = sorted(recs, key=lambda r: (-(r[1] / (r[1] + r[2]) if r[1] + r[2] else -1), -r[1]))
    out, i = {}, 0
    while i < len(recs):
        j = i
        while j + 1 < len(recs) and recs[j + 1][1:] == recs[i][1:]:
            j += 1
        tot = sum(prizes[k] for k in range(i, j + 1) if k < len(prizes))
        for r in recs[i:j + 1]:
            if r[1] + r[2] > 0 and tot:
                out[r[0]] = round(tot / (j - i + 1), 2)
        i = j + 1
    return out


class SyntheticSeason(unittest.TestCase):
    TODAY = "2027-04-10"

    @classmethod
    def setUpClass(cls):
        cls.games, cls.teams, cls.truth = synthetic.generate()
        cls.d1 = build.team_names_from_api(cls.teams)

    def build(self, league_dir=LEAGUE, today=None):
        L = build.load_league(league_dir)
        return build.compute(L, [build.norm_api_game(g) for g in self.games], self.d1,
                             dt.date.fromisoformat(today or self.TODAY))

    def test_weekly_and_half_records_match_independent_recount(self):
        for today in ("2026-12-19", self.TODAY):
            d = self.build(today=today)
            ref, roster, _, _ = reference(LEAGUE, self.games, self.d1, today)
            houses = {"Joker J"}
            for w in d["weeks"]:
                got = {r["player"]: (r["w"], r["l"]) for r in w["rows"]}
                for p in roster:
                    self.assertEqual(got[p], ref["week"][(w["id"], p)], f"{today} week {w['id']} {p}")
                if w["prize"] and w["status"] != "upcoming":
                    want = ref_prizes([(p, *ref["week"][(w["id"], p)]) for p in roster if p not in houses],
                                      [35, 25, 15, 10])
                    self.assertEqual({r["player"]: r["prize"] for r in w["rows"] if r["prize"]}, want,
                                     f"{today} week {w['id']} prizes")
            for view, h in (("h1", 1), ("h2", 2)):
                for r in d["standings"][view]:
                    self.assertEqual((r["w"], r["l"]), ref["half"][h][r["player"]], f"{today} {view} {r['player']}")
            for r in d["standings"]["season"]:
                a, b = ref["half"][1][r["player"]], ref["half"][2][r["player"]]
                self.assertEqual((r["w"], r["l"]), (a[0] + b[0], a[1] + b[1]))

    def test_season_prizes_and_ordering(self):
        d = self.build()
        rows = [r for r in d["standings"]["season"] if not r["house"]]
        keys = [(-r["w"] / (r["w"] + r["l"]), -r["w"]) for r in rows]
        self.assertEqual(keys, sorted(keys))
        want = ref_prizes([(r["player"], r["w"], r["l"]) for r in rows], [150, 125, 100, 80, 70, 60, 50, 40, 30, 20])
        self.assertEqual({r["player"]: r["would_win"] for r in rows if r["would_win"]}, want)
        self.assertTrue(d["season_final"])
        paid = {m["player"]: sum(i["amount"] for i in m["items"] if i["cat"] == "Season standings") for m in d["money"]}
        self.assertEqual({p: a for p, a in paid.items() if a}, want)
        before = self.build(today="2026-12-19")
        self.assertFalse(before["season_final"])
        self.assertTrue(all(i["cat"] != "Season standings" for m in before["money"] for i in m["items"]))
        self.assertTrue(any(r["would_win"] for r in before["standings"]["season"]))     # "Would win" all season

    def check_ncaa(self, d, league_dir):
        t = self.truth
        rd = lambda n: read_rows(os.path.join(league_dir, n))
        tn = {r["our_name"]: r["data_name"] for r in rd("team_names.csv")}
        our_of = {v: k for k, v in tn.items()}
        owners = defaultdict(list)
        for r in rd("draft.csv"):
            second = r["second_half_team"]
            owners[second or r["team"]].append((r["player"], bool(second) and second != r["team"]))
        house = {"Joker J"}
        amt = {2: 6, 3: 12, 4: 18, 5: 24}
        std = {r["player"]: (r["w"], r["l"]) for r in d["standings"]["season"] if not r["house"]}
        worst = min(std.values(), key=lambda x: (x[0] / (x[0] + x[1]), x[0]))
        last = [p for p, v in std.items() if v == worst]
        expect = defaultdict(float)
        paying = 0
        for team, w in t["wins"].items():
            lost = team in t["lost"]
            if team == t["champion"]:
                a = 36
            elif lost and w >= 2:
                a = amt[w]
            else:
                continue
            os_ = [(p, rf) for p, rf in owners.get(our_of.get(team, team), []) if p not in house]
            if os_:
                for p, redraft in os_:
                    expect[p] += (a * 0.5 if w >= 4 else 0) if redraft else a
            else:
                for p in last:
                    expect[p] += round(a / len(last), 2)
        got = {m["player"]: round(sum(i["amount"] for i in m["items"] if i["cat"] == "NCAA tournament"), 2)
               for m in d["money"]}
        self.assertEqual({p: round(v, 2) for p, v in expect.items() if v}, {p: v for p, v in got.items() if v})
        self.assertEqual(d["ncaa"]["champion"], our_of.get(t["champion"], t["champion"]))
        return sum(expect.values())

    def test_ncaa_detection_first_four_and_payouts_match_known_bracket(self):
        d = self.build()
        total = self.check_ncaa(d, LEAGUE)
        self.assertGreater(total, 0)
        teams = {x["team"]: x for x in d["ncaa"]["teams"]}
        # First Four losers never get a win or a payout; every first-round loser has 0 wins
        for ff in self.truth["ff_losers"]:
            if ff in teams:
                self.assertEqual(teams[ff]["wins"], 0)
        # only labeled-by-connection NCAA games are used: NIT teams are not in the NCAA table
        self.assertEqual(d["ncaa"]["games"], 67)
        self.assertTrue(all(x["status"] for x in d["ncaa"]["teams"]))

    def test_redraft_picks_follow_rules_end_to_end(self):
        tmp = tempfile.mkdtemp()
        shutil.copytree(LEAGUE, os.path.join(tmp, "league"))
        ld = os.path.join(tmp, "league")
        tn = {r["our_name"]: r["data_name"] for r in read_rows(os.path.join(ld, "team_names.csv"))}
        our_of = {v: k for k, v in tn.items()}
        champ = our_of.get(self.truth["champion"], self.truth["champion"])
        e8 = next(t for t, w in self.truth["wins"].items() if w == 3 and t in self.truth["lost"])
        rows = read_rows(os.path.join(ld, "draft.csv"))
        k = 0
        for r in rows:
            if r["player"] == "Adam R" and r["pick"] == "13":
                r["second_half_team"] = champ
            if r["player"] == "Adam R" and r["pick"] == "19":
                r["second_half_team"] = our_of.get(e8, e8)
        with open(os.path.join(ld, "draft.csv"), "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["player", "pick", "team", "second_half_team"])
            w.writeheader()
            w.writerows(rows)
        d = self.build(ld)
        self.check_ncaa(d, ld)
        adam = next(m for m in d["money"] if m["player"] == "Adam R")
        descr = [(i["desc"], i["amount"]) for i in adam["items"] if i["cat"] == "NCAA tournament"]
        self.assertIn((f"NCAA – {champ} (Champion)", 18.0), descr)               # half of $36
        self.assertFalse(any(our_of.get(e8, e8) in x[0] for x in descr))         # Elite 8 redraft add: $0
        s = next(r for r in d["standings"]["season"] if r["player"] == "Adam R")
        self.assertEqual([x["redraft"] for x in s["r2"]].count(True), 2)

    def test_guillotine_full_run(self):
        d = self.build()
        g = d["guillotine"]
        elim = [p for w in g["weeks"] if not w["final"] for p in w["eliminated"]]
        self.assertEqual(len(elim), 27)
        self.assertEqual(len(set(elim)), 27)
        self.assertEqual(len(g["final_four"]), 4)
        self.assertFalse(set(elim) & set(g["final_four"]))
        self.assertEqual(set(g["runners_up"]) | {g["champion"]}, set(g["final_four"]))
        for w in g["weeks"][:-1]:
            out = [r for r in w["rows"] if r["player"] in w["eliminated"]]
            safe = [r for r in w["rows"] if r["player"] not in w["eliminated"]]
            worst_safe = min((r["pct"], r["w"]) for r in safe)
            self.assertTrue(all((r["pct"], r["w"]) <= worst_safe for r in out), w["label"])
        final = g["weeks"][-1]
        self.assertEqual(final["rows"][0]["player"], g["champion"])
        got = {m["player"]: m["other"] for m in d["money"]}
        for p in g["runners_up"]:
            self.assertGreaterEqual(got[p], 10)
        self.assertGreaterEqual(got[g["champion"]], 40)

    def test_cup_full_run_and_money(self):
        d = self.build()
        c = d["cup"]
        self.assertIsNotNone(c["champion"])
        self.assertEqual(len(c["semifinalists"]), 2)
        self.assertEqual(len({c["champion"], c["runner_up"], *c["semifinalists"]}), 4)
        for r in c["rounds"]:
            for m in r["matches"]:
                self.assertFalse(m["flag"])
                if not m["bye"]:
                    sides = {m["a"]["player"], m["b"]["player"]}
                    self.assertIn(m["winner"], sides)
                    self.assertNotEqual(m["a"]["pct"] is not None and m["b"]["pct"] is not None and
                                        (m["a"]["pct"] > m["b"]["pct"]) != (m["winner"] == m["a"]["player"]) and
                                        m["a"]["pct"] != m["b"]["pct"], True, "higher win % must win")
        total = sum(i["amount"] for m in d["money"] for i in m["items"] if i["cat"] == "Hebert Cup")
        self.assertEqual(total, 80)

    def test_money_totals_are_consistent(self):
        d = self.build()
        for m in d["money"]:
            self.assertAlmostEqual(m["winnings"], m["weekly"] + m["other"], places=2)
            self.assertAlmostEqual(m["net"], m["winnings"] + m["credit"], places=2)
            self.assertAlmostEqual(m["weekly"], sum(i["amount"] for i in m["items"] if i["kind"] == "weekly"), places=2)
            self.assertTrue(all(i["auto"] for i in m["items"] if i["kind"] in ("weekly",)))
        self.assertEqual(next(m for m in d["money"] if m["player"] == "Adam R")["credit"], -100)
        self.assertEqual(next(m for m in d["money"] if m["player"] == "Bryan C")["credit"], 0)  # blank amount ignored
        self.assertEqual([m["player"] for m in d["money"] if m["player"] == "Joker J"], [])

    def test_week_status_current_week_and_dates(self):
        d = self.build(today="2026-12-19")
        st = {w["id"]: w["status"] for w in d["weeks"]}
        self.assertEqual([st[str(i)] for i in range(1, 9)], ["final"] * 6 + ["live", "upcoming"])
        self.assertEqual(d["current_week"], "7")
        self.assertEqual(next(w for w in d["weeks"] if w["id"] == "6")["end"], "2026-12-16")
        self.assertEqual(d["weeks"][-1]["id"], "Postseason")
        self.assertEqual(self.build(today="2026-10-20")["current_week"], "1")
        self.assertEqual(self.build()["weeks"][-1]["status"], "final")

    def test_output_is_json_serialisable_and_deterministic(self):
        a, b = self.build(), self.build()
        a["generated"] = b["generated"] = ""
        self.assertEqual(json.dumps(a, default=str), json.dumps(b, default=str))


class CommandLine(unittest.TestCase):
    def test_build_py_with_saved_responses_writes_data_json(self):
        tmp = tempfile.mkdtemp()
        games, teams, _ = synthetic.generate()
        with open(os.path.join(tmp, "g.json"), "w") as f:
            json.dump(games, f)
        with open(os.path.join(tmp, "t.json"), "w") as f:
            json.dump(teams, f)
        out = os.path.join(tmp, "o", "data.json")
        r = subprocess.run([sys.executable, os.path.join(ROOT, "build.py"), "--games-file", os.path.join(tmp, "g.json"),
                            "--teams-file", os.path.join(tmp, "t.json"), "--today", "2026-12-19", "--out", out],
                           capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out, encoding="utf-8") as f:
            d = json.load(f)
        self.assertEqual(d["league"], {"name": "CHP", "season": "2026–27"})
        self.assertEqual(d["current_week"], "7")


# ------------------------------------------------------- games still to play
def S(date, home, away, hour=19, status="scheduled", **kw):
    """A game that has not been played yet (no scores)."""
    _gid[0] += 1
    g = {"id": _gid[0], "startDate": utc(date, hour), "status": status, "homeTeam": home, "homePoints": None,
         "homeConference": "C", "awayTeam": away, "awayPoints": None, "awayConference": "C",
         "tournament": "", "gameNotes": ""}
    g.update(kw)
    return g


class StillToPlay(unittest.TestCase):
    def league(self):
        return make_L({"P": ["A", "Z"], "Q": ["B"], "H": ["Hteam"]}, settings={"house_players": ["H"]})

    def up(self, d, player, week="1"):
        return row(d, week, player)["up"]

    def test_scheduled_games_listed_in_date_time_order_with_eastern_times(self):
        games = [S("2026-11-06", "A", "o1", hour=21) | {"startDate": utc("2026-11-06", 21) .replace("00:00.000Z", "30:00.000Z")},
                 S("2026-11-05", "o2", "Z", hour=12), S("2026-11-05", "o3", "A", hour=19)]
        d = run(self.league(), games, "2026-11-04")
        ups = self.up(d, "P")
        self.assertEqual([(g["d"], g["tm"], g["t"], g["o"]) for g in ups],
                         [("2026-11-05", "12:00 PM", "Z", "o2"), ("2026-11-05", "7:00 PM", "A", "o3"),
                          ("2026-11-06", "9:30 PM", "A", "o1")])
        self.assertEqual(row(d, "1", "P")["left"], 3)
        self.assertEqual(row(d, "1", "Q")["left"], 0)

    def test_only_unplayed_playable_games_in_the_live_week(self):
        games = [S("2026-11-05", "A", "ok"),
                 S("2026-11-05", "A", "cancelled", status="canceled"),
                 S("2026-11-05", "A", "postponed", status="Postponed"),
                 S("2026-11-10", "A", "next_week"),                      # next week: not in this week's list
                 G("2026-11-04", "A", "already_final"),                  # finished today: not "still to play"
                 S("2026-11-03", "A", "old_unplayed")]                   # in the past and never played
        d = run(self.league(), games, "2026-11-04")
        self.assertEqual([g["o"] for g in self.up(d, "P")], ["ok"])

    def test_game_in_progress_today_is_still_to_play_but_not_in_the_record(self):
        live = S("2026-11-04", "A", "o1", status="in progress", homePoints=30, awayPoints=28)
        d = run(self.league(), [live], "2026-11-04")
        self.assertEqual(len(self.up(d, "P")), 1)
        self.assertEqual((row(d, "1", "P")["w"], row(d, "1", "P")["l"]), (0, 0))

    def test_non_d1_opponent_flagged_and_date_only_start_has_no_time(self):
        small = S("2026-11-05", "A", "Small U", awayConference="")
        dateonly = S("2026-11-06", "A", "o9") | {"startDate": "2026-11-06"}
        d = run(self.league(), [small, dateonly], "2026-11-04")
        ups = self.up(d, "P")
        self.assertEqual([g["d1"] for g in ups], [False, True])
        self.assertEqual([g["tm"] for g in ups], ["7:00 PM", None])

    def test_two_pool_teams_meet_each_listed_for_its_owner_and_duplicates_collapse(self):
        g = S("2026-11-05", "A", "B")
        d = run(self.league(), [g, dict(g)], "2026-11-04")
        self.assertEqual([(x["t"], x["o"]) for x in self.up(d, "P")], [("A", "B")])
        self.assertEqual([(x["t"], x["o"]) for x in self.up(d, "Q")], [("B", "A")])

    def test_finished_weeks_and_upcoming_weeks_have_no_list(self):
        games = [S("2026-11-05", "A", "o1"), S("2026-11-13", "A", "o2")]
        d = run(self.league(), games, "2026-11-12")           # week 1 final, week 2 live
        self.assertEqual(self.up(d, "P", "1"), [])
        self.assertEqual(row(d, "1", "P")["left"], 0)
        self.assertEqual([g["o"] for g in self.up(d, "P", "2")], ["o2"])
        self.assertEqual(self.up(d, "P", "3"), [])

    def test_game_after_a_pretend_today_counts_as_not_played_yet(self):
        future_final = G("2026-11-06", "A", "o1")             # has scores, but is after "today"
        d = run(self.league(), [future_final], "2026-11-04")
        self.assertEqual(len(self.up(d, "P")), 1)
        self.assertEqual((row(d, "1", "P")["w"], row(d, "1", "P")["l"]), (0, 0))

    def test_second_half_uses_second_half_team(self):
        weeks = [("1", "2026-11-02", 1, True), ("2", "2027-01-04", 2, True), ("Postseason", "2027-03-15", 2, False)]
        L = make_L({"P": [("A", "B")]}, weeks=weeks)
        d = run(L, [S("2027-01-06", "A", "o1"), S("2027-01-07", "B", "o2")], "2027-01-05")
        self.assertEqual([(g["t"], g["o"]) for g in self.up(d, "P", "2")], [("B", "o2")])

    def test_teams_tab_next_game_is_the_earliest_including_later_weeks(self):
        games = [S("2026-11-17", "A", "late"), S("2026-11-10", "A", "next")]
        d = run(self.league(), games, "2026-11-04")
        t = {x["team"]: x for x in d["teams"]}
        self.assertEqual((t["A"]["next"]["o"], t["A"]["next"]["d"]), ("next", "2026-11-10"))
        self.assertIsNone(t["Z"]["next"])

    def test_fetch_window_reaches_two_days_past_the_end_of_the_week(self):
        L = self.league()
        wk = L["weeks"]
        self.assertEqual(build.fetch_end(wk, dt.date(2026, 11, 4)), dt.date(2026, 11, 10))   # week 1 ends Nov 8
        self.assertEqual(build.fetch_end(wk, dt.date(2026, 10, 20)), dt.date(2026, 11, 10))  # before the season
        self.assertEqual(build.fetch_end(wk, dt.date(2027, 3, 20)), dt.date(2027, 3, 22))    # postseason: no end date

    def test_run_passes_the_week_end_to_the_download(self):
        seen = {}

        def fake(args, season_start, today, cache_dir, end=None):
            seen["end"] = end
            return [], []
        args = mock.Mock(today="2026-12-19", league_dir=LEAGUE, cache_dir="x", games_file=None, teams_file=None,
                         out=os.path.join(tempfile.mkdtemp(), "d.json"))
        with mock.patch.object(build, "load_games_and_teams", fake), \
                contextlib.redirect_stdout(io.StringIO()):
            build.run(args)
        self.assertGreater(seen["end"], dt.date(2026, 12, 21))

    def test_cache_restart_point_ignores_scheduled_future_games(self):
        finished = {"id": 1, "startDate": "2026-11-03T00:00:00Z", "status": "final", "homeTeam": "A",
                    "homePoints": 70, "awayTeam": "B", "awayPoints": 60}
        scheduled = {"id": 2, "startDate": "2026-11-20T01:00:00Z", "status": "scheduled", "homeTeam": "C",
                     "homePoints": None, "awayTeam": "D", "awayPoints": None}
        calls = []

        def fake(path, params, key):
            calls.append((path, params))
            return [{"school": "A", "conference": "X"}] if path == "/teams" else [finished, scheduled]
        cache = tempfile.mkdtemp()
        args = mock.Mock(games_file=None, teams_file=None)
        with mock.patch.dict(os.environ, {"CBBD_API_KEY": "k"}), mock.patch.object(build, "http_get_json", fake):
            build.load_games_and_teams(args, dt.date(2026, 11, 1), dt.date(2026, 11, 5), cache)
            build.load_games_and_teams(args, dt.date(2026, 11, 1), dt.date(2026, 11, 9), cache)
        games_calls = [c for c in calls if c[0] == "/games"]
        # Nov 20 is a scheduled game; the restart point must come from the finished Nov 3 game (minus 3 days)
        self.assertEqual(games_calls[1][1]["startDateRange"], "2026-10-31")


if __name__ == "__main__":
    unittest.main()
