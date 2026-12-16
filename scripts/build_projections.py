#!/usr/bin/env python3
"""Build data/projections.json for the Underdog PGA Best Ball (The Scramble) 2027 tool.

Reads Eric's pga-tour-data logs (PGA + OTHER tours), the hand-maintained config files in
data/config/, and the Underdog ADP export (data/underdog_adp.csv), then writes one compact JSON the HTML loads.

Usage:
  python scripts/build_projections.py --download            # pull the logs from pga-tour-data (GitHub Action). ADP is NOT downloaded.
  python scripts/build_projections.py --logs-dir ../logs     # use local copies of the log CSVs
"""
import argparse, csv, io, json, math, os, re, sys, unicodedata, urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(ROOT, 'data', 'config')
RAW = 'https://raw.githubusercontent.com/925Sports/pga-tour-data/main/data/'

# ----------------------------------------------------------------------------------------------
# Model settings (see README "Model" section). Change here, rerun, commit data/projections.json.
# ----------------------------------------------------------------------------------------------
HISTORY_YEARS = [2024, 2025, 2026]
YEAR_WEIGHT = {2026: 1.0, 2025: 0.6, 2024: 0.35}   # recent seasons count more
SKILL_SHRINK_STARTS = 6.0        # weighted starts of "average fringe player" blended into thin samples
ACTIVE_YEAR_MIN_STARTS = 8       # a season with 8+ PGA starts counts as a "member" season
HISTORY_SHRINK = 1.5             # weighted seasons of the generic rate blended into an event's own rate
SIG_ATTEND_PRIOR, SIG_ATTEND_K = 0.95, 3.0   # prior is re-measured from the logs each build (see sig_attend_prior below)
ATTEND = {'players': 0.97, 'major': 0.98}
HEALTH = 0.97                    # injury / WD haircut on every projected start
EURO_SKIP = 0.6                  # generic US full-field rate x (1 - EURO_SKIP * DP World share of starts)
TIER_MAX = {'T1': 1.0, 'T2': 1.0, 'T3': 1.0, 'T4': 0.6, 'T5': 0.35, 'T6': 0.08, 'LIV': 0.0}
TIER_ORDER = ['T1', 'T2', 'T3', 'T4', 'T5', 'T6']
TIER_LABEL = {'T1': 'exempt member', 'T2': '2027 KFT/DPWT/Q-School card', 'T3': 'conditional (FedExCup 101-125)',
              'T4': 'FedExCup 126-150', 'T5': 'limited status', 'T6': 'sponsor invite only', 'LIV': 'LIV'}
OPEN_TIER_W = {'T1': 1.0, 'T2': 0.8, 'T3': 0.6, 'T4': 0.3, 'T5': 0.15, 'T6': 0.1, 'LIV': 0.0}
OPEN_TIER_W_MAJOR = {'T1': 1.0, 'T2': 0.8, 'T3': 0.6, 'T4': 0.4, 'T5': 0.25, 'T6': 0.5, 'LIV': 0.3}
OPEN_CAP = {'signature': 0.85, 'players': 0.9, 'major': 0.75}
SKILL_GAMMA = 1.2
LIV_SCOTTISH = 0.02              # LIV golfer with DP World Tour ties who did NOT play the latest Scottish Open
LIV_SCOTTISH_PLAYED = 0.6        # LIV golfer who played the latest Scottish Open (2026: Rahm, Hatton, Puig, Meronk)
# Local ties (data/config/player_ties.csv: birthplace, residence, college, plays-from, from the pga-tour-data ties file).
# Tested on the 2024-26 logs (615 member seasons, 63 full-field events): golfers start more often at full-field events
# within 200 miles of a tie (odds x2.9 within 60 miles, x1.7 at 60-200 miles vs their own overall rate), but most of
# that is already in their own history at the event. Predicting 2025-26 from the prior seasons' event history, a tie
# within 200 miles still added odds x1.4 (95% 1.1-1.7), with no extra gain for the closest ties. Best out-of-sample fit:
# odds x1.75 on the prior, fading as event history builds up (about x1.33 after three seasons of history there).
# Only full-field events; never Signature events, THE PLAYERS, majors, LIV golfers, overrides or announced fields.
LOCAL_TIE_MAX_MI = 200
LOCAL_TIE_ODDS = 1.75
MIN_PTS_PER_START = 15.0
# ---- Form and course history (Dec 2026 backtest) ---------------------------------------------------------------
# Points per start at an event = skill + event scoring level + a small, capped form/course adjustment. The adjustment
# only changes points IF he plays (expected points = play chance x points per start), so it never raises a play chance.
# Backtest: skill refit on the 3 seasons before each of 2023-26 (cutoff Dec 15, like this build), then predicted every
# PGA TOUR start Jan-Aug of the next season (17,778 starts; out of sample 2024-26 = 13,129 starts, coefficients from
# earlier seasons only). Residual = Underdog points - event average - skill.
#  * Recent form: average residual over his last 7 / 14 / 20 starts. For established golfers (30+ weighted starts) it
#    adds nothing beyond the skill rating (last-20 coefficient 0.03, se 0.06), because 2026 already counts most. A
#    small 0.05 x last-20 residual still lowered out-of-sample error a little (helps golfers with thin samples).
#  * Course history: shrunk average residual at the same course over the 3 seasons in the build
#    (sum / (starts + 3)). Coefficient 0.18 (se 0.03), stable every season; out-of-sample error drops in each of
#    2024, 2025 and 2026. The same event at a different course adds nothing once the course is used.
# Both together (0.15 course, 0.05 form, cap 3) cut out-of-sample squared error by 1.7 (se 0.4) on a base of 636:
# real, but small. The coefficients are set a bit below the best fit (0.20 / 0.10) on purpose.
FORM_WINDOW = 20                 # last N starts (all tours in the logs) for recent form
FORM_COEF = 0.05                 # points per start per point of last-20 residual vs skill
COURSE_COEF = 0.15               # points per start per point of shrunk course residual
COURSE_SHRINK = 3.0              # starts of "average" blended into his course record
FORM_COURSE_CAP = 3.0            # the adjustment never moves points per start by more than +/- 3.0
MIN_FIELD_FOR_RESID = 20         # skip tiny-field events when measuring residuals
# Course of each 2027 event, matched to the final-round course in the logs. Events not listed use the course their
# history event was played on most recently. Rotating majors are listed so last year's venue is not used.
EVENT_COURSE = {'U.S. Open': 'pebble beach', 'The Open': 'st andrews old', 'PGA Championship': 'pga frisco',
                'The Sentry': 'torrey south', 'Truist Championship': 'quail hollow', 'Cadillac Championship': 'doral',
                'The Genesis Invitational': 'riviera'}
COURSE_RULES = [('sawgrass', 'tpc sawgrass'), ('torrey pines.*south', 'torrey south'), ('torrey pines.*north', 'torrey north'),
                ('pebble beach', 'pebble beach'), (r'old course|st\.? andrews links', 'st andrews old'), ('augusta', 'augusta'),
                ('riviera', 'riviera'), ('pga national.*champion', 'pga national champion'), ('copperhead|innisbrook', 'innisbrook'),
                ('muirfield village', 'muirfield village'), ('river highlands', 'river highlands'), ('craig ranch', 'craig ranch'),
                ('memorial park', 'memorial park'), ('tpc toronto|osprey valley', 'tpc toronto'), ('renaissance', 'renaissance'),
                ('doral|blue monster', 'doral'), ('colonial', 'colonial'), ('deere run', 'deere run'), ('harbour town', 'harbour town'),
                ('bay hill', 'bay hill'), ('tpc scottsdale', 'tpc scottsdale'), ('tpc san antonio|oaks course', 'tpc san antonio'),
                ('stadium course|pete dye stadium', 'pga west stadium'), ('quail hollow', 'quail hollow'),
                ('pga frisco|fields ranch', 'pga frisco')]
# ---- Full-field choice model (Dec 2026 deep dive, tested on 2025 and 2026 out of sample) -------------------------
# Who plays a full-field event depends mostly on status. Measured on the 2024-26 logs, golfers in the Signature tier
# started 46% of the full-field Scramble events they could enter, exempt non-Signature members 83%. Event by event the
# gap is very different: Signature-tier golfers played the WM Phoenix Open 70% and the Scottish Open 64%, but the
# CJ CUP Byron Nelson 21%, the John Deere 31% and the RBC Canadian Open 33%. 24 golfers moved up to the Signature tier
# in 2025-26: they went from 79% of full-field events the year before to 53% in the first Signature year.
# So each golfer's chance = event rate for his 2027 status (Signature or exempt member), shifted by how much more or
# less than his status peers he played in 2024-26 (log-odds, shrunk), plus a smaller shift for his own record at that
# event. Only seasons he was on tour at the time of the event count (see ON_TOUR_MIN_STARTS).
# Out of sample (predict 2026 from 2023-25, and 2025 from 2023-24): log loss 0.55 vs 0.64 for the old history-plus-
# shift formula; Round 1 events 0.47 vs 0.62; first-year Signature golfers 0.64 vs 0.83.
ON_TOUR_MIN_STARTS = 8           # a season counts for an event if he made 8+ PGA TOUR starts that year AND had starts
                                 # before and after the event week (so mid-season call-ups and late debuts don't count as skips)
