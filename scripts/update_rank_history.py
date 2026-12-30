#!/usr/bin/env python3
"""Keep data/history/rank_history.csv: one daily snapshot per golfer of Underdog ADP and 925 Proj Rank.

The Risers & Fallers tab reads this file. Each refresh writes today's snapshot (Central Time date);
if the refresh runs again the same day, the newer run replaces that day's rows.

Columns: date,key,player,id,adp,proj_rank,proj_pts
  key        golfer name key, same normalization the page uses to match ADP to projections
  id         Underdog player id (blank if the golfer is not in the ADP export)
  adp        Underdog ADP (blank if the golfer has no ADP)
  proj_rank  overall Proj Rank: golfers ordered by season projected points, 1 = best
  proj_pts   season projected points

Usage:
  python scripts/update_rank_history.py                 # write/replace today's snapshot
  python scripts/update_rank_history.py --backfill      # rebuild past days from the repo's git history, then today
  python scripts/update_rank_history.py --date 2026-12-30
"""
import argparse, csv, io, json, os, re, subprocess, sys, unicodedata
from datetime import datetime, timezone
try:
    from zoneinfo import ZoneInfo
    CENTRAL = ZoneInfo('America/Chicago')
except Exception:   # no time zone database: Central is UTC-6 in winter, UTC-5 in summer
    CENTRAL = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HISTORY = os.path.join(ROOT, 'data', 'history', 'rank_history.csv')
PROJ = os.path.join(ROOT, 'data', 'projections.json')
ADP = os.path.join(ROOT, 'data', 'underdog_adp.csv')
ALIASES = os.path.join(ROOT, 'data', 'config', 'player_aliases.csv')
FIELDS = ['date', 'key', 'player', 'id', 'adp', 'proj_rank', 'proj_pts']

# Same aliases as the page (index.html playerAliases).
PAGE_ALIASES = {
    'eugeniolopezchacarra': 'eugeniochacarra', 'samstevens': 'samuelstevens', 'camdavis': 'camerondavis',
    'benjaminjames': 'benjames', 'zacharybauchou': 'zachbauchou', 'krisventura': 'kristofferventura',
    'johnkeefer': 'johnnykeefer', 'jaydentreyschaper': 'jaydenschaper', 'seonghyeonkim': 'shkim',
    'danielbrown': 'danbrown', 'seungtaeklee': 'stlee', 'angelayorafanegas': 'angelayora', 'seungyulnoh': 'synoh',
}


def _base_key(name):
    n = str(name or '').replace('(a)', '').strip()
    if ',' in n:
        last, first = n.split(',', 1)
        n = first.strip() + ' ' + last.strip()
    for a, b in (('\u00f8', 'o'), ('\u00d8', 'o'), ('\u00e6', 'ae'), ('\u00c6', 'ae'), ('\u00df', 'ss'),
                 ('\u0142', 'l'), ('\u0141', 'l'), ('\u0111', 'd')):
        n = n.replace(a, b)
    n = unicodedata.normalize('NFKD', n)
    n = ''.join(c for c in n if not unicodedata.combining(c)).lower()
    n = re.sub(r'\b(jr|sr|ii|iii|iv)\b\.?', ' ', n)
    return re.sub(r'[^a-z]', '', n)


def load_aliases(text=None):
    al = dict(PAGE_ALIASES)
    try:
        if text is None and os.path.exists(ALIASES):
            text = open(ALIASES, encoding='utf-8').read()
        if text:
            for r in csv.DictReader(io.StringIO(text)):
                a, c = _base_key(r.get('alias')), _base_key(r.get('canonical'))
                if a and c:
                    al[a] = c
    except Exception:
        pass
    return al


def make_keyer(aliases):
    def key(name):
        b = _base_key(name)
        return aliases.get(b, b)
    return key


def parse_adp(text, keyer):
    """key -> (adp or None, underdog id, display name). Keeps the better ADP if a name repeats."""
    out = {}
    if not text:
        return out
    for r in csv.DictReader(io.StringIO(text)):
        first, last = (r.get('firstName') or '').strip(), (r.get('lastName') or '').strip()
        if not first or not last:
            continue
        k = keyer(first + ' ' + last)
        raw = (r.get('adp') or '').strip()
        try:
            a = float(raw)
        except ValueError:
            a = None
        if a is not None and a >= 9999:
            a = None
        if k in out and out[k][0] is not None and (a is None or out[k][0] < a):
            continue
        out[k] = (a, (r.get('id') or '').strip(), first + ' ' + last)
    return out


