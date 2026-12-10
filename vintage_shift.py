"""Offline F01 comparison of dated survey slices; not traffic monitoring."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html import escape
import json
import math
import re
from statistics import mean, median
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

UTC=timezone.utc
VERSION='f01-retrospective-shift-4'
WEEKDAYS=('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')
NYC_SOURCE='https://data.cityofnewyork.us/Transportation/Automated-Traffic-Volume-Counts/7ym2-wayt/data'
STRATA_REQUIRED=120
WEEKDAY_REQUIRED=12
DAYPART_REQUIRED=14
DAYPARTS=tuple((i,i+6,f'{i:02}:00–{i+5:02}:59') for i in range(0,24,6))
FIXTURE_DAYS=(28,14)


def controlled():
    start=datetime(2025,1,6,tzinfo=UTC)
    clock={'timezone':'UTC','timestamp_basis':'utc'}
    sites=('Study-A','Study-B','Study-C','Study-D','Study-E','Study-F')
    metas={s:{'id':s,**clock} for s in sites}
    frames=[]
    for j,n in enumerate(FIXTURE_DAYS):
        data={}
        for s in sites:
            d={}
            for i in range(n*24):
                t=start+timedelta(hours=i+24*sum(FIXTURE_DAYS[:j]))
                y=100+4*t.hour+10*(t.weekday()<5)+2*((t.date()-start.date()).days//7%2)
                if j==1 and s=='Study-B': y=y*13//10
                if j==1 and s=='Study-C' and i>=24: continue
                if j==1 and s=='Study-D':
                    # Move equal counts between two disjoint groups of eight hours per day.
                    y+=100 if t.hour<8 else -100 if 15<=t.hour<23 else 0
                if s=='Study-E' and t.weekday()>=5: continue
                if s=='Study-F' and t.hour<6: continue
                if j==1 and s in ('Study-E','Study-F'):
                    y=y*14//10
                d[t]=(y,'observed')
            data[s]=d
        serial=[(s,t.isoformat(),y,k) for s,d in data.items() for t,(y,k) in d.items()]
        frames.append((dict(id='fixture',units='motor vehicles per hour',raw_sha256=fingerprint(serial),
                            native_resolution='hourly',withheld_civil_quarters=0),metas,data))
    return tuple(frames)


def fingerprint(value):
    return sha256(json.dumps(value,sort_keys=True,allow_nan=False,separators=(',',':')).encode()).hexdigest()


def day(x):
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',x): raise ValueError('Use date format YYYY-MM-DD')
    return date.fromisoformat(x)


def wall_range(data,metas):
    days=[t.astimezone(ZoneInfo(metas[s]['timezone'])).date() for s,values in data.items() for t in values]
    if not days: raise ValueError('Source has no dated hourly records')
    return min(days),max(days)


def site_profile(rows,meta,start,end):
    clock=ZoneInfo(meta['timezone'])
    records=defaultdict(list); days=defaultdict(int); skips=defaultdict(int)
    for t,(v,status) in sorted(rows.items()):
        local=t.astimezone(clock); d=local.date()
        if not start<=d<=end: continue
        days[d]+=1
        naive=local.replace(tzinfo=None)
        a,b=(naive.replace(tzinfo=clock,fold=f).utcoffset() for f in (0,1))
        if a!=b: skips['ambiguous']+=1; continue
        if v is None or status!='observed': skips[status]+=1; continue
        records[(d.weekday(),local.hour)].append((d,v))
    return records,days,skips


def compare(frames,choices):
    (src1,ma,da),(src2,mb,db)=frames
    for k in ('id','units','native_resolution'):
        if src1.get(k)!=src2.get(k):
            raise ValueError('Source family, units and original bin resolution must match')
    if src1['raw_sha256']==src2['raw_sha256']: raise ValueError('Two distinct snapshots are required')
    if src1.get('id')=='nyc-dot' and any(
        m['timezone']!='America/New_York' or m['timestamp_basis']!='local_wall' for m in (*ma.values(),*mb.values())):
        raise ValueError('NYC snapshot local-clock conventions must match the archive')
    ranges=wall_range(da,ma),wall_range(db,mb)
    lims=[]
    for i,rng in enumerate(ranges):
        i=str(i+1)
        a=day(choices.get('start'+i,rng[0].isoformat())); b=day(choices.get('end'+i,rng[1].isoformat()))
        if not rng[0]<=a<=b<=rng[1]: raise ValueError('Each date range must stay inside its own archive window')
        if (b-a).days>=42: raise ValueError('Choose no more than 42 calendar days per source')
        lims.append((a,b))
    (start1,end1),(start2,end2)=lims
    if end1>=start2: raise ValueError('Baseline dates must end strictly before held-out evaluation begins')
    threshold=choices.get('threshold','20')
    if not re.fullmatch(r'[0-9]{1,2}',threshold) or not 5<=int(threshold)<=75:
        raise ValueError('Review threshold must be a whole percent from 5 to 75')
    threshold=int(threshold)
    matches=[]; refused=[]
    for s in sorted(da.keys() & db.keys()):
        if any(ma[s].get(k)!=mb[s].get(k) for k in ('timezone','timestamp_basis')) or (
              ma[s].get('borough') and mb[s].get('borough') and ma[s]['borough']!=mb[s]['borough']):
            refused.append(s); continue
        matches.append(s)
    sites=[]
    for s in matches:
        p1,d1,m1=site_profile(da[s],ma[s],start1,end1)
        p2,d2,m2=site_profile(db[s],mb[s],start2,end2)
        # Fit earliest two earlier dates per weekday/hour. Require two additional
        # earlier dates for calibration and two held-out dates. No same-day reuse.
        usable=sorted(k for k in p1.keys() & p2.keys() if len(p1[k])>=4 and len(p2[k])>=2)
        row={'station':s,'earlier_dates':len(d1),'later_dates':len(d2),
             'earlier_hours':sum(map(len,p1.values())),'later_hours':sum(map(len,p2.values())),
             'earlier_skipped_hours':sum(m1.values()),'later_skipped_hours':sum(m2.values()),
             'earlier_named_start':min(d1).isoformat() if d1 else None,'earlier_named_end':max(d1).isoformat() if d1 else None,
             'later_named_start':min(d2).isoformat() if d2 else None,'later_named_end':max(d2).isoformat() if d2 else None,
             'matched_weekday_hour_keys':len(p1.keys() & p2.keys()),
             'eligible_strata':len(usable),'heldout':0,'evidence':None}
        row['weekday_support']=[]
        for weekday,label in enumerate(WEEKDAYS):
            def count_days(p): return len({d for (wd,_),vals in p.items() if wd==weekday for d,_ in vals})
            row['weekday_support'].append(dict(weekday=label,earlier=count_days(p1),later=count_days(p2),
                paired=sum(wd==weekday for wd,_ in p1.keys() & p2.keys()),qualified=sum(wd==weekday for wd,_ in usable)))
        row['earlier_absent_dates']=(end1-start1).days+1-len(d1)
        row['later_absent_dates']=(end2-start2).days+1-len(d2)
        row['daypart_support']=[dict(daypart=label,qualified=sum(lo<=h<hi for _,h in usable)) for lo,hi,label in DAYPARTS]
        weekday_gaps=[x['weekday'] for x in row['weekday_support'] if x['qualified']<WEEKDAY_REQUIRED]
        daypart_gaps=[x['daypart'] for x in row['daypart_support'] if x['qualified']<DAYPART_REQUIRED]
        row['admission']=dict(minimum_total_strata=STRATA_REQUIRED,minimum_per_weekday=WEEKDAY_REQUIRED,
                             minimum_per_six_hour_block=DAYPART_REQUIRED,weekday_gaps=weekday_gaps,
                             daypart_gaps=daypart_gaps,admitted=len(usable)>=STRATA_REQUIRED and not weekday_gaps and not daypart_gaps)
        if not row['admission']['admitted']:
            row['notice']='Insufficient supported weekday-hour coverage: threshold decision and evaluation withheld.'
            if not row['matched_weekday_hour_keys']:
                row['limiting_reason']='No same weekday-hour observed in both dates'
            elif len(usable)<STRATA_REQUIRED:
                row['limiting_reason']='Matched hours exist, but too few repeat on four earlier and two later dates'
            else:
                gaps=[]
                if weekday_gaps: gaps.append('weekday breadth: '+', '.join(weekday_gaps))
                if daypart_gaps: gaps.append('time-of-day breadth: '+', '.join(daypart_gaps))
                row['limiting_reason']='Enough matched hours in total, but inadequate '+ '; '.join(gaps)
        else:
            fit={k:median(v for _,v in p1[k][:2]) for k in usable}
            h=defaultdict(list)
            for key in usable: h[key[1]].extend(v for _,v in p1[key][:2])
            by_hour={k:median(v) for k,v in h.items()}
            cal=sorted(abs(v-fit[k]) for k in usable for _,v in p1[k][2:])
            radius=cal[min(len(cal),math.ceil(.90*(len(cal)+1)))-1]
            # One equally weighted median per supported clock stratum, not a
            # sample-volume-weighted aggregation across week schedules.
            old=sum(fit.values())
            later_profile={k:median(v for _,v in p2[k]) for k in usable}
            new=sum(later_profile.values())
            errors=[(abs(v-fit[k]),abs(v-by_hour[k[1]])) for k in usable for _,v in p2[k]]
            percent=None if old<=0 else 100*(new-old)/old
            # Total variation targets redistribution rather than scaling. A uniform
            # increase/decrease without changing proportions gives zero shape shift.
            shape=(None if old<=0 or new<=0 else
                   50*math.fsum(abs(later_profile[k]/new-fit[k]/old) for k in usable))
            level_review=None if percent is None else abs(percent)>=threshold
            shape_review=None if shape is None else shape>=threshold
            row['heldout']=len(errors)
            row['evidence']=dict(anchor_sum=old,heldout_stratum_median_sum=new,clock_profile_change_pct=percent,
                share_redistribution_pct=shape,level_review=level_review,redistribution_review=shape_review,
                cal_count=len(cal),heldout_mae_weekday_hour=mean(e[0] for e in errors),
                heldout_mae_hour_only=mean(e[1] for e in errors),
                historical_residual_radius=radius,covered=sum(e[0]<=radius for e in errors))
            if percent is None: row['notice']='Baseline level zero; percent threshold decision withheld.'
            elif level_review or shape_review: row['notice']='Historical difference met the selected review threshold; investigate comparability.'
            else: row['notice']='Historical difference did not meet the selected review threshold; not evidence of equivalence.'
        sites.append(row)
    return {'version':VERSION,'kind':'controlled' if src1['id']=='fixture' else 'archive',
            'controls':{k:v for i,pair in enumerate(lims,1) for k,v in
                        ((f'start{i}',pair[0].isoformat()),(f'end{i}',pair[1].isoformat()))}|{'threshold':str(threshold)},
            'sources':[dict(sha256=x['raw_sha256'],dates=[d.isoformat() for d in b],groups=len(y),
                            acquired=x.get('snapshot_acquired_utc') or x.get('acquisition_date_declared'),
                            acquisition_kind='verified cache receipt' if x.get('snapshot_acquired_utc') else
                            'operator-declared acquisition date' if x.get('acquisition_date_declared') else 'authored fixture',
                            group_identity='exact request ID, segment ID and direction' if x.get('id')=='nyc-dot' else 'fictional station',
                            admitted_hours=sum(sum(v is not None and quality=='observed' for v,quality in t.values()) for t in y.values()),
                            quarters=x.get('raw_rows') or x.get('quarters'),scope=x.get('source_query'),
                            withheld_civil_quarters=x.get('withheld_civil_quarters',0)) for x,b,y in zip((src1,src2),ranges,(da,db))],
            'no_exact_overlap':[len(da.keys()-db.keys()),len(db.keys()-da.keys())],
            'incompatible':refused,'sites':sites}


def page(result,style,pin=None,error=None):
    esc=lambda v:escape(str(v),quote=True)
    top=('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
         f'<title>F01 | Dated survey comparison</title><style>{style}</style><main><p><a href="/">F01 · Traffic Count Workbench</a></p>'
          '<h1>Dated survey comparison</h1><nav><a href="/?view=shift&amp;study=archive">Verified local archive comparison</a> · '
          '<a href="/?view=shift&amp;study=controlled">Controlled benchmark</a></nav>'
          '<section><p>Retrospective motor vehicle counts only. Not current monitoring, an operational alert, congestion, or travel advice.</p></section>')
    if error: return top+(f'<section><h2>Comparison not available</h2><p role="alert">{esc(error)}</p>'
                         '<p>Use a verified earlier and later local archive. If no archives are available, '
                         '<a href="/?view=shift&amp;study=controlled">open the working controlled benchmark</a>. '
                         'An absent cache does not trigger a download.</p></section></main></html>')
    kind=result['kind']
    top+=f'<section><h2>{"Authored controlled benchmark" if kind=="controlled" else "NYC DOT archived survey slices"}</h2>'
    if kind=='archive':
        top+=f'<p><a href="{NYC_SOURCE}">NYC DOT Automated Traffic Volume Counts, dataset 7ym2-wayt</a>. '
        top+='Same survey request, segment, direction and documented operator clock only. No pooled network inference. Source publication dates and historical real-time availability are unknown.</p>'
        top+='<details><summary>Input schema and archive clock</summary><p>Projected CSV fields in order: <code>requestid,segmentid,direction,yr,m,d,hh,mm,vol</code>. The source cache also retains official borough scope. A valid hourly count sums all four observed quarter bins (00/15/30/45); missing, invalid, and ambiguous civil-clock records are excluded. The NYC civil-time basis is interpreted as America/New_York by the operator; the source does not certify this interpretation.</p></details>'
    else:
        top+='<p>Operator sees A/B/C labels only. Intended scenario conditions are disclosed after the comparison. No actual road data.</p>'
    for name,s in zip(('Earlier','Later'),result['sources']):
        top+=f'<p>{name}: {s["groups"]} groups · {s["dates"][0]} – {s["dates"][1]} · {s["withheld_civil_quarters"]} quarantined civil-time quarters'
        if s['acquired']: top+=f' · {esc(s["acquisition_kind"])}: {esc(s["acquired"])}'
        if s['quarters'] is not None: top+=f' · {s["quarters"]:,} source quarter rows'
        top+=f' · {s["admitted_hours"]:,} admitted hours'
        if s['scope']:
            scope=s['scope']
            top+=f' · scope {esc(scope["year"])}-{scope["month"]:02} ({esc(scope["borough"])})'
        top+=f' · SHA-256 <code>{s["sha256"]}</code></p>'
    only1,only2=result['no_exact_overlap']
    top+=f'<p>Earlier-only / later-only groups: {only1} / {only2}. Exact keys declined on clock/place consistency: {len(result["incompatible"])}.</p></section>'
    opts=result['controls']
    top+=f'<form action="/" method="get"><input type="hidden" name="view" value="shift"><input type="hidden" name="study" value="{kind}">'
    for key,label in (('start1','Earlier from'),('end1','Earlier through'),('start2','Later from'),('end2','Later through')):
        top+=f'<label for="{key}">{label}<input type="date" required id="{key}" name="{key}" value="{opts[key]}"></label>'
    top+=f'<label for="threshold">Historical review threshold (%)<input type="number" min="5" max="75" step="1" required id="threshold" name="threshold" value="{opts["threshold"]}"></label><button>Compare dated cohorts</button></form>'
    ref=urlencode({'view':'shift','study':kind,**opts,'pin':fingerprint(result)})
    top+=f'<p><a href="/?{esc(ref)}">{"Verified pinned comparison" if pin else "Bookmark exact comparison"}</a> · Link verifies identical source bytes, controls, and computed results on reopen.</p>'
    if not result['sites']:
        top+='<section><h2>No comparable groups</h2><p>None of the exact identifiers passed the compatibility checks.</p></section>'
    for r in result['sites']:
        top+=f'<section><h2>{esc(r["station"])}</h2><p><strong>{esc(r["notice"])}</strong></p>'
        top+=f'<p>Earlier: {r["earlier_hours"]} observed hours across {r["earlier_dates"]} civil dates ({esc(r["earlier_named_start"])} to {esc(r["earlier_named_end"])}); '
        top+=f'later: {r["later_hours"]} hours across {r["later_dates"]} dates ({esc(r["later_named_start"])} to {esc(r["later_named_end"])}). '
        top+=f'Unknown or ambiguous hours excluded: {r["earlier_skipped_hours"]} and {r["later_skipped_hours"]}. '
        top+=f'Exact weekday-hour matches: {r["matched_weekday_hour_keys"]}; adequately supported: {r["eligible_strata"]}/168.</p>'
        if reason:=r.get('limiting_reason'):
            top+=f'<p><strong>Why this result was withheld:</strong> {esc(reason)}.</p>'
        top+=f'<p>Selected calendar dates with no imported hours for this station: earlier {r["earlier_absent_dates"]}, later {r["later_absent_dates"]}. They are not zero traffic.</p>'
        top+='<div class="scroll" tabindex="0" aria-label="Weekday overlap and coverage table"><table>'
        top+=f'<caption>Weekday overlap · {esc(r["station"])}</caption><thead><tr><th scope="col">Weekday</th><th scope="col">Earlier observed dates</th><th scope="col">Later observed dates</th><th scope="col">Matched clock hours</th><th scope="col">Qualified clock hours</th></tr></thead><tbody>'
        for w in r['weekday_support']:
            top+=f'<tr><th scope="row">{w["weekday"]}</th><td>{w["earlier"]}</td><td>{w["later"]}</td><td>{w["paired"]}</td><td>{w["qualified"]}</td></tr>'
        top+='</tbody></table></div>'
        top+='<p><strong>Calendar admission:</strong> at least 120 total strata, 12 distinct clock hours per weekday, and 14 of 42 possible strata in every six-hour period across the week.</p>'
        top+='<p>Qualified by six-hour period: '+esc('; '.join(f'{x["daypart"]}: {x["qualified"]}/42' for x in r['daypart_support']))+'.</p>'
        if e:=r['evidence']:
            pct=e['clock_profile_change_pct']
            top+=f'<p>Matched total change: {"not defined" if pct is None else f"{pct:+.2f}%"}. '
            shape=e['share_redistribution_pct']
            top+=f'Share redistributed across matched weekday-hours: {"not defined" if shape is None else f"{shape:.2f}%"}. '
            flag=lambda x:'Unavailable' if x is None else 'threshold met' if x else 'threshold not met'
            top+=f'Total change review: {flag(e["level_review"])}; redistribution review: {flag(e["redistribution_review"])}. '
            top+=f'Prior clocks only; later {r["heldout"]} scored hours. '
            top+=f'Held-out MAE, weekday/hour vs hour-only: {e["heldout_mae_weekday_hour"]:.2f} vs {e["heldout_mae_hour_only"]:.2f} vehicles/hour. '
            top+=f'Historical residual-band half-width {e["historical_residual_radius"]:.2f}; {e["covered"]}/{r["heldout"]} later hours inside '
            top+=f'(prior calibration n={e["cal_count"]}, not a coverage guarantee).</p>'
        top+='</section>'
    top+='<section><h2>Protocol</h2><p>Local date × weekday/hour; missing is not zero. Require 4 earlier and 2 later dates for each supported weekday/hour and at least 120 of 168 strata, 12 per weekday, and 14 per six-hour period across weekdays. Fit the earliest two baseline occurrences; calibrate from remaining earlier occurrences. Compare equal-weight strata medians and identical supported later hours. Overall totals and distribution shape are separate. Shape is one-half the sum of differences in proportional clock shares in absolute value; undefined if either supported total is zero. Both use the selected historical review threshold. It is not a significance test, a prediction or an alert.</p></section>'
    if kind=='controlled':
        top+='<details><summary>Reveal authored benchmark conditions</summary><p>Study-A repeated the earlier process with two alternating weeks; Study-B multiplied later volumes by 1.30 rounded down; Study-C exposed one later date; Study-D moved 100 units from each of eight later-day hours to each of eight early-day hours, preserving the total. Study-E changes the volume but omits all weekends; Study-F changes the volume but omits all midnight-to-dawn periods. Both deliberately violate a coverage gate. Reference truth is not used in the comparison.</p></details>'
    return top+'</main></html>'
