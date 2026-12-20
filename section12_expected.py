"""Expected results for 2026-27 through December 19, 2026 (2,531 games).

Copied from the original build specification, section 12.  The earlier
workbook produced exactly these numbers.
"""

# (player, wins, losses, prize) for the players who won money each week
WEEKLY_PRIZES = {
    "1": [("Khang N", 18, 1, 35), ("Phil B", 18, 2, 20), ("Wade O", 18, 2, 20),
          ("Derek C", 16, 2, 5), ("Reynolds M", 16, 2, 5)],
    "2": [("Chris H", 18, 1, 30), ("Reynolds M", 18, 1, 30), ("Derek C", 17, 2, 15), ("Nate M", 16, 3, 10)],
    "3": [("Adam R", 10, 1, 35), ("Nate M", 14, 2, 25), ("Scott A", 13, 3, 15),
          ("Matt S", 12, 3, 5), ("Sean R", 12, 3, 5)],
    "4": [("Luke S", 18, 1, 35), ("Sean R", 20, 4, 25), ("Phil B", 16, 4, 15), ("Matt E", 18, 6, 10)],
    "5": [("Matt E", 13, 3, 35), ("Phil B", 13, 4, 25), ("Patrick M", 14, 5, 15), ("Matt S", 11, 4, 10)],
    "6": [("Ben P", 16, 1, 35), ("Matt S", 14, 2, 25), ("Colin H", 16, 3, 15), ("Jacob K", 15, 3, 10)],
}

CUP = {"champion": "Wade O", "runner_up": "Sean R", "semifinalists": {"Adam R", "Russ B"},
       "week2_bye": ("Sean R", "Joker J")}

# Season standings through Dec 19 (first half only so far): label, player, wins, losses
_SEASON = ("1 Phil B 84–22; 2-T Ben P 82–24; 2-T Matt E 82–24; 4 Bryan C 82–26; 5 Wade O 80–26; "
           "6 Sean R 83–27; 7 Derek C 78–26; 8 Chris H 83–28; 9-T Luke S 79–27; 9-T Nate M 79–27; "
           "11 Khang N 81–28; 12 Scott A 78–27; 13 Colin H 79–29; 14 Reynolds M 73–27; 15 Henry E 77–29; "
           "16 Nick L 71–28; 17 Russ B 75–30; 18 Matt S 68–28; 19 Jim R 73–31; 20 Jacob K 71–33; "
           "21 Adam R 68–32; 22 Jason H 71–34; 23 Mike Rice 66–32; 24 Greg B 68–34; 25 Mark M 67–34; "
           "26 Anthony M 70–36; 27 Smitty D 69–37; 28 Patrick M 68–37; 29 Sam B 69–41; 30 Craig M 65–40; "
           "31 Ashton V 62–43; — Joker J 57–46")


def _parse_season():
    out = []
    for item in _SEASON.split("; "):
        label, rest = item.split(" ", 1)
        name, rec = rest.rsplit(" ", 1)
        w, l = rec.split("–")
        out.append((label, name, int(w), int(l)))
    return out


SEASON_STANDINGS = _parse_season()
WEEK7_LEADER = ("Phil B", 7, 1)
