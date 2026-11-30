#!/usr/bin/env python3
"""Read-only ESPN weekly fantasy matchups for Volleys Cup Monday Mowdowns.

Run from repository root:
    python scripts/update_matchups.py --probe   # validate without committing
    python scripts/update_matchups.py           # publish data/matchups.json
    python scripts/update_matchups.py --week 12  # explicitly inspect Week 12

Requires the existing, previously verified data/rosters.json ESPN-team-ID -> GM
mapping. Never uses renamed team strings or guesses team identity. Does not
change standings, player rosters, website or any ESPN data.
"""
import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request

LEAGUE_ID = 822887247
SEASON = 2026
NUM_TEAMS = 12
ROSTERS_PATH = Path('data/rosters.json')
OUTPUT_PATH = Path('data/matchups.json')
ENDPOINTS = (
    'https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}/segments/0/leagues/{league}',
    'https://fantasy.espn.com/apis/v3/games/ffl/seasons/{season}/segments/0/leagues/{league}',
)
ACTIVE_SLOTS = {0:'QB', 1:'TQB', 2:'RB', 3:'RB/WR', 4:'WR', 5:'WR/TE', 6:'TE',
                7:'OP', 16:'D/ST', 17:'K', 23:'FLEX'}


def fetch(views, week=None):
    pairs = [('view', v) for v in views]
    if week is not None:
        pairs += [('matchupPeriodId', str(week)), ('scoringPeriodId', str(week))]
    params = urllib.parse.urlencode(pairs)
    cookies = []
    for variable, cookie_name in (('ESPN_S2', 'espn_s2'), ('ESPN_SWID', 'SWID')):
        value = os.environ.get(variable, '').strip()
        if value:
            cookies.append(f'{cookie_name}={value}')
    headers = {'User-Agent':'Mozilla/5.0 (Volleys Cup read-only scoreboard)',
               'Accept':'application/json', 'Referer':'https://fantasy.espn.com/'}
    if cookies:
        headers['Cookie'] = '; '.join(cookies)
    failures = []
    for base in ENDPOINTS:
        url = base.format(season=SEASON, league=LEAGUE_ID) + '?' + params
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=28) as response:
                payload = json.load(response)
            if isinstance(payload, list):
                payload = payload[0] if len(payload) == 1 else None
            if not isinstance(payload, dict):
                raise ValueError('Expected ESPN league response object')
            if int(payload.get('id', LEAGUE_ID)) != LEAGUE_ID:
                raise ValueError('ESPN league ID mismatch')
            if int(payload.get('seasonId', SEASON)) != SEASON:
                raise ValueError('ESPN season ID mismatch')
            return payload
        except (urllib.error.URLError, ValueError, TimeoutError, KeyError, TypeError) as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403):
                raise RuntimeError('ESPN denied league access (401/403); check existing ESPN_S2/ESPN_SWID secrets or public league settings') from None
            failures.append(f'{type(exc).__name__}: {getattr(exc, "code", str(exc))}')
    raise RuntimeError('ESPN matchup fetch failed on both domains: ' + '; '.join(failures))


def team_id_map(rosters):
    if int(rosters.get('league_id', -1)) != LEAGUE_ID or int(rosters.get('season', -1)) != SEASON:
        raise ValueError('Previous roster snapshot is from a different ESPN league or year')
    teams = rosters.get('teams') or []
    if len(teams) != NUM_TEAMS:
        raise ValueError('Expected 12 previously verified roster teams')
    by_id = {}
    gm_ids = set()
    for entry in teams:
        team_id, gm_id = int(entry['espn_team_id']), int(entry['gm_id'])
        if team_id in by_id or gm_id in gm_ids:
            raise ValueError('Prior roster mapping has duplicate ESPN team IDs or GM IDs')
        gm_ids.add(gm_id)
        by_id[team_id] = {'gm_id':gm_id, 'team':str(entry['team'])}
    if len(by_id) != NUM_TEAMS:
        raise ValueError('Incomplete roster team-ID mapping')
    return by_id


def optional_points(value, field):
    if value is None:
        return None
    try:
        n = float(value)
    except (ValueError, TypeError):
        raise ValueError(f'{field} is not a number: {value!r}') from None
    if not math.isfinite(n):
        raise ValueError(f'{field} must be finite')
    return round(n, 2)


