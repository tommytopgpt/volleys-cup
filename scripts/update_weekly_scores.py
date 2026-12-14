#!/usr/bin/env python3
"""Archive finalized regular-season scores and reconcile with ESPN standings."""
import json
from pathlib import Path
from decimal import Decimal
from update_espn import fetch as fetch_standings
from update_matchups import fetch, team_id_map, LEAGUE_ID, SEASON

def cents(value):
    n = Decimal(str(value))
    if not n.is_finite():
        raise ValueError("Nonfinite score")
    return int(round(n * 100))

def main():
    mapping = team_id_map(json.loads(Path("data/rosters.json").read_text()))
    records = {int(t["id"]): t["record"]["overall"] for t in fetch_standings()["teams"]}
    if set(records) != set(mapping):
        raise ValueError("Team mapping mismatch")
    weeks = {int(r["wins"])+int(r["losses"])+int(r.get("ties",0)) for r in records.values()}
    if len(weeks)!=1 or not 1<=next(iter(weeks))<=14:
        raise ValueError("Standings not finalized")
    last = weeks.pop()
    rows = []
    totals = {i:[0,0] for i in mapping}
    for week in range(1,last+1):
        payload = fetch(["mMatchupScore"], week)
        matches = [m for m in payload["schedule"] if int(m["matchupPeriodId"])==week]
        seen = set()
        if len(matches)!=6:
            raise ValueError(f"Week {week}: expected six matchups")
        for m in matches:
            h,a = m["home"],m["away"]
            hi,ai = int(h["teamId"]),int(a["teamId"])
            hp,ap = cents(h["totalPoints"]),cents(a["totalPoints"])
            expected = "HOME" if hp>ap else "AWAY" if ap>hp else "TIE"
            if m.get("winner") != expected:
                raise ValueError(f"Week {week}: unfinished or inconsistent matchup")
            for i,j,p,q in ((hi,ai,hp,ap),(ai,hi,ap,hp)):
                if i in seen or i not in mapping:
                    raise ValueError("Duplicate or unknown team")
                seen.add(i)
                totals[i][0]+=p
                totals[i][1]+=q
                rows.append(dict(week=week,espn_team_id=i,**mapping[i],opponent_gm_id=mapping[j]["gm_id"],points=p/100,points_against=q/100))
        if seen!=set(mapping):
            raise ValueError("Incomplete week")
    for i,(pf,pa) in totals.items():
        if abs(pf-cents(records[i]["pointsFor"]))>2 or abs(pa-cents(records[i]["pointsAgainst"]))>2:
            raise ValueError(f"Season totals do not reconcile for team {i}")
    path=Path("data/weekly_scores.json")
    if path.exists() and json.loads(path.read_text())["through_week"]>last:
        raise ValueError("Refusing archive regression")
    out=dict(schema_version=1,league_id=LEAGUE_ID,season=SEASON,through_week=last,source="ESPN finalized regular-season matchups",scores=sorted(rows,key=lambda r:(r["week"],r["gm_id"])))
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    tmp.replace(path)
    print("Highest score:",max(rows,key=lambda r:r["points"]))
if __name__=="__main__":
    main()