def snapshot_rows(date, proj, adp_text, aliases):
    keyer = make_keyer(aliases)
    adp = parse_adp(adp_text, keyer)
    rows, used = [], set()
    for p in proj['players']:
        k = keyer(p['name'])
        used.add(k)
        a = adp.get(k)
        rows.append({'date': date, 'key': k, 'player': p['name'], 'id': a[1] if a else '',
                     'adp': a[0] if a else None, 'pts': sum(p.get('x') or []), '_order': len(rows)})
    # Golfers with an ADP that the projection file doesn't know are ranked last on the board (0 points).
    for k, (a, uid, name) in adp.items():
        if k in used or a is None:
            continue
        rows.append({'date': date, 'key': k, 'player': name, 'id': uid, 'adp': a, 'pts': 0.0, '_order': len(rows)})
    order = sorted(range(len(rows)), key=lambda i: (-rows[i]['pts'], rows[i]['_order']))
    for rank, i in enumerate(order, 1):
        rows[i]['proj_rank'] = rank
    return rows


def fmt(v, nd=1):
    if v is None or v == '':
        return ''
    s = ('%.' + str(nd) + 'f') % float(v)
    return s


def read_history(path=HISTORY):
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f))


def write_history(rows, path=HISTORY):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rows = sorted(rows, key=lambda r: (r['date'], int(r['proj_rank'] or 0)))
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f, lineterminator='\n')
        w.writerow(FIELDS)
        for r in rows:
            w.writerow([r['date'], r['key'], r['player'], r.get('id', ''), r['adp'] if isinstance(r['adp'], str) else fmt(r['adp']),
                        r['proj_rank'], r['proj_pts'] if isinstance(r.get('proj_pts'), str) else fmt(r['pts'])])
    os.replace(tmp, path)


def merge_day(history, date, rows):
    keep = [r for r in history if r['date'] != date]
    return keep + rows


def central_date(dt):
    if CENTRAL is not None:
        return dt.astimezone(CENTRAL).date()
    from datetime import timedelta
    u = dt.astimezone(timezone.utc)
    # US daylight saving: second Sunday of March to first Sunday of November
    y = u.year
    mar = datetime(y, 3, 8, 8, tzinfo=timezone.utc)
    while mar.weekday() != 6:
        mar += timedelta(days=1)
    nov = datetime(y, 11, 1, 7, tzinfo=timezone.utc)
    while nov.weekday() != 6:
        nov += timedelta(days=1)
    off = -5 if mar <= u < nov else -6
    return (u + timedelta(hours=off)).date()


def git(*args):
    return subprocess.check_output(['git', '-C', ROOT] + list(args), stderr=subprocess.DEVNULL)


def git_show(commit, *paths):
    for p in paths:
        try:
            return git('show', '%s:%s' % (commit, p)).decode('utf-8')
        except subprocess.CalledProcessError:
            continue
    return None


def backfill(today):
    """One snapshot per Central Time day from past commits of the projections and ADP files (latest commit of the day wins)."""
    log = git('log', '--reverse', '--format=%H %cI', '--', 'data/projections.json', 'projections.json',
              'data/underdog_adp.csv', 'underdog_adp.csv').decode().strip().splitlines()
    by_day = {}
    for line in log:
        if not line.strip():
            continue
        h, ts = line.split()
        day = central_date(datetime.fromisoformat(ts)).isoformat()
        if day >= today:
            continue   # today is written from the current files
        by_day[day] = h   # reverse order, so the last commit of the day wins
    out = {}
    for day, h in sorted(by_day.items()):
        pj = git_show(h, 'data/projections.json', 'projections.json')
        if not pj:
            continue
        adp_text = git_show(h, 'data/underdog_adp.csv', 'underdog_adp.csv')
        aliases = load_aliases(git_show(h, 'data/config/player_aliases.csv', 'player_aliases.csv'))
        out[day] = snapshot_rows(day, json.loads(pj), adp_text, aliases)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--backfill', action='store_true', help="rebuild earlier days from git history")
    ap.add_argument('--date', default=None, help='snapshot date (default: today, Central Time)')
    ap.add_argument('--history', default=HISTORY)
    args = ap.parse_args()

    today = args.date or central_date(datetime.now(timezone.utc)).isoformat()
    history = read_history(args.history)

    if args.backfill:
        past = backfill(today)
        have = {r['date'] for r in history}
        for day, rows in past.items():
            if day not in have:          # never overwrite a day that was already recorded
                history = merge_day(history, day, rows)
        print('Backfilled %d day(s) from git history: %s' % (len(past), ', '.join(sorted(past))))

    with open(PROJ, encoding='utf-8') as f:
        proj = json.load(f)
    adp_text = open(ADP, encoding='utf-8').read() if os.path.exists(ADP) else ''
    rows = snapshot_rows(today, proj, adp_text, load_aliases())
    history = merge_day(history, today, rows)
    write_history(history, args.history)
    days = sorted({r['date'] for r in history})
    print('History %s: %d rows, %d day(s) %s to %s, %.0f KB' % (os.path.relpath(args.history, ROOT), len(history), len(days),
                                                           days[0], days[-1], os.path.getsize(args.history) / 1024))


if __name__ == '__main__':
    main()
