# Underdog PGA Best Ball Projections: The Scramble 2027

A single-page draft tool for Underdog's PGA best ball contest (The Scramble / Little Scramble 2027).
It keeps the look and every feature of the 2026 tool and replaces the old Google Sheet of historical points
with a data pipeline built on the `925Sports/pga-tour-data` logs.

Live page (after GitHub Pages is on): `https://tools.ninetofivesports.com/pga-best-ball/`
(or `https://925sports.github.io/pga-best-ball/` if the custom domain is not set up for project sites).

## What's in the repo

| Path | What it is | Who edits it |
|---|---|---|
| `index.html` | The draft tool. Loads `data/projections.json` and the ADP file `data/underdog_adp.csv`. | Rarely |
| `data/projections.json` | Built projections: every golfer's play chance and expected points for all 25 events. | **Generated, do not hand-edit** |
| `data/underdog_adp.csv` | The Underdog rankings export (ADP, UD projected points, and the player ids used by Export CSV). Replace it with a fresh export to update ADP. The workflow never overwrites it. | **You, weekly** |
| `data/config/schedule_2027.json` | The 25 events, rounds, event type, field sizes, and which past events count as each event's history. | Once a season |
| `data/config/status_2027.csv` | 2026 FedExCup final rank (1-223) and 2027 cards from the Korn Ferry Tour, DP World Tour and Q-School. | When status changes |
| `data/config/qualification_2027.csv` | Who is already in the Signature events (SE), THE PLAYERS (TPC), Masters, PGA, U.S. Open and The Open. | Weekly until the draft closes |
| `data/config/owgr.csv` | Official World Golf Ranking top 200 (country is also used for European skip risk). | Every few weeks |
| `data/config/overrides.csv` | Hand overrides: player, event, play chance, source (commitments, WDs, injuries). | Any time |
| `data/config/player_aliases.csv` | Name fixes when Underdog and the logs spell a golfer differently. | As needed |
| `scripts/build_projections.py` | The pipeline. Reads the logs + config + the ADP file and writes `data/projections.json`. | Rarely |
| `.github/workflows/refresh.yml` | Rebuilds the data on Mondays and Thursdays, on any change to `data/config/`, and on demand. | Never |

## Model

**Expected points = chance to play x points per start**, by event, then summed by round and season.
"Evts" columns in the table are expected starts (sum of play chances).

### Points per start (Underdog 2027 scoring)
- The logs carry DraftKings scoring: `dfs_total_pts` includes DraftKings finish points (30 for a win), the 3-birdie streak bonus and the sub-70 bonus, so it does not match Underdog. `dfs_hole_score_pts` uses the same hole values as Underdog (birdie 3, eagle 8, par 0.5, bogey -0.5, double or worse -1) but has no bonuses.
- So the script rebuilds Underdog points for every start from the round-level hole counts: hole points + 3 per bogey-free round + Underdog finish points (20 for 1st down to 2 for 21st-25th, ties use the tied position) + the hole-in-one bonus. Consecutive birdies (+1) and consecutive bogeys (-1) are not in the logs, so they are estimated from each round's birdie and bogey counts (the expected number of back-to-back pairs if they fell on random holes).
- Golfer skill comes from a two-way model, points = golfer + event-year, fit on all 2024-2026 starts on the PGA TOUR, DP World Tour, Korn Ferry Tour and LIV. Golfers who play on more than one tour tie the tours together, which gives rookies and DP World players a PGA-scale number. Season weights are 2026 = 1.0, 2025 = 0.6 and 2024 = 0.35. Thin samples are pulled toward average, the equivalent of 6 average starts.
- Each 2027 event gets a scoring level from its own 2024-2026 history, so no-cut Signature events and easy-scoring weeks are worth more. The Sentry uses Farmers Insurance Open history because it is moving to Torrey Pines in that week, and the Truist uses Wells Fargo history for 2024.