SIG_STATUS_MIN = 5               # 5+ Signature starts in a season = Signature tier that season
SIG_TIER_OTHERS = 4              # Starts column: a Signature event counts if he played 4+ other Signature events that year
MAJOR_OTHERS = 2                 # Starts column: a major counts if he played 2+ other majors that year
CHOICE_SD_PLAYER = 1.0           # prior SD (log-odds) of a golfer's overall lean vs his status peers
CHOICE_SD_EVENT = 1.2            # prior SD (log-odds) of his lean at one event on top of that
# Seasons used for each golfer's lean (event rates by status still use HISTORY_YEARS). Adding a 4th season at a small
# weight helped a little out of sample (2026 log loss 0.548 -> 0.544).
CHOICE_YEAR_WEIGHT = {2026: 1.0, 2025: 0.6, 2024: 0.35, 2023: 0.25}
# Genesis Scottish Open (2023-26 logs, PGA TOUR members on tour that week): in The Open field and played the Scottish
# the year before 83% (175/210); in The Open, no Scottish the year before 53% (54/102); played the Scottish the year
# before but not in The Open 46% (53/116); neither 15% (62/417). The table is re-measured each build and blended 60/40
# with the golfer's own model chance (best out-of-sample weight 0.75; 0.6 used because 2027 Open entry is uncertain).
SCOTTISH_TABLE_WEIGHT = 0.6
# Own-record layer (review fix). The status-relative lean above can wash out a golfer's own record at an event when the
# skips happened in Signature years (Signature golfers skip those events a lot, so the skips look "normal"), and it
# under-reacted to last year's Round 1 schedule. So the final full-field logit is a stacked blend, fit out of sample
# on 2025 and 2026 (features built only from the three seasons before):
#   b0 + b1*model logit + b2*logit(his own start rate at the event, 2024-26 seasons on tour, weighted, x confidence)
#      + Round 1 event and he played it last year + Round 1 event and he skipped it last year
#      + played it last year + skipped it last year
# Log loss 0.553 -> 0.543 pooled (0.548 -> 0.540 on 2026, 0.559 -> 0.549 on 2025). First-year Signature golfers who
# played a Round 1 event the year before played it again 75% of the time (Phoenix 93%, Farmers 80%, AmEx 77%,
# Cognizant 53%); the blend moves them from 65% to 67% on average.
# Caveat measured in the same test: golfers who lost Signature status and had skipped an event in every season on tour
# still started it 65% of the time the next year (n=20); the blend puts them at 52%, the model alone at 62%.
CHOICE_STACK = {'b0': -0.121, 'model': 0.705, 'own_rate': 0.186, 'r1_played': 0.227, 'r1_skipped': -0.063,
                'played': 0.073, 'skipped': 0.056}
# Round 1 for golfers moving up to the Signature tier: even after the blend, those who played a Round 1 full-field
# event the year before were under-predicted in both test years (2025: 67% predicted, 77% actual; 2026: 67% vs 71%).
# +0.35 log-odds closes most of that gap (about +6 to +8 points at 65-75%).
RISER_R1_PLAYED = 0.35
# RBC Canadian Open: Canadians on tour that week started it 25 of 25 times in 2023-26. Canadians get the measured rate
# (re-measured each build) instead of the old x1.3 boost.
EXCLUDE_EVENTS = re.compile(r'Q-School|Zurich|Olympic|Hero World|TOUR Championship|Qualifying', re.I)
SIGNATURE_HISTORY = ['The Sentry', 'AT&T Pebble Beach Pro-Am', 'The Genesis Invitational',
                     'Arnold Palmer Invitational presented by Mastercard', 'RBC Heritage', 'Wells Fargo Championship',
                     'Truist Championship', 'the Memorial Tournament presented by Workday', 'Travelers Championship',
                     'Cadillac Championship']
MAJORS_HISTORY = ['Masters Tournament', 'PGA Championship', 'U.S. Open', 'The Open Championship']
UD_FINISH = {1: 20, 2: 18, 3: 16, 4: 14, 5: 12, 6: 10, 7: 8, 8: 7, 9: 6, 10: 5}
EUROPE = {'England', 'Scotland', 'Wales', 'Northern Ireland', 'Ireland', 'Spain', 'Sweden', 'Norway', 'Denmark',
          'Finland', 'France', 'Germany', 'Austria', 'Italy', 'Belgium', 'Netherlands', 'Switzerland', 'Portugal',
          'Poland', 'Czech Republic', 'Slovenia', 'Iceland'}


# ----------------------------------------------------------------------------------------------
_TRANS = str.maketrans({'ø': 'o', 'Ø': 'o', 'æ': 'ae', 'Æ': 'ae', 'ß': 'ss', 'ł': 'l', 'Ł': 'l', 'đ': 'd'})


def name_key(name):
    """Loose key shared with index.html: 'Højgaard, Nicolai' == 'Nicolai Hojgaard'."""
    if not isinstance(name, str):
        return ''
    n = name.replace('(a)', '').strip()
    if ',' in n:
        last, first = n.split(',', 1)
        n = first.strip() + ' ' + last.strip()
    n = n.translate(_TRANS)
    n = unicodedata.normalize('NFKD', n).encode('ascii', 'ignore').decode().lower()
    n = re.sub(r'\b(jr|sr|ii|iii|iv)\b\.?', ' ', n)
    return re.sub(r'[^a-z]', '', n)


def display_name(name):
    if ',' in name:
        last, first = name.split(',', 1)
        return (first.strip() + ' ' + last.strip()).strip()
    return name.strip()