def player_scores(side):
    """Only report recorded scores; never infer whether an NFL game has started."""
    roster = side.get('rosterForCurrentScoringPeriod') or {}
    entries = roster.get('entries') or []
    if not isinstance(entries, list):
        return []
    players = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        slot = entry.get('lineupSlotId')
        try:
            slot = int(slot)
        except (TypeError, ValueError):
            continue
        if slot not in ACTIVE_SLOTS:
            continue
        pool = entry.get('playerPoolEntry') or {}
        pl = pool.get('player') or {}
        ident = entry.get('playerId') or pool.get('id') or pl.get('id')
        name = pl.get('fullName') or pool.get('fullName') or entry.get('fullName')
        if not name:
            continue
        actual = optional_points(pool.get('appliedStatTotal', entry.get('appliedStatTotal')), 'player points')
        pro_id = pl.get('proTeamId')
        players.append({'player_id': int(ident) if ident is not None else None,
                        'name':str(name), 'slot':ACTIVE_SLOTS[slot],
                        'pro_team_id':int(pro_id) if pro_id is not None else None,
                        'points':actual})
    players.sort(key=lambda p:(list(ACTIVE_SLOTS).index(next(k for k,v in ACTIVE_SLOTS.items() if v==p['slot'])),p['name']))
    return players


def read_matchups(payload, period):
    schedule = payload.get('schedule')
    if not isinstance(schedule, list):
        raise ValueError('ESPN response lacks schedule[]: mMatchupScore/mBoxscore data unavailable')
    result = []
    for matchup in schedule:
        if not isinstance(matchup, dict):
            continue
        try:
            which = int(matchup.get('matchupPeriodId'))
        except (TypeError, ValueError):
            continue
        if which != period:
            continue
        home, away = matchup.get('home'), matchup.get('away')
        if not isinstance(home,dict) or not isinstance(away,dict):
            continue
        try:
            home_id,away_id=int(home['teamId']),int(away['teamId'])
        except (KeyError,ValueError,TypeError):
            continue
        result.append({'matchup_id':matchup.get('id'),
                       'playoff_tier':str(matchup.get('playoffTierType') or 'UNKNOWN'),
                       'espn_winner':str(matchup.get('winner') or 'UNDECIDED'),
                       'home':{'espn_team_id':home_id,
                               'points':optional_points(home.get('totalPoints',home.get('totalPointsLive')),'home points'),
                               'live_points':optional_points(home.get('totalPointsLive'),'home live points'),
                               'projected_final_points':optional_points(home.get('totalProjectedPointsLive'),'home projected points'),
                               'players':player_scores(home)},
                       'away':{'espn_team_id':away_id,
                               'points':optional_points(away.get('totalPoints',away.get('totalPointsLive')),'away points'),
                               'live_points':optional_points(away.get('totalPointsLive'),'away live points'),
                               'projected_final_points':optional_points(away.get('totalProjectedPointsLive'),'away projected points'),
                               'players':player_scores(away)}})
    return result


def merge_boxscores(base_matches, box_matches):
    """Merge the more detailed boxscore on stable ESPN team IDs, not names."""
    by_team = {}
    for match in box_matches:
        for side in ('home', 'away'):
            team=match[side]
            by_team[team['espn_team_id']]=team
    for match in base_matches:
        for side in ('home', 'away'):
            current=match[side]
            source=by_team.get(current['espn_team_id'])
            if source is None:
                continue
            # Match by permanent ESPN team ID, even if views reverse home/away.
            if source['players']:
                current['players']=source['players']
            for field in ('points','live_points','projected_final_points'):
                if current[field] is None and source[field] is not None:
                    current[field]=source[field]