### Chance to play
1. **2027 status** sets access to full-field events, from highest priority down: exempt (FedExCup top 100, 2025-26 winners, anyone already in THE PLAYERS), then 2027 Korn Ferry / DP World / Q-School cards, then conditional (101-125), then 126-150, then limited status, then non-members (sponsor invites only). LIV golfers without PGA TOUR status play majors only. LIV golfers who are DP World Tour members get a small chance at the Scottish Open.
2. **Willingness** comes from the golfer's own history at that event in his PGA TOUR seasons, blended with his general full-field play rate. Rookies use the rate measured on the 2026 rookie class: 76% of full-field Scramble events for Korn Ferry grads and 71% for DP World Tour grads. Golfers who drop out of the top 50 shift toward more full-field starts, and golfers moving into the top 50 shift toward fewer, using half the gap measured in 2026 (43% vs 84%).
3. **European / DP World skip risk**: the general play rate at US full-field events is cut by 60% x the golfer's DP World Tour share of starts. At the Genesis Scottish Open those golfers get a boost. Canadians get a boost at the RBC Canadian Open.
4. **Field sizes are respected.** Each full-field event fills by priority, and lower-status golfers lose starts when the field is full. Fields that are left short get filled from the next tier. The script prints expected starts for each event next to its field size.
5. **Limited fields** (8 Signature events, THE PLAYERS, 4 majors): golfers in `qualification_2027.csv` are near locks. Signature attendance comes from each golfer's own history of skipping that event, starting from 95%. FedExCup 51-60 are qualified for Pebble Beach and Genesis. For majors, OWGR rank stands in for exemptions that have not been published yet (PGA: top 100, U.S. Open: top 60, Masters/Open: top 50). The rest of each field goes to everyone else as in-season qualifiers (Aon Next 10, Swing 5, winners, sponsor picks), weighted by skill, schedule and past appearances at the event.
6. **Overrides**: `overrides.csv` always wins. When `pga-tour-data/data/upcoming_field.csv` is the field for a 2027 Scramble event, it is applied automatically: golfers in the field get 98% and everyone else gets 0.
7. A 3% injury/WD haircut applies to every projected start. Golfers with almost no 2026 starts (for example Tiger Woods) are scaled down and flagged INACTIVE.

### Badges in the table
NEW = no full PGA TOUR season in 2024-26 (uses rookie rates and other-tour skill). RET = returning from LIV. DPWT = 30%+ of starts on the DP World Tour. LIV = majors only. NO DATA = no usable history. INACTIVE = few or no 2026 starts.

### What changed from the 2026 tool
- The Google Sheet of historical `dfs_hole_score_pts` is replaced by `data/projections.json`, built from the logs.
- The 2027 rounds: The Sentry is in Round 1 (Torrey Pines), Sony Open and Farmers are gone, Cadillac opens Round 2, and Valspar moves to Round 3.
- Event Filter now means "50%+ chance to play every selected event" (with play chances, nearly everyone has some points everywhere).
- The coverage modal adds a "Chance of 6+" column (probability at least six of your golfers tee it up). The grade thresholds are unchanged (expected golfers below 6 = gap; A 0 gaps, B 1-2, C 3-4, D 5-6, F 7+).
- Bug fixes: click handlers no longer stack after each rebuild (one click used to toggle a player several times), the event filter no longer stacks filter functions, the coverage suggestions show the real Sug Rank instead of "-", and the event dropdown builds proper round groups.
- Golfers with an Underdog ADP who are not in the projection file still show (with 0 points), and the page lists them in a yellow notice so you can fix names or status.

## Run it yourself (optional)
```
pip install -r requirements.txt
python scripts/build_projections.py --download        # pulls the logs from pga-tour-data (ADP is read from data/underdog_adp.csv, never downloaded)
python -m http.server 8000                            # then open http://localhost:8000
```
Opening `index.html` by double-clicking will not work, because browsers block loading `data/projections.json` from a file. Use GitHub Pages or the one-line server above.

## Sources (as of Dec 15, 2026)
- Logs: `925Sports/pga-tour-data`: `pga_tour_player_logs_{2024,2025,2026}_{PGA,OTHER}.csv`, `pga_season_stats.csv` (country), `upcoming_field.csv`.
- 2026 FedExCup final standings and 2027 status tiers: Golf Digest, Nov 23, 2026.
- Korn Ferry Tour graduates (20): PGA TOUR, Oct 11, 2026. DP World Tour cards (10): Golf Digest, Nov 15, 2026. Q-School cards (5): Today's Golfer, Dec 14, 2026.
- Qualifiers for the 2027 Signature events, THE PLAYERS and majors: PGA TOUR Golfbet "Qualifiers for all 2027 Signature Events, The Players and majors", updated Dec 14, 2026.
- OWGR top 200, Dec 14, 2026: Golf Today. 2027 schedule: Golfweek, Aug 26, 2026. Scramble rounds and scoring: Underdog 2027 lobby as reported by Betsperts Golf.
- McIlroy at the Hero Dubai Desert Classic (same week as The American Express): Dubai Desert Classic press release.