def haversine(lat1, lon1, lat2, lon2):
    """Great-circle miles. (The DISTANCE column in the pga-tour-data ties file is half of this, so it is not used.)"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 3958.8 * math.asin(math.sqrt(h))


def parse_date(v):
    try:
        f = float(v)
        return datetime(1899, 12, 30) + timedelta(days=f)
    except (TypeError, ValueError):
        pass
    for fmt in ('%m/%d/%Y', '%Y-%m-%d', '%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(str(v).strip(), fmt)
        except ValueError:
            continue
    return None


def fin_pos(t):
    m = re.match(r'^T?(\d+)$', str(t).strip())
    return int(m.group(1)) if m else None


def ud_finish_pts(pos):
    if pos is None:
        return 0.0
    if pos in UD_FINISH:
        return UD_FINISH[pos]
    if pos <= 15:
        return 4
    if pos <= 20:
        return 3
    if pos <= 25:
        return 2
    return 0.0


# ----------------------------------------------------------------------------------------------
LOG_COLS = ['tour', 'year', 'event_completed', 'event_name', 'player_name', 'dg_id', 'fin_text', 'round_num',
            'eagles_or_better', 'birdies', 'pars', 'bogies', 'doubles_or_worse', 'dfs_hole_score_pts',
            'dfs_hole_in_one_pts', 'course_name']


def get_log(path_or_url):
    return pd.read_csv(path_or_url, usecols=lambda c: c in LOG_COLS, low_memory=False,
                       encoding='utf-8-sig', encoding_errors='replace')


# Five-year event history shown in the player breakdown (display only; the model still uses HISTORY_YEARS).
DISPLAY_HISTORY_YEARS = [2022, 2023, 2024, 2025, 2026]
# Older sponsor / log names of the same event, used only for the five-year display history.
DISPLAY_HISTORY_ALIASES = {
    'Cognizant Classic in The Palm Beaches': ['The Honda Classic'],
    "Texas Children's Houston Open": ['Cadence Bank Houston Open'],
    'THE CJ CUP Byron Nelson': ['AT&T Byron Nelson'],
    'Masters Tournament': ['The Masters'],
}


def load_display_history(logs_dir, download):
    """PGA TOUR results 2022-2026 for the player breakdown. Returns (played, held, years_loaded).
    played: (dg_id, log event name) -> {year: fin_text}; held: log event name -> set of years it was played."""
    played, held, years_loaded, frames = {}, {}, [], []
    for y in DISPLAY_HISTORY_YEARS:
        fn = 'pga_tour_player_logs_%d_PGA.csv' % y
        local = os.path.join(logs_dir, fn) if logs_dir else None
        if local and os.path.exists(local):
            src = local
        elif download:
            src = RAW + fn
        else:
            print('  missing', fn, file=sys.stderr)
            continue
        try:
            d = pd.read_csv(src, usecols=['event_name', 'dg_id', 'fin_text', 'event_completed'], low_memory=False,
                            encoding='utf-8-sig', encoding_errors='replace')
        except Exception as ex:
            print('  display history not loaded:', fn, ex, file=sys.stderr)
            continue
        d = d[d['dg_id'].notna() & d['event_name'].notna()]
        years_loaded.append(y)
        f = d.groupby(['dg_id', 'event_name'], sort=False).agg(fin=('fin_text', 'first'), date=('event_completed', 'first')).reset_index()
        f['year'] = y
        frames.append(f)
        for ev, dg, fin in zip(d['event_name'], d['dg_id'].astype(int), d['fin_text']):
            held.setdefault(ev, set()).add(y)
            played.setdefault((dg, ev), {})[y] = str(fin).strip()
        print('  display history loaded %-32s %7d rows' % (fn, len(d)))
    d5 = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=['dg_id', 'event_name', 'fin', 'date', 'year'])
    if len(d5):
        d5['dg'] = d5['dg_id'].astype(int)
        d5['date'] = pd.to_datetime(d5['date'].map(parse_date))
        d5 = d5[~d5['event_name'].astype(str).str.contains(EXCLUDE_EVENTS)]
    return played, held, years_loaded, d5


def logit(x):
    x = min(max(x, 1e-4), 1 - 1e-4)
    return math.log(x / (1 - x))


def sigmoid(z):
    return 1.0 / (1.0 + math.exp(-z))


def shrunk_offset(obs, off, w, sd, iters=25):
    """MAP estimate of one log-odds shift d: obs ~ Bernoulli(sigmoid(off + d)), weights w, prior d ~ N(0, sd^2)."""
    obs, off, w = np.asarray(obs, float), np.asarray(off, float), np.asarray(w, float)
    d = 0.0
    for _ in range(iters):
        p = 1.0 / (1.0 + np.exp(-(off + d)))
        g = float(np.sum(w * (obs - p))) - d / sd ** 2
        h = -float(np.sum(w * p * (1 - p))) - 1.0 / sd ** 2
        d -= g / h
    return d


def load_logs(logs_dir, download):
    frames = []
    for y in HISTORY_YEARS:
        for kind in ('PGA', 'OTHER'):
            fn = 'pga_tour_player_logs_%d_%s.csv' % (y, kind)
            local = os.path.join(logs_dir, fn) if logs_dir else None
            if local and os.path.exists(local):
                src = local
            elif download:
                src = RAW + fn
            else:
                print('  missing', fn, file=sys.stderr)
                continue
            d = get_log(src)
            d['src'] = kind
            frames.append(d)
            print('  loaded %-40s %7d rows' % (fn, len(d)))
    return pd.concat(frames, ignore_index=True)


def per_start(logs):
    """One row per player-event-year with Underdog points estimated from round-level hole counts."""
    d = logs.copy()
    d = d[d['dg_id'].notna() & d['event_name'].notna()]
    d['dg_id'] = d['dg_id'].astype(int)
    d['tour'] = d['tour'].astype(str).str.lower()
    d = d[~d['event_name'].astype(str).str.contains(EXCLUDE_EVENTS)]
    for c in ['eagles_or_better', 'birdies', 'pars', 'bogies', 'doubles_or_worse', 'dfs_hole_in_one_pts', 'dfs_hole_score_pts']:
        d[c] = pd.to_numeric(d[c], errors='coerce')
    has = d['birdies'].notna()
    e, b, p, bo, db = (d[c].fillna(0) for c in ['eagles_or_better', 'birdies', 'pars', 'bogies', 'doubles_or_worse'])
    d['hole'] = np.where(has, e * 8 + b * 3 + p * 0.5 - bo * 0.5 - db * 1.0, np.nan)
    holes = e + b + p + bo + db
    d['bfree'] = np.where(has & (holes >= 18) & (bo + db == 0), 3.0, 0.0)
    # Underdog consecutive-birdie (+1) / consecutive-bogey (-1) bonuses are not in the logs. Estimate with
    # the expected number of adjacent pairs if the round's birdies / bogeys fell on random holes.
    bb, kk = e + b, bo + db
    d['streak'] = np.where(has, bb * (bb - 1) / 18.0 - kk * (kk - 1) / 18.0, 0.0)
    g = d.groupby(['dg_id', 'tour', 'year', 'event_name'], sort=False)
    s = g.agg(player_name=('player_name', 'last'), date=('event_completed', 'first'), fin=('fin_text', 'first'),
              hole=('hole', 'sum'), hole_n=('hole', 'count'), dfs_hole=('dfs_hole_score_pts', 'first'),
              bfree=('bfree', 'sum'), streak=('streak', 'sum'), hio=('dfs_hole_in_one_pts', 'first'),
              rounds=('round_num', 'nunique')).reset_index()
    s['hole'] = np.where(s['hole_n'] > 0, s['hole'], s['dfs_hole'])
    s = s[s['hole'].notna()]
    s['pos'] = s['fin'].map(fin_pos)
    s['finish'] = s['pos'].map(ud_finish_pts)
    s['ud_pts'] = s['hole'] + s['bfree'] + s['streak'] + s['finish'] + s['hio'].fillna(0)
    s['date'] = s['date'].map(parse_date)
    s['year'] = s['year'].astype(int)
    s['w'] = s['year'].map(YEAR_WEIGHT).fillna(0.0)
    s['ev_key'] = s['tour'] + '|' + s['year'].astype(str) + '|' + s['event_name']
    # Co-sanctioned events can appear in two tour files: keep the PGA copy.
    s = s.sort_values('tour', key=lambda c: c.ne('pga')).drop_duplicates(['dg_id', 'year', 'event_name'])
    return s


def course_key(c):
    t = str(c).lower()
    for pat, k in COURSE_RULES:
        if re.search(pat, t):
            return k
    t = re.sub(r'\(.*?\)', ' ', t)
    t = re.sub(r'\b(the|golf|club|course|gc|cc|country|links|resort|and)\b', ' ', t)
    return re.sub(r'[^a-z0-9]+', ' ', t).strip()


def event_courses(logs):
    """(tour, year, event_name) -> course key of the course most of the field played in the final round."""
    if 'course_name' not in logs.columns:
        return {}
    d = logs[logs['event_name'].notna() & logs['course_name'].notna()].copy()
    d['tour'] = d['tour'].astype(str).str.lower()
    d['round_num'] = pd.to_numeric(d['round_num'], errors='coerce')
    d = d[d['round_num'].notna()]
    d['year'] = d['year'].astype(int)
    mx = d.groupby(['tour', 'year', 'event_name'])['round_num'].transform('max')
    last = d[d['round_num'] == mx].groupby(['tour', 'year', 'event_name'])['course_name'].agg(lambda x: x.mode().iloc[0])
    return {k: course_key(v) for k, v in last.items()}


def form_course(starts, a, b, logs, events, ecfg):
    """Per (dg_id, 2027 event) points-per-start adjustment from recent form and course history (capped)."""
    ec = event_courses(logs)
    s = starts[starts['dg_id'].isin(a.index) & starts['ev_key'].isin(b.index)].copy()
    s['n_field'] = s.groupby('ev_key')['dg_id'].transform('size')
    s = s[s['n_field'] >= MIN_FIELD_FOR_RESID]
    s['r'] = s['ud_pts'] - s['ev_key'].map(b) - s['dg_id'].map(a)
    s['ck'] = [ec.get((t, y, e)) for t, y, e in zip(s['tour'], s['year'], s['event_name'])]
    s = s.sort_values('date')
    form = s.groupby('dg_id').tail(FORM_WINDOW).groupby('dg_id')['r'].agg(['mean', 'count'])
    crs = s[s['ck'].notna()].groupby(['dg_id', 'ck'])['r'].agg(['sum', 'count'])
    ev_ck = {}
    for ev in events:
        k = ecfg[ev].get('course_key') or EVENT_COURSE.get(ev)
        if not k:
            yrs = [(y, ck) for (t, y, e), ck in ec.items() if t == 'pga' and e in ecfg[ev]['history']]
            k = max(yrs)[1] if yrs else None
        ev_ck[ev] = k
    adj, info = {}, {}
    for dg in a.index:
        f = float(form['mean'].get(dg, 0.0)) if dg in form.index else 0.0
        for ev in events:
            k = ev_ck[ev]
            cs, cn = (float(crs.loc[(dg, k), 'sum']), int(crs.loc[(dg, k), 'count'])) if k and (dg, k) in crs.index else (0.0, 0)
            c = cs / (cn + COURSE_SHRINK)
            v = max(-FORM_COURSE_CAP, min(FORM_COURSE_CAP, COURSE_COEF * c + FORM_COEF * f))
            if v:
                adj[(dg, ev)] = v
            if cn:
                info[(dg, ev)] = (cn, cs / cn)
    return adj, info, ev_ck, form


def fit_skill(starts, iters=40):
    """Two-way model ud_pts = player + event-year (recency weighted, ridge-shrunk players)."""
    s = starts
    a = pd.Series(0.0, index=s['dg_id'].unique())
    for _ in range(iters):
        s_a = s['dg_id'].map(a)
        b = (s.assign(r=s['ud_pts'] - s_a).groupby('ev_key')['r'].mean())
        s_b = s['ev_key'].map(b)
        r = (s['ud_pts'] - s_b) * s['w']
        num = r.groupby(s['dg_id']).sum()
        den = s['w'].groupby(s['dg_id']).sum()
        a = num / (den + SKILL_SHRINK_STARTS)          # shrink toward 0 = population mean
        a = a - a.loc[pga_regulars].mean() if len(pga_regulars) else a
    b = s.assign(r=s['ud_pts'] - s['dg_id'].map(a)).groupby('ev_key')['r'].mean()
    return a, b, den


# ----------------------------------------------------------------------------------------------
def read_csv_cfg(name):
    with open(os.path.join(CFG, name), newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def fill_open(cands, spots, cap):
    """Give 'spots' expected starts to candidates in proportion to weight, capped per player."""
    if spots <= 0 or not cands:
        return {}
    w = {k: v for k, v in cands.items() if v > 0}
    if not w:
        return {}
    lo, hi = 0.0, 1e6
    for _ in range(80):
        lam = (lo + hi) / 2
        tot = sum(min(cap, lam * v) for v in w.values())
        if tot > spots:
            hi = lam
        else:
            lo = lam
    return {k: min(cap, lo * v) for k, v in w.items()}


def main():
    global pga_regulars
    ap = argparse.ArgumentParser()
    ap.add_argument('--logs-dir', default=os.path.join(ROOT, 'cache'))
    ap.add_argument('--download', action='store_true', help='download missing logs from pga-tour-data (never touches the ADP file)')
    ap.add_argument('--adp', default=os.path.join(ROOT, 'data', 'underdog_adp.csv'), help='Underdog ADP export kept in the repo')
    ap.add_argument('--upcoming-field', default=None, help='path/URL of upcoming_field.csv (default: pga-tour-data)')
    ap.add_argument('--out', default=os.path.join(ROOT, 'data', 'projections.json'))
    args = ap.parse_args()

    sched = json.load(open(os.path.join(CFG, 'schedule_2027.json'), encoding='utf-8'))
    rounds = sched['rounds']
    events = [e for r in rounds.values() for e in r]
    ecfg = sched['events']
    alias = {name_key(r['alias']): name_key(r['canonical']) for r in read_csv_cfg('player_aliases.csv')}
    K = lambda n: alias.get(name_key(n), name_key(n))

    # ---- local ties: nearest birthplace / residence / college / plays-from within LOCAL_TIE_MAX_MI of each venue
    ties = {}
    if os.path.exists(os.path.join(CFG, 'player_ties.csv')):
        for r in read_csv_cfg('player_ties.csv'):
            try:
                ties.setdefault(K(r['player']), []).append((float(r['lat']), float(r['lon']), r['type'].strip(), r['location'].strip()))
            except (ValueError, KeyError, TypeError):
                continue
    TIE = {}   # (key, ev) -> (miles, display text)
    for k, locs in ties.items():
        for ev in events:
            c = ecfg[ev]
            if c.get('lat') is None:
                continue
            d = [(haversine(la, lo, c['lat'], c['lon']), ty, loc) for la, lo, ty, loc in locs]
            best = min(d)
            if best[0] <= LOCAL_TIE_MAX_MI:
                types = sorted({ty for mi, ty, loc in d if loc == best[2]})
                TIE[(k, ev)] = (best[0], '%s (%s, %d mi)' % (best[2], '/'.join(types), round(best[0])))
    print('Local ties: %d golfers with locations, %d golfer-event pairs within %d miles' % (len(ties), len(TIE), LOCAL_TIE_MAX_MI))

    print('Loading logs ...')
    logs = load_logs(args.logs_dir, args.download)
    starts = per_start(logs)
    print('  starts:', len(starts), 'by tour/year:', starts.groupby(['tour', 'year']).size().to_dict())

    # names / keys
    latest = starts.sort_values(['year', 'date']).groupby('dg_id').last()
    pname = latest['player_name'].map(display_name).to_dict()
    key2dg = {}
    for dg, nm in starts.groupby('dg_id')['player_name'].agg(lambda x: set(x)).items():
        for n in nm:
            key2dg.setdefault(K(n), dg)

    pga = starts[starts['tour'] == 'pga']
    pga_ff = pga[~pga['event_name'].isin(SIGNATURE_HISTORY + MAJORS_HISTORY + ['THE PLAYERS Championship'])]
    n_pga_year = pga_ff.groupby(['dg_id', 'year']).size()
    pga_regulars = [dg for dg, n in pga_ff[pga_ff['year'] == 2026].groupby('dg_id').size().items() if n >= 10]

    # ---- who could have played: seasons on tour around each event (used by the choice model and the Starts column)
    print('Loading five-year display history ...')
    dplayed, dheld, dyears, d5 = load_display_history(args.logs_dir, args.download)
    if not len(d5):
        d5 = pga.rename(columns={'dg_id': 'dg'})[['dg', 'year', 'event_name', 'date', 'fin']].copy()
        d5['date'] = pd.to_datetime(d5['date'])
    yr_n = d5.groupby(['dg', 'year']).size()
    yr_first = d5.groupby(['dg', 'year'])['date'].min()
    yr_last = d5.groupby(['dg', 'year'])['date'].max()
    ev_date = d5.groupby(['event_name', 'year'])['date'].median()
    sig_n5 = d5[d5['event_name'].isin(SIGNATURE_HISTORY)].groupby(['dg', 'year'])['event_name'].nunique()
    maj_n5 = d5[d5['event_name'].isin(MAJORS_HISTORY)].groupby(['dg', 'year'])['event_name'].nunique()
    started5 = set(zip(d5['dg'], d5['year'], d5['event_name']))
    tpc5 = d5[d5['event_name'] == 'THE PLAYERS Championship'].groupby('year')['dg'].apply(set).to_dict()
    WEEK = pd.Timedelta(days=3)

    def display_names(ev):
        names = []
        for h in ecfg[ev]['history']:
            names.append(h)
            names.extend(DISPLAY_HISTORY_ALIASES.get(h, []))
        return names

    def did_start(dg, y, names):
        return any((dg, y, n) in started5 for n in names)

    def on_tour(dg, y, names):
        """8+ PGA TOUR starts that season, with starts on both sides of the event week."""
        if yr_n.get((dg, y), 0) < ON_TOUR_MIN_STARTS:
            return False
        dts = [ev_date[(n, y)] for n in names if (n, y) in ev_date.index]
        if not dts:
            return False
        return yr_first[(dg, y)] <= dts[0] + WEEK and yr_last[(dg, y)] >= dts[0] - WEEK

    def could_play(dg, y, ev, names):
        """Starts-column rule: does this season count as one he could have played?"""
        if did_start(dg, y, names):
            return True
        kind = ecfg[ev]['kind']
        if kind == 'signature':
            return sig_n5.get((dg, y), 0) >= SIG_TIER_OTHERS
        if kind == 'major':
            return maj_n5.get((dg, y), 0) >= MAJOR_OTHERS
        return on_tour(dg, y, names)

    print('Fitting skill model ...')
    a, b, wstarts = fit_skill(starts)
    print('  players rated:', len(a), ' PGA regulars (10+ 2026 starts):', len(pga_regulars))
    FC, FC_INFO, EV_COURSE, FORM = form_course(starts.assign(ev_key=starts['ev_key']), a, b, logs, events, ecfg)
    print('Form / course history: course of each 2027 event:', EV_COURSE)
    _fcv = np.array(list(FC.values())) if FC else np.zeros(1)
    print('  %d golfer-event adjustments, median |adj| %.2f, %.1f%% at the +/-%.1f cap' % (
        len(FC), float(np.median(np.abs(_fcv))), 100 * float(np.mean(np.abs(_fcv) >= FORM_COURSE_CAP - 1e-9)), FORM_COURSE_CAP))

    # ---- event scoring level B_e for each 2027 event (mean of its event-year effects)
    B = {}
    for ev in events:
        ks = [(k, YEAR_WEIGHT[int(k.split('|')[1])]) for k in b.index
              if k.startswith('pga|') and k.split('|', 2)[2] in ecfg[ev]['history']]
        B[ev] = float(sum(b[k] * w for k, w in ks) / sum(w for _, w in ks)) if ks else float(b[[k for k in b.index if k.startswith('pga|')]].mean())

    # ---- field sizes from history
    fsize = pga.groupby(['event_name', 'year'])['dg_id'].nunique()
    for ev in events:
        if not ecfg[ev].get('field'):
            vals = [fsize.get((h, y)) for h in ecfg[ev]['history'] for y in HISTORY_YEARS if fsize.get((h, y))]
            ecfg[ev]['field'] = int(np.median(vals)) if vals else 144

    # ---- config lists
    status = {K(r['player']): r for r in read_csv_cfg('status_2027.csv')}
    qual = {K(r['player']): r for r in read_csv_cfg('qualification_2027.csv')}
    owgr = {K(r['player']): r for r in read_csv_cfg('owgr.csv')}
    overrides = read_csv_cfg('overrides.csv')

    # ADP
    adp_rows = []   # ADP always comes from the repo file (replaced by hand with a fresh Underdog export)
    if os.path.exists(args.adp):
        adp_rows = list(csv.DictReader(open(args.adp, encoding='utf-8')))
    adp_keys = {}
    for r in adp_rows:
        try:
            v = float(r.get('adp', ''))
        except ValueError:
            continue
        adp_keys[K((r.get('firstName') or '') + ' ' + (r.get('lastName') or ''))] = (v, r)

    # ---- player facts
    euro_n = starts[starts['tour'] == 'euro'].query('year >= 2025').groupby('dg_id').size()
    pga_n = pga.query('year >= 2025').groupby('dg_id').size()
    liv_last = starts[starts['tour'] == 'liv'].groupby('dg_id')['year'].max()
    pga_nonmajor_2026 = pga[(pga['year'] == 2026) & ~pga['event_name'].isin(MAJORS_HISTORY)].groupby('dg_id').size()
    winners = set(pga[(pga['year'] >= 2025) & (pga['pos'] == 1)]['dg_id'])
    country = {}
    stats_path = os.path.join(args.logs_dir or '', 'pga_season_stats.csv')
    for src in [stats_path if os.path.exists(stats_path) else (RAW + 'pga_season_stats.csv' if args.download else None)]:
        if src:
            try:
                for r in pd.read_csv(src, usecols=['player', 'country']).itertuples():
                    country[K(r.player)] = r.country
            except Exception as ex:
                print('  season stats not loaded:', ex, file=sys.stderr)
    for k, r in owgr.items():
        country.setdefault(k, r['country'])

    # ---- pool
    pool = {}   # key -> dict

    def add(key, dg=None, name=None, why=''):
        if key in pool:
            pool[key]['why'].add(why)
            return
        dg = dg if dg is not None else key2dg.get(key)
        pool[key] = {'key': key, 'dg': dg, 'name': name or (pname.get(dg) if dg is not None else key), 'why': {why}}

    for k, r in status.items():
        add(k, name=r['player'], why='status')
    for k, (v, r) in adp_keys.items():
        add(k, name=(r['firstName'] + ' ' + r['lastName']).strip(), why='adp')
    recent = starts[starts['year'] >= 2025].groupby('dg_id').size()
    for k, r in qual.items():
        dg = key2dg.get(k)
        if dg is not None and recent.get(dg, 0) >= 5:
            add(k, name=r['player'], why='qualified')

    # ---- rookie priors from data: 2026 rookies' play rate at US full-field Scramble-type events
    ff_events = [h for ev in events if ecfg[ev]['kind'] == 'full' and not ecfg[ev].get('dpwt_cosanctioned') for h in ecfg[ev]['history']]
    played26 = pga[(pga['year'] == 2026) & pga['event_name'].isin(ff_events)].groupby('dg_id')['event_name'].nunique()
    ff26 = pga[(pga['year'] == 2026) & pga['event_name'].isin(ff_events)]['event_name'].nunique()
    n_all_year = pga.groupby(['dg_id', 'year']).size()
    prior_active = {dg for (dg, y), n in n_all_year.items() if y < 2026 and n >= ACTIVE_YEAR_MIN_STARTS}
    euro25 = starts[(starts['tour'] == 'euro') & (starts['year'] == 2025)].groupby('dg_id').size()
    rook = [dg for dg, n in n_all_year.xs(2026, level='year').items() if n >= ACTIVE_YEAR_MIN_STARTS and dg not in prior_active]
    rook_euro = [dg for dg in rook if euro25.get(dg, 0) >= 8]
    rook_us = [dg for dg in rook if dg not in rook_euro]
    rate = lambda L: float(np.mean([played26.get(dg, 0) / ff26 for dg in L])) if L else 0.6
    ROOKIE_RATE = {'us': rate(rook_us), 'euro': rate(rook_euro)}
    rook_skill = float(np.median([a[dg] for dg in rook if dg in a.index])) if rook else -10.0
    print('  2026 rookies: %d US-based (%.0f%% of full-field events), %d DP World based (%.0f%%); median rookie skill %.1f'
          % (len(rook_us), 100 * ROOKIE_RATE['us'], len(rook_euro), 100 * ROOKIE_RATE['euro'], rook_skill))

    # ---- per player history tables
    pga_hist = pga.groupby('dg_id')
    active_years = {}
    for (dg, y), n in pga.groupby(['dg_id', 'year']).size().items():
        if n >= ACTIVE_YEAR_MIN_STARTS:
            active_years.setdefault(dg, set()).add(y)
    played = {}   # (dg, raw event) -> {year: fin}
    for r in pga[['dg_id', 'event_name', 'year', 'fin', 'ud_pts']].itertuples(index=False):
        played.setdefault((r.dg_id, r.event_name), {})[r.year] = (r.fin, r.ud_pts)
    sig_years = pga[pga['event_name'].isin(SIGNATURE_HISTORY)].groupby(['dg_id', 'year'])['event_name'].apply(set)

    def ev_years(dg, ev):
        out = {}
        for h in ecfg[ev]['history']:
            out.update(played.get((dg, h), {}))
        return out

    ff_tot = {y: pga[(pga['year'] == y) & pga['event_name'].isin(ff_events)]['event_name'].nunique() for y in HISTORY_YEARS}

    def generic_rate(dg):
        yrs = active_years.get(dg, set())
        if not yrs:
            return None
        num = den = 0.0
        for y in yrs:
            n = sum(1 for h in ff_events if y in played.get((dg, h), {}))
            tot = ff_tot[y]
            num += YEAR_WEIGHT[y] * n / max(tot, 1)
            den += YEAR_WEIGHT[y]
        return num / den

    # typical full-field rate of golfers who were in the Signature tier in 2026 (6+ Signature starts)
    sig26 = [dg for (dg, y), evs in sig_years.items() if y == 2026 and len(evs) >= 6]
    TOP50_RATE = float(np.mean([played26.get(dg, 0) / ff26 for dg in sig26])) if sig26 else 0.4
    reg26 = [dg for dg, n in pga.query('year == 2026').groupby('dg_id').size().items()
             if n >= 15 and len(sig_years.get((dg, 2026), set())) < 4]
    NONSIG_RATE = float(np.mean([played26.get(dg, 0) / ff26 for dg in reg26])) if reg26 else 0.7
    odds = lambda x: x / max(1e-6, 1 - x)
    # half the observed gap on the log-odds scale: part of the gap is who these golfers are, not their status
    TIER_SHIFT = math.sqrt(odds(NONSIG_RATE) / odds(TOP50_RATE))
    print('  2026 Signature-tier golfers: %d, played %.0f%% of full-field Scramble events; other full-schedule members: %d, %.0f%% (odds shift x%.2f)'
          % (len(sig26), 100 * TOP50_RATE, len(reg26), 100 * NONSIG_RATE, TIER_SHIFT))
    n_all = starts.groupby(['dg_id', 'year']).size()
    pga_year_n = pga.groupby(['dg_id', 'year']).size()

    # ---- full-field choice model: event rates by status, then each golfer's lean vs his status peers
    def status_y(dg, y):
        return 'SIG' if sig_n5.get((dg, y), 0) >= SIG_STATUS_MIN else 'MEM'
    full_evs = [ev for ev in events if ecfg[ev]['kind'] == 'full']
    choice_rows = {}            # dg -> list of (ev, year, status that year, started)
    rate_ct = {}                # (ev, status) -> [starts, chances]
    for ev in full_evs:
        names = display_names(ev)
        for y in sorted(CHOICE_YEAR_WEIGHT):
            if not any((n, y) in ev_date.index for n in names) or y not in yr_n.index.get_level_values(1):
                continue
            for dg in yr_n.xs(y, level='year').index:
                if not on_tour(dg, y, names):
                    continue
                st, s_ = did_start(dg, y, names), status_y(dg, y)
                choice_rows.setdefault(dg, []).append((ev, y, s_, st))
                if y in HISTORY_YEARS and (s_ == 'SIG' or dg in tpc5.get(y, ())):     # MEM rate: exempt members (in that year's PLAYERS field)
                    c_ = rate_ct.setdefault((ev, s_), [0, 0])
                    c_[0] += st
                    c_[1] += 1
    RATE = {}
    for ev in full_evs:
        for s_ in ('SIG', 'MEM'):
            k_, n_ = rate_ct.get((ev, s_), [0, 0])
            RATE[(ev, s_)] = (k_ + 1.0) / (n_ + 2.0)
    print('  full-field start rate by 2027 event (Signature tier / exempt members, 2024-26 logs):')
    for ev in full_evs:
        print('    %-32s SIG %3.0f%% (n=%3d)   MEM %3.0f%% (n=%3d)' % (ev, 100 * RATE[(ev, 'SIG')], rate_ct.get((ev, 'SIG'), [0, 0])[1],
                                                                 100 * RATE[(ev, 'MEM')], rate_ct.get((ev, 'MEM'), [0, 0])[1]))
    DELTA, EPS, CH_DEN = {}, {}, {}
    for dg, rows_ in choice_rows.items():
        off = [logit(RATE[(ev, s_)]) for ev, y, s_, st in rows_]
        obs = [float(st) for ev, y, s_, st in rows_]
        w = [CHOICE_YEAR_WEIGHT.get(y, 0.0) for ev, y, s_, st in rows_]
        d_ = shrunk_offset(obs, off, w, CHOICE_SD_PLAYER)
        DELTA[dg] = d_
        by_ev = {}
        for i_, (ev, y, s_, st) in enumerate(rows_):
            by_ev.setdefault(ev, []).append(i_)
        for ev, ix in by_ev.items():
            EPS[(dg, ev)] = shrunk_offset([obs[i] for i in ix], [off[i] + d_ for i in ix], [w[i] for i in ix], CHOICE_SD_EVENT)
            CH_DEN[(dg, ev)] = sum(w[i] for i in ix)
    # home-country rate (Canadians at the RBC Canadian Open), measured
    dg_country = {dg: country.get(K(nm), '') for dg, nm in pname.items()}
    HOME_RATE = {}
    for ev in full_evs:
        for cty_ in ecfg[ev].get('country_boost', {}):
            k_ = n_ = 0
            for dg, rows_ in choice_rows.items():
                if dg_country.get(dg) == cty_:
                    for e_, y, s_, st in rows_:
                        if e_ == ev:
                            k_ += st
                            n_ += 1
            HOME_RATE[(ev, cty_)] = (k_ + 0.5) / (n_ + 1.0)
            print('  %s golfers at the %s: started %d of %d chances -> %.0f%%' % (cty_, ev, k_, n_, 100 * HOME_RATE[(ev, cty_)]))
    # Scottish-then-Open table
    scot_ev = next((ev for ev in full_evs if ecfg[ev].get('dpwt_cosanctioned')), None)
    open_ev = next((ev for ev in events if ecfg[ev].get('qual') == 'OPEN'), None)
    SCOT = {}
    if scot_ev and open_ev:
        sn, on = display_names(scot_ev), display_names(open_ev)
        ct = {}
        for y in dyears:
            if y - 1 not in dyears or not any((n, y) in ev_date.index for n in sn):
                continue
            for dg in yr_n.xs(y, level='year').index:
                if not on_tour(dg, y, sn):
                    continue
                k_ = (did_start(dg, y, on), did_start(dg, y - 1, sn))
                c_ = ct.setdefault(k_, [0, 0])
                c_[0] += did_start(dg, y, sn)
                c_[1] += 1
        for k_ in [(o, pv) for o in (True, False) for pv in (True, False)]:
            v_ = ct.get(k_, [0, 0])
            SCOT[k_] = (v_[0] + 1.0) / (v_[1] + 2.0)
            print('  Scottish Open | in Open field=%s, played Scottish the year before=%s: %d/%d -> %.0f%%' % (k_[0], k_[1], v_[0], v_[1], 100 * SCOT[k_]))
    # Signature attendance of golfers in the Signature tier, measured (Sentry excluded: full-field in 2027)
    k_ = n_ = 0
    for ev_name in SIGNATURE_HISTORY:
        if ev_name == 'The Sentry':
            continue
        for y in HISTORY_YEARS:
            if (ev_name, y) not in ev_date.index:
                continue
            for dg in sig_n5.xs(y, level='year').index if y in sig_n5.index.get_level_values(1) else []:
                st = (dg, y, ev_name) in started5
                if sig_n5[(dg, y)] - st >= SIG_STATUS_MIN:
                    k_ += st
                    n_ += 1
    sig_attend_prior = k_ / n_ if n_ >= 200 else SIG_ATTEND_PRIOR
    print('  Signature-tier attendance at Signature events 2024-26: %d/%d = %.1f%% (prior used for qualified golfers)' % (k_, n_, 100 * sig_attend_prior))

    # ---- assemble player records
    P = []
    for k, pl in pool.items():
        dg = pl['dg']
        st = status.get(k, {})
        fr = int(st['fedex_rank_2026']) if st.get('fedex_rank_2026') else None
        card = st.get('card_2027', '')
        q = qual.get(k, {})
        is_liv = dg is not None and liv_last.get(dg, 0) >= 2026 and not st
        returning = dg is not None and liv_last.get(dg, 0) >= 2024 and (bool(st) or pga_nonmajor_2026.get(dg, 0) >= 3)
        exempt = (fr is not None and fr <= 100) or (dg in winners) or q.get('TPC') == '1'
        if is_liv:
            tier = 'LIV'
        elif exempt:
            tier = 'T1'
        elif card:
            tier = 'T2'
        elif fr is not None and fr <= 125:
            tier = 'T3'
        elif fr is not None and fr <= 150:
            tier = 'T4'
        elif fr is not None:
            tier = 'T5'
        else:
            tier = 'T6'
        en, pn = (euro_n.get(dg, 0), pga_n.get(dg, 0)) if dg is not None else (0, 0)
        euro_share = en / (en + pn) if en + pn else 0.0
        cty = country.get(k, '')
        if dg is not None and dg in a.index:
            skill, n_w = float(a[dg]), float(wstarts.get(dg, 0))
        else:
            skill, n_w = rook_skill, 0.0
        g = generic_rate(dg) if dg is not None else None
        rookie = g is None
        base_rate = ROOKIE_RATE['euro'] if euro_share >= 0.4 else ROOKIE_RATE['us']
        if rookie:
            g = base_rate
        adj = []
        full_seasons = [y for y in HISTORY_YEARS if dg is not None and pga_year_n.get((dg, y), 0) >= 15]
        if not rookie and tier in ('T1', 'T2') and not full_seasons and not (fr is not None and fr <= 50):
            g = max(g, base_rate)          # newly carded (e.g. Koivun): plays like a rookie member, not like a part-timer
            adj.append('new member rate')
        sig26_n = len(sig_years.get((dg, 2026), set())) if dg is not None else 0
        shift = 1.0
        if fr is not None and fr <= 50 and dg is not None and sig26_n < 4 and not rookie:
            shift = 1.0 / TIER_SHIFT        # first year in the Signature tier: fewer full-field starts
            adj.append('moved up to the Signature tier')
        elif sig26_n >= 6 and (fr is None or fr > 50) and tier != 'LIV':
            shift = TIER_SHIFT              # lost Signature status: plays more full-field events
            adj.append('lost Signature status')
        act26 = n_all.get((dg, 2026), 0) if dg is not None else 0
        act25 = n_all.get((dg, 2025), 0) if dg is not None else 0
        activity = 1.0 if (act26 >= 3 or dg is None or rookie and tier in ('T1', 'T2')) else (0.35 if act26 + act25 >= 3 else 0.1)
        flags = []
        if rookie and tier in ('T1', 'T2', 'T3'):
            flags.append('new')
        if activity < 1:
            flags.append('inactive')
        if returning:
            flags.append('returning')
        if is_liv:
            flags.append('liv')
        if euro_share >= 0.3:
            flags.append('dpwt')
        if dg is None or n_w == 0:
            flags.append('no-data')
        status27 = 'SIG' if (q.get('SE') == '1' or (fr is not None and fr <= 50)) else 'MEM'
        P.append(dict(key=k, dg=dg, name=pl['name'], tier=tier, status27=status27, fedex=fr, card=card, q=q, skill=skill, n_w=n_w,
                      g=g, euro_share=euro_share, country=cty, flags=flags, rookie=rookie, activity=activity, adj=adj, shift=shift,
                      owgr=int(owgr[k]['rank']) if k in owgr else None, adp=adp_keys.get(k, (None,))[0]))

    zs = np.array([p['skill'] for p in P])
    mu, sd = float(np.mean(zs)), float(np.std(zs) or 1)

    # ---- local-tie bump (odds multiplier that fades with event history)
    tie_used = {}

    def tie_odds(p, ev, prior_share):
        t, c = TIE.get((p['key'], ev)), ecfg[ev]
        if not t or c['kind'] != 'full' or c.get('dpwt_cosanctioned') or p['tier'] == 'LIV':
            return 1.0
        if c.get('country_boost', {}).get(p['country'], 1.0) != 1.0:
            return 1.0      # the home-country boost already covers it (Canadians at the RBC Canadian Open)
        return 1.0 + (LOCAL_TIE_ODDS - 1.0) * prior_share

    def bump(x, m, p, ev):
        if m <= 1.0 or x <= 0:
            return x
        x0 = min(x, 0.995)
        o = x0 / (1 - x0) * m
        tie_used[(p['key'], ev)] = m
        return min(0.995, o / (1 + o))

    # ---- choice (willingness) for full-field events
    CHOICE_NOTE = {}

    def choice(p, ev, p_open=None):
        dg, c = p['dg'], ecfg[ev]
        if dg is not None and not p['rookie'] and dg in DELTA and (ev, p['status27']) in RATE:
            ch = sigmoid(logit(RATE[(ev, p['status27'])]) + DELTA[dg] + EPS.get((dg, ev), 0.0))
            # own-record layer (see CHOICE_STACK)
            own = [(y, st) for e_, y, s_, st in choice_rows[dg] if e_ == ev and y in HISTORY_YEARS]
            sw_ = sum(YEAR_WEIGHT[y] for y, st in own)
            so_ = sum(YEAR_WEIGHT[y] for y, st in own if st)
            rate_ = (so_ + 0.5) / (sw_ + 1.0)
            last = [st for y, st in own if y == max(HISTORY_YEARS)]
            pl_ = 1.0 if last and last[0] else 0.0
            sk_ = 1.0 if last and not last[0] else 0.0
            r1_ = 1.0 if ev in rounds.get('round1', []) else 0.0
            B_ = CHOICE_STACK
            ch = sigmoid(B_['b0'] + B_['model'] * logit(ch) + B_['own_rate'] * logit(rate_) * sw_ / (sw_ + 1.0)
                         + B_['r1_played'] * pl_ * r1_ + B_['r1_skipped'] * sk_ * r1_ + B_['played'] * pl_ + B_['skipped'] * sk_
                         + (RISER_R1_PLAYED if (r1_ and pl_ and p['status27'] == 'SIG'
                                                and sig_n5.get((dg, max(HISTORY_YEARS)), 0) < SIG_STATUS_MIN) else 0.0))
            note = []
            if c.get('dpwt_cosanctioned'):
                if p_open is not None and SCOT:
                    prev = did_start(dg, max(HISTORY_YEARS), display_names(ev))
                    t_ = p_open * SCOT[(True, prev)] + (1 - p_open) * SCOT[(False, prev)]
                    ch = sigmoid((1 - SCOTTISH_TABLE_WEIGHT) * logit(ch) + SCOTTISH_TABLE_WEIGHT * logit(t_))
                    if prev and p_open >= 0.5:
                        note.append('played Scottish %d, likely in The Open' % max(HISTORY_YEARS))
                if p['euro_share'] >= 0.3 or p['country'] in EUROPE:
                    ch = max(ch, 0.5 + 0.5 * p['euro_share'])
            home = HOME_RATE.get((ev, p['country']))
            if home is not None and p['tier'] in ('T1', 'T2', 'T3'):
                if home > ch:
                    note.append('home-country Open')
                ch = max(ch, home)
            ch = min(ch, 0.995)
            if note:
                CHOICE_NOTE[(p['key'], ev)] = ', '.join(note)
            den = CH_DEN.get((dg, ev), 0.0)
            ch = bump(ch, tie_odds(p, ev, HISTORY_SHRINK / (den + HISTORY_SHRINK)), p, ev)
            return ch, den
        # no season on tour in 2024-26 (rookies, newly carded, part-timers): rate-based path as before
        g = p['g']
        if c.get('dpwt_cosanctioned'):
            g = max(g, 0.5 + 0.5 * p['euro_share']) if p['euro_share'] >= 0.3 or p['country'] in EUROPE else g
        else:
            g = g * (1 - EURO_SKIP * p['euro_share'])
        g *= c.get('country_boost', {}).get(p['country'], 1.0)
        g = min(g, 1.0)
        if dg is None or p['rookie']:
            return bump(g, tie_odds(p, ev, 1.0), p, ev), 0
        yrs = active_years.get(dg, set()) | set(ev_years(dg, ev).keys())
        played_y = ev_years(dg, ev)
        num = sum(YEAR_WEIGHT[y] for y in yrs if y in played_y)
        den = sum(YEAR_WEIGHT[y] for y in yrs)
        ch = min(0.995, (num + HISTORY_SHRINK * g) / (den + HISTORY_SHRINK))
        if p['shift'] != 1.0 and not c.get('dpwt_cosanctioned'):
            o = ch / (1 - ch) * p['shift']
            ch = o / (1 + o)
        ch = bump(ch, tie_odds(p, ev, HISTORY_SHRINK / (den + HISTORY_SHRINK)), p, ev)
        return ch, den

    def sig_attend(p, ev):
        dg = p['dg']
        if dg is None:
            return sig_attend_prior
        hist = ev_years(dg, ev)
        num = den = 0.0
        for y in HISTORY_YEARS:
            if not any((h, y) in fsize.index for h in ecfg[ev]['history']):
                continue   # event did not exist that year (e.g. Cadillac before 2026)
            others = sig_years.get((dg, y), set()) - set(ecfg[ev]['history'])
            if len(others) >= 4:
                den += YEAR_WEIGHT[y]
                num += YEAR_WEIGHT[y] * (y in hist)
        return (num + SIG_ATTEND_K * sig_attend_prior) / (den + SIG_ATTEND_K)

    prob = {}   # (key, ev) -> (p, basis)
    for ev in sorted(events, key=lambda e_: ecfg[e_]['kind'] == 'full'):   # majors first: the Scottish uses The Open chance
        c = ecfg[ev]
        kind = c['kind']
        if kind == 'full':
            spots = c['field'] - c.get('reserved', 8)
            if c.get('dpwt_cosanctioned') and open_ev:
                ch = {p['key']: choice(p, ev, prob.get((p['key'], open_ev), (0.0, ''))[0])[0] for p in P}
            else:
                ch = {p['key']: choice(p, ev)[0] for p in P}
            if c.get('dpwt_cosanctioned'):
                # DP World Tour members fill their own half of the field
                for p in P:
                    if p['tier'] == 'LIV':
                        last = max(ev_years(p['dg'], ev), default=0) if p['dg'] is not None else 0
                        if last >= max(HISTORY_YEARS):
                            ch[p['key']] = LIV_SCOTTISH_PLAYED      # played it last year while on LIV
                        else:
                            ch[p['key']] = LIV_SCOTTISH if p['euro_share'] > 0 or p['country'] in EUROPE else 0.0
            for t in TIER_ORDER + ['LIV']:
                members = [p for p in P if p['tier'] == t]
                if c.get('dpwt_cosanctioned') and t == 'LIV':
                    for p in members:
                        prob[(p['key'], ev)] = (ch[p['key']], 'DPWT member (LIV), played in %d' % max(HISTORY_YEARS) if ch[p['key']] == LIV_SCOTTISH_PLAYED else 'DPWT member (LIV)')
                    continue
                demand = sum(ch[p['key']] for p in members)
                fill = min(1.0, spots / demand) if demand > 0 else 0.0
                fill = min(fill, TIER_MAX[t])
                for p in members:
                    v = ch[p['key']] * fill
                    if c.get('dpwt_cosanctioned') and t in ('T4', 'T5', 'T6') and p['euro_share'] >= 0.5:
                        v = ch[p['key']]     # DP World Tour members get in through the DPWT allocation
                    prob[(p['key'], ev)] = (v, 'full field: ' + TIER_LABEL[t] + (' + ' + CHOICE_NOTE[(p['key'], ev)] if (p['key'], ev) in CHOICE_NOTE else ''))
                    spots -= v
                spots = max(spots, 0)
        else:
            assigned = 0.0
            cands = {}
            for p in P:
                q = p['q']
                is_q = q.get(c['qual']) == '1'
                if kind == 'signature' and c.get('fedex_extra_max') and p['fedex'] and p['fedex'] <= c['fedex_extra_max']:
                    is_q = True
                if p['tier'] == 'LIV' and kind != 'major':
                    prob[(p['key'], ev)] = (0.0, 'LIV')
                    continue
                if is_q:
                    v = sig_attend(p, ev) if kind == 'signature' else ATTEND[kind]
                    prob[(p['key'], ev)] = (v, 'qualified')
                    assigned += v
                    continue
                ol = c.get('owgr_likely')
                if ol and p['owgr'] and p['owgr'] <= ol['max_rank'] and p['tier'] != 'LIV':
                    v = ol['prob'] * ATTEND['major']
                    prob[(p['key'], ev)] = (v, 'likely (OWGR %d)' % p['owgr'])
                    assigned += v
                    continue
                tw = (OPEN_TIER_W_MAJOR if kind == 'major' else OPEN_TIER_W)[p['tier']]
                if tw <= 0:
                    prob[(p['key'], ev)] = (0.0, 'not qualified')
                    continue
                z = (p['skill'] - mu) / sd
                been = 1.0 + 0.5 * min(1, len(ev_years(p['dg'], ev))) if p['dg'] is not None else 1.0
                cands[p['key']] = tw * math.exp(SKILL_GAMMA * z) * max(p['g'], 0.2) * been
            if 'open_spots' in c:
                spots = c['open_spots']
            else:
                tour_spots = c.get('tour_spots', c['field'] - c.get('reserved', 1))
                spots = max(tour_spots - assigned, 2)
            got = fill_open(cands, spots, OPEN_CAP[kind])
            for kk in cands:
                prob[(kk, ev)] = (got.get(kk, 0.0), 'must qualify in-season')

    # ---- health haircut, overrides, announced fields
    act = {p['key']: p['activity'] for p in P}
    for kk in list(prob):
        v, basis = prob[kk]
        prob[kk] = ((v * HEALTH if basis != 'qualified' else v) * act.get(kk[0], 1.0), basis)
    field_note = None
    try:
        uf_src = args.upcoming_field or (os.path.join(args.logs_dir, 'upcoming_field.csv') if args.logs_dir and os.path.exists(os.path.join(args.logs_dir, 'upcoming_field.csv')) else RAW + 'upcoming_field.csv')
        uf = pd.read_csv(uf_src)
        uf_ev = str(uf['event_name'].iloc[0])
        uf_start = str(uf['date_start'].iloc[0])
        target = next((ev for ev in events if uf_ev in ecfg[ev]['history'] or uf_ev == ev), None)
        if target and uf_start.startswith(str(sched['season'])):
            in_field = {K(n) for n in uf['player_name']}
            for p in P:
                prob[(p['key'], target)] = (0.98 if p['key'] in in_field else 0.0, 'announced field')
            field_note = '%s field applied (%d players)' % (target, len(in_field))
        else:
            field_note = 'upcoming_field.csv is %s (%s): not a %s Scramble event, ignored' % (uf_ev, uf_start, sched['season'])
    except Exception as ex:
        field_note = 'upcoming field not loaded: %s' % ex
    print('  ' + field_note)
    for r in overrides:
        kk, ev = K(r['player']), r['event'].strip()
        if ev not in ecfg:
            print('  override event not found:', ev, file=sys.stderr)
            continue
        if kk not in pool:
            print('  override player not in pool:', r['player'], file=sys.stderr)
            continue
        prob[(kk, ev)] = (float(r['prob']), 'override: ' + r.get('source', ''))

    # ---- five-year display history (2022-2026), separate from the 2024-26 model history
    held_codes = {}   # ev -> string of 5 chars, '1' if the event was played that year ('?' if that year's log did not load)
    for ev in events:
        code = ''
        for y in DISPLAY_HISTORY_YEARS:
            if y not in dyears:
                code += '?'
            else:
                code += '1' if any(y in dheld.get(n, ()) for n in display_names(ev)) else '0'
        held_codes[ev] = code

    def display_hist(dg, ev):
        """5 results joined by '|': fin_text if he started, '-' if he could have played but did not, '~' if he could
        not have (not on tour / not eligible that year, see could_play), '' if the event was not held that year."""
        res = {}
        if dg is not None:
            for n in display_names(ev):
                res.update(dplayed.get((dg, n), {}))
        out = []
        for i, y in enumerate(DISPLAY_HISTORY_YEARS):
            if held_codes[ev][i] != '1':
                out.append('')
            elif y in res:
                out.append(res[y].replace('|', ''))
            elif dg is not None and could_play(dg, y, ev, display_names(ev)):
                out.append('-')
            else:
                out.append('~')
        return '|'.join(out)

    # ---- output
    out_players = []
    for p in P:
        probs, pts, hist, basis, lt, hist5, fc = [], [], [], [], {}, [], []
        for i, ev in enumerate(events):
            v, bs = prob.get((p['key'], ev), (0.0, ''))
            if (p['key'], ev) in TIE:
                lt[str(i)] = TIE[(p['key'], ev)][1]
            if tie_used.get((p['key'], ev), 1.0) > 1.0 and bs.startswith('full field'):
                bs += ' + local tie'
            fca = FC.get((p['dg'], ev), 0.0) if p['dg'] is not None else 0.0
            per = max(MIN_PTS_PER_START, p['skill'] + B[ev] + fca)
            fc.append(round(fca, 1))
            probs.append(round(v, 3))
            pts.append(round(v * per, 1))
            h = ev_years(p['dg'], ev) if p['dg'] is not None else {}
            hist.append(' '.join("'%d %s" % (y % 100, h[y][0]) for y in sorted(h)))
            hist5.append(display_hist(p['dg'], ev))
            basis.append(bs)
        tot = sum(pts)
        if tot <= 0 and p['adp'] is None:
            continue
        out_players.append({
            'name': p['name'], 'key': p['key'], 'dg': int(p['dg']) if p['dg'] is not None else None,
            'tier': p['tier'], 'fedex': p['fedex'], 'card': p['card'], 'owgr': p['owgr'], 'country': p['country'],
            'flags': p['flags'], 'ppStart': round(p['skill'] + float(np.mean(list(B.values()))), 1),
            'adj': p['adj'], 'skill': round(p['skill'], 1), 'nStarts': round(p['n_w'], 1), 'euroShare': round(p['euro_share'], 2),
            'p': probs, 'x': pts, 'h': hist, 'b': basis, 'h5': hist5, **({'lt': lt} if lt else {}),
            **({'fc': fc} if any(fc) else {}),
            **({'form': round(float(FORM.loc[p['dg'], 'mean']), 1)} if p['dg'] is not None and p['dg'] in FORM.index else {})})
    out_players.sort(key=lambda r: -sum(r['x']))
    meta = {
        'season': sched['season'], 'built': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
        'history_years': HISTORY_YEARS, 'year_weights': YEAR_WEIGHT,
        'display_history_years': DISPLAY_HISTORY_YEARS, 'display_history_held': held_codes,
        'display_history_rule': ('Starts counts only seasons he could have played: full-field events and THE PLAYERS need %d+ PGA TOUR '
                                 'starts that season with starts before and after the event week; Signature events need %d+ other '
                                 'Signature starts that season; majors need %d+ other majors that season. A season he started '
                                 'always counts. Other seasons show n/e.' % (ON_TOUR_MIN_STARTS, SIG_TIER_OTHERS, MAJOR_OTHERS)),
        'choice_rates': {ev: {'SIG': round(RATE[(ev, 'SIG')], 3), 'MEM': round(RATE[(ev, 'MEM')], 3)} for ev in full_evs},
        'rookie_rates': {k: round(v, 3) for k, v in ROOKIE_RATE.items()}, 'field_note': field_note,
        'scoring': 'Underdog 2027: hole scores + bogey-free rounds + estimated consecutive birdie/bogey bonuses + finish points',
        'event_level': {ev: round(B[ev], 1) for ev in events},
        'field': {ev: ecfg[ev]['field'] for ev in events},
        'form_course': {'form_window': FORM_WINDOW, 'form_coef': FORM_COEF, 'course_coef': COURSE_COEF,
                        'course_shrink': COURSE_SHRINK, 'cap_pts_per_start': FORM_COURSE_CAP, 'event_course': EV_COURSE},
        'local_ties': {'max_miles': LOCAL_TIE_MAX_MI, 'odds': LOCAL_TIE_ODDS,
                       'golfers_with_locations': len(ties), 'pairs_within_max': len(TIE), 'bumped': len(tie_used)},
        'venues': {ev: ecfg[ev].get('venue', '') for ev in events},
        'expected_pool_starts': {ev: round(sum(prob.get((p['key'], ev), (0, ''))[0] for p in P), 1) for ev in events},
    }
    out = {'meta': meta, 'rounds': rounds, 'events': events,
           'kinds': {ev: ecfg[ev]['kind'] for ev in events}, 'players': out_players}
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(out, f, separators=(',', ':'), ensure_ascii=False)
    print('Wrote %s: %d players, %.0f KB' % (args.out, len(out_players), os.path.getsize(args.out) / 1024))
    print('Expected pool starts per event vs field:')
    for ev in events:
        print('  %-32s %-9s field %3d  pool starts %5.1f  scoring level %+.1f' % (ev, ecfg[ev]['kind'], ecfg[ev]['field'], meta['expected_pool_starts'][ev], B[ev]))
    unmatched = [k for k, v in pool.items() if v['dg'] is None]
    print('Pool golfers with no log history:', len(unmatched), sorted(pool[k]['name'] for k in unmatched)[:80])


pga_regulars = []
if __name__ == '__main__':
    main()
