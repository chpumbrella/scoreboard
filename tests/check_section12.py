#!/usr/bin/env python3
"""Compare a build of this season's real games with the section 12 expected results.

    python tests/check_section12.py --games-file games.json --teams-file teams.json

games.json is a saved response from GET /games (or cache/games.json, which also works).
The expected numbers are as of 2026-12-19, so the build is run with --today 2026-12-19
and games after that date are ignored.  Exit code 0 means everything matched.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import section12_expected as X  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--games-file", required=True)
    ap.add_argument("--teams-file")
    ap.add_argument("--today", default="2026-12-19")
    a = ap.parse_args()
    out = os.path.join(tempfile.mkdtemp(), "data.json")
    cmd = [sys.executable, os.path.join(HERE, "..", "build.py"), "--games-file", a.games_file,
           "--today", a.today, "--out", out]
    if a.teams_file:
        cmd += ["--teams-file", a.teams_file]
    subprocess.run(cmd, check=True, cwd=os.path.join(HERE, ".."))
    d = json.load(open(out, encoding="utf-8"))
    bad, good = [], 0

    def check(ok, msg):
        nonlocal good
        if ok:
            good += 1
        else:
            bad.append(msg)

    # weekly prize money
    weeks = {w["id"]: w for w in d["weeks"]}
    for wid, expected in X.WEEKLY_PRIZES.items():
        got = [(r["player"], r["w"], r["l"], r["prize"]) for r in weeks[wid]["rows"] if r["prize"]]
        got_d = {g[0]: g for g in got}
        for e in expected:
            g = got_d.get(e[0])
            check(g is not None and g[1:3] == e[1:3] and abs(g[3] - e[3]) < .005,
                  f"Week {wid}: expected {e}, got {g}")
        extra = set(got_d) - {e[0] for e in expected}
        check(not extra, f"Week {wid}: unexpected prize winners {sorted(extra)}")

    # Hebert Cup
    c = d["cup"]
    check(c["champion"] == X.CUP["champion"], f"Cup champion: expected {X.CUP['champion']}, got {c['champion']}")
    check(c["runner_up"] == X.CUP["runner_up"], f"Cup runner-up: expected {X.CUP['runner_up']}, got {c['runner_up']}")
    check(set(c["semifinalists"]) == X.CUP["semifinalists"],
          f"Cup semifinalists: expected {sorted(X.CUP['semifinalists'])}, got {sorted(c['semifinalists'])}")
    m = c["rounds"][0]["matches"][1]
    check(m["bye"] and m["winner"] == "Sean R", "Week 2: Sean R vs Joker J should be a bye for Sean R")

    # season standings
    got = [(r["label"], r["player"], r["w"], r["l"]) for r in d["standings"]["season"]]
    for exp in X.SEASON_STANDINGS:
        check(exp in got, f"Season standings: expected {exp}, got "
                          f"{next((g for g in got if g[1] == exp[1]), None)}")
    check([g[1] for g in got] == [e[1] for e in X.SEASON_STANDINGS], "Season standings: order differs")

    # week 7 in progress
    w7 = weeks["7"]
    top = [r for r in w7["rows"] if not r["house"]][0]
    check((top["player"], top["w"], top["l"]) == X.WEEK7_LEADER,
          f"Week 7 leader: expected {X.WEEK7_LEADER}, got {(top['player'], top['w'], top['l'])}")
    check(w7["status"] == "live", "Week 7 should be in progress")

    print(f"\nsection 12 check: {good} matched, {len(bad)} differ; game count {d['game_count']} (expected 2,531)")
    for b in bad:
        print("  DIFF:", b)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
