# CHP college basketball wins pool

A free website for the CHP pool (2026–27) that updates itself. Every 3 hours GitHub downloads the latest scores from CollegeBasketballData.com, works out every standing and prize, and publishes the site. Nobody refreshes anything. Everyone bookmarks one link.

## Set it up (about 15 minutes, once)

1. **Get a free API key** at <https://collegebasketballdata.com/key>. It allows 1,000 requests a month, and this site uses about 250.
2. **Create a public repository** on GitHub named `chp`. (Free GitHub Pages needs a public repository.)
3. **Upload every file in this folder**, including the hidden `.github` folder. On a Mac, press Cmd+Shift+. in Finder to show hidden folders. Use "Add file → Upload files" and drag everything in.
4. **Add your key as a secret.** Settings → Secrets and variables → Actions → New repository secret. Name it `CBBD_API_KEY` and paste the key as the value.
5. **Allow the job to save its cache.** Settings → Actions → General → Workflow permissions → choose "Read and write permissions" → Save.
6. **Turn on Pages.** Settings → Pages → Source → choose "GitHub Actions".
7. **Run it.** Open the Actions tab, click "Update standings", then "Run workflow". After a minute or two your site is at `https://USERNAME.github.io/chp/` (use your GitHub user name). Send that link to the pool.

If the run shows a red X, click it. The error message says in plain English what to fix (missing key, rejected key, monthly limit reached, or the score site being unreachable). When a run fails, the site keeps showing the last good results.

## Which file to edit, and when

Open the file on GitHub, click the pencil icon, make the change, and click "Commit changes". The site rebuilds within a couple of minutes.

| When | Edit this file | What to do |
|---|---|---|
| Draft night | `league/draft.csv` | One row per pick, in draft order. A player's last row is their #10 pick. A team can have two owners. |
| January redraft | `league/draft.csv` | Type the new team in the `second_half_team` column of the row it replaces. Leave it blank to keep the team. |
| Weekly schedule | `league/weeks.csv` | Week id, start date, half (1 or 2), and whether it pays a weekly prize. The last row, Postseason, covers the tournaments. |
| Cup matchups | `league/cup.csv` | First-round pairs in bracket order. The winner of row 1 plays the winner of row 2, and so on. Leave a name blank for a bye. |
| A Cup tie the site can't break | `league/cup_overrides.csv` | Add a line: `week,player` where player is the winner. |
| A guillotine tie at the cutoff | `league/guillotine_overrides.csv` | Add a line `week,player` for each player eliminated that week that you are settling. If three players tie for two spots, list two. |
| Prizes you pay by hand, entry fees | `league/payouts.csv` | Fill in the `player` column (and change `amount` if needed). Rows with a blank player or amount are ignored. Credit rows with a negative amount mean the player owes. |
| A school's name doesn't match | `league/team_names.csv` | Add `our_name,data_name`: the spelling in the draft, then the spelling the score site uses. This file always wins. |
| Rules, prize amounts, house entries | `league/settings.toml` | Prize lists, `tie_rule`, `house_players`, `season_final`, and so on. Comments in the file explain each line. |
| Misc prizes page text | `league/misc_prizes.md` | Plain text with `#` headings and `-` bullets. |
| Hall of Fame | `league/hall_of_fame.csv` | Add the finished season's top four. |

Hebert Cup and guillotine money is added automatically. Don't also enter it in `payouts.csv`. The site warns you if a row looks like a double payment.

## Reading the commissioner notes

At the bottom of the site, "Data notes for the commissioner" appears whenever something needs a look. Typical notes:

* **Possible spelling difference.** A drafted team couldn't be matched to a school in the score data. The note names the closest school. If it's the same school, add a line to `league/team_names.csv`. The site never guesses on its own, because a wrong guess once almost gave Morgan State's games to Oregon St.
* **No games found for a team.** Usually the same cause.
* **Still tied** in the Cup or guillotine. Use the override files above.

## How the rules are applied

* A win counts only when the losing team is Division I. A loss always counts. (In a player's game list, a win that doesn't count shows as **W\***.)
* Each half drops a player's worst team (lowest win %, and among equal win %, the one with more losses). The season is the first-half top 9 plus the second-half top 9.
* Places go by win %, and among equal win % more wins ranks higher. Only identical records tie. Ties are never broken. Tied players share a place ("2-T") and split the combined prize money.
* House entries (Joker J) show in the standings without a place, never win money, lose every Cup matchup, and sit out the guillotine. A team owned only by a house entry is treated as unowned for NCAA prizes.
* Dates use Eastern time, so a 9 p.m. Sunday game counts on Sunday.

## Starting a new season

1. Create a new `weeks.csv`, `draft.csv`, `cup.csv`, and `hall_of_fame.csv` (add last season's finish).
2. Update `season`, `house_players`, and any prize amounts in `settings.toml`, and set `season_final = false`.
3. Clear `league/payouts.csv` and `league/cup_overrides.csv` / `guillotine_overrides.csv` (keep the header rows), and refresh `league/misc_prizes.md`.
4. Check `league/team_names.csv` against the new draft.
5. Run the workflow. When the first week's start date changes, the game cache starts fresh by itself.

## Good to know

* GitHub pauses scheduled jobs after 60 days without activity. The job commits its game cache whenever scores change, which counts as activity, so this normally never happens in season. In the off-season, press "Run workflow" now and then or just before the new season.
* The key is only ever stored as a GitHub secret. It is never in the website.
* Only finished games count. A game still in progress is ignored until it is final.

## For the curious: testing

Everything is tested without needing a key. From the repository folder:

```
python -m unittest discover -s tests -v      # 57 tests, standard library only
python tests/check_section12.py --games-file games.json --teams-file teams.json
```

* `tests/test_build.py` checks the rules one at a time, runs the real league files through a synthetic season, and compares the output with an independent recount.
* `tests/check_section12.py` compares a build of this season's real games (a saved `/games` response, or `cache/games.json` after the first run) with the results the earlier workbook produced through December 19, 2026. Run it once after the first live run. It prints exactly which numbers differ.
* `tests/site_smoke.js` opens the site in a simulated browser and clicks through every tab (`npm install jsdom`, then `node tests/site_smoke.js data.json`).

You can also try the build by hand: `CBBD_API_KEY=yourkey python build.py`, then serve the `site` folder with `python -m http.server -d site`.