def build_snapshot(payload, rosters, week, timestamp=None, box_payload=None):
    by_id=team_id_map(rosters)
    matches=read_matchups(payload, week)
    if not matches:
        raise ValueError(f'ESPN returned no two-team matchups for Week {week}; refusing empty publication')
    if box_payload:
        try:
            detailed=read_matchups(box_payload,week)
        except ValueError:
            detailed=[]  # Boxscore view is optional; verified matchup totals remain useful.
        merge_boxscores(matches,detailed)
    seen=set()
    for m in matches:
        for side in ('home','away'):
            team=m[side]
            espn_id=team['espn_team_id']
            if espn_id not in by_id:
                raise ValueError(f'Unrecognized ESPN team ID {espn_id}: refusing to guess manager identity')
            if espn_id in seen:
                raise ValueError(f'ESPN team ID {espn_id} appeared twice in Week {week}')
            seen.add(espn_id)
            team.update(by_id[espn_id])
            # ESPN can return 0 for an unavailable pregame projection.
            if team['projected_final_points'] == 0:
                team['projected_final_points'] = None
    if week<=14 and (len(matches)!=6 or len(seen)!=NUM_TEAMS):
        raise ValueError(f'Week {week} has {len(matches)} matchups and {len(seen)} teams; expected 6 and 12')
    matches.sort(key=lambda m:(min(m['home']['espn_team_id'],m['away']['espn_team_id']), m['matchup_id'] if isinstance(m['matchup_id'],int) else 0))
    return {'schema_version':1,'league_id':LEAGUE_ID,'season':SEASON,'week':week,
            'source':'ESPN Fantasy API (read-only mMatchupScore/mBoxscore)',
            'captured_at_utc':(timestamp or datetime.now(timezone.utc)).isoformat(timespec='seconds').replace('+00:00','Z'),
            'matchup_count':len(matches),'teams_in_matchups':len(seen),
            'projections_note':'ESPN live team projections may be null or stale before games. No player kickoff status is inferred.',
            'matchups':matches}


def publish_if_changed(snapshot):
    if OUTPUT_PATH.exists():
        old=json.loads(OUTPUT_PATH.read_text(encoding='utf-8'))
        # Do not commit a new file solely because the capture time changed.
        without_timestamp=lambda x:{k:v for k,v in x.items() if k!='captured_at_utc'}
        if without_timestamp(old)==without_timestamp(snapshot):
            print('No changes in weekly matchup totals, projections or player boxscores; no commit needed.')
            return False
    OUTPUT_PATH.parent.mkdir(parents=True,exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(snapshot,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    print(f'Updated {OUTPUT_PATH} for Week {snapshot["week"]}: {snapshot["matchup_count"]} matchups.')
    return True


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe',action='store_true',help='Fetch and validate without publishing')
    parser.add_argument('--week',type=int,default=None,help='Optional specific fantasy week; otherwise ESPN current period')
    args=parser.parse_args()
    rosters=json.loads(ROSTERS_PATH.read_text(encoding='utf-8'))
    # Resolve week from ESPN, not local time or last-completed standings.
    status=fetch(('mStatus',))
    status_obj=status.get('status') or {}
    week=args.week or status_obj.get('currentMatchupPeriod') or status.get('scoringPeriodId')
    try:
        week=int(week)
    except (ValueError,TypeError):
        raise ValueError('ESPN did not provide a valid current matchup week') from None
    if not 1<=week<=18:
        raise ValueError(f'ESPN returned invalid matchup week: {week}')
    # Pull aggregate matchup scores first. Boxscores are requested separately so a
    # partial/unavailable boxscore cannot erase a valid league scoreboard.
    scoreboard=fetch(('mMatchupScore','mScoreboard'),week)
    box=None
    try:
        box=fetch(('mBoxscore','mLiveScoring'),week)
    except RuntimeError as e:
        print(f'Note: player boxscores unavailable, keeping verified team totals: {e}',file=sys.stderr)
    snapshot=build_snapshot(scoreboard,rosters,week,box_payload=box)
    print(f'Validated ESPN Week {week}: {snapshot["matchup_count"]} matchups, {snapshot["teams_in_matchups"]} recognized teams.')
    for m in snapshot['matchups']:
        h,a=m['home'],m['away']
        def fmt(t):
            p='?' if t['points'] is None else f'{t["points"]:.2f}'
            proj='' if t['projected_final_points'] is None else f' (proj {t["projected_final_points"]:.2f})'
            return f'{t["team"]} {p}{proj}'
        print(f'  {fmt(a)} @ {fmt(h)}')
    if args.probe:
        print('PROBE ONLY: no matchups file written or committed.')
    else:
        publish_if_changed(snapshot)

if __name__=='__main__':
    try:main()
    except Exception as exc:
        print('Matchup sync aborted safely:',str(exc),file=sys.stderr)
        sys.exit(1)
