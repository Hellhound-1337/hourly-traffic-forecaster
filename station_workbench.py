"""Offline multi-site hourly vehicle counts and rolling-origin replay."""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict, deque
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import math
from pathlib import Path
import re
import statistics
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import nyc_archive

HOUR=timedelta(hours=1)
UTC=timezone.utc
LIMIT=6*1024*1024
STATION_HEADER=('station_id','timestamp','vehicle_count','quality')
NYC_HEADER=('requestid','segmentid','direction','yr','m','d','hh','mm','vol')
NYC_SOURCE='https://data.cityofnewyork.us/Transportation/Automated-Traffic-Volume-Counts/7ym2-wayt/data'
QUALITY={'observed','estimated','missing','bad'}
MODELS=('persistence','day_naive','week_naive','seasonal_blend')
HORIZONS=(1,3,6,12,24)


def digest(b):
    return hashlib.sha256(b).hexdigest()


def utc_labels(civil,zone):
    return sorted({v.astimezone(UTC) for fold in (0,1)
                   if (v:=civil.replace(tzinfo=zone,fold=fold)).astimezone(UTC).astimezone(zone).replace(tzinfo=None)==civil})


def meta_from(data):
    out={}
    if not isinstance(data,list) or not 1<=len(data)<=32:
        raise ValueError('Metadata JSON must contain 1–32 stations')
    for m in data:
        if not isinstance(m,dict):
            raise ValueError('Each station must be a metadata object')
        code=m.get('id','')
        if not isinstance(code,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',code) or code in out:
            raise ValueError('Unique station ID required')
        label=m.get('label','')
        if not isinstance(label,str) or not label.strip() or len(label)>100:
            raise ValueError('Provide a station label (1–100 characters)')
        basis=m.get('timestamp_basis')
        if basis not in ('utc','local_offset','local_wall'):
            raise ValueError('Select utc, local_offset, or local_wall for each station')
        try:
            site_zone=ZoneInfo(m['timezone'])
        except (KeyError,ValueError,ZoneInfoNotFoundError,TypeError):
            raise ValueError('Use a valid IANA timezone (host timezone database required)') from None
        out[code]={'id':code,'label':label,'timezone':site_zone.key,'timestamp_basis':basis}
        if 'latitude' in m or 'longitude' in m:
            from station_map import declared
            out[code]['location']=declared(m.get('latitude'),m.get('longitude'))
    return out


def clock(s,meta):
    if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:00(?::00)?(?:Z|[+-]\d\d:\d\d)?',s):
        raise ValueError('Timestamp must be ISO-8601 and aligned to an hour')
    x=datetime.fromisoformat(s.replace('Z','+00:00'))
    z=ZoneInfo(meta['timezone'])
    basis=meta['timestamp_basis']
    if basis=='local_wall':
        if x.tzinfo:
            raise ValueError('Local-wall station expects no offset; choose local_offset for explicit folds')
        valid=utc_labels(x,z)
        if len(valid)!=1:
            raise ValueError('Ambiguous or nonexistent civil hour; supply a verified explicit offset or UTC series')
        return valid[0]
    if x.tzinfo is None:
        raise ValueError('Explicit offset required')
    if basis=='utc' and x.utcoffset()!=timedelta(0):
        raise ValueError('UTC station timestamps must have UTC offset')
    if basis=='local_offset' and x.astimezone(z).utcoffset()!=x.utcoffset():
        raise ValueError('Timestamp offset conflicts with the station IANA timezone')
    return x.astimezone(UTC)


def covalue(s):
    if re.fullmatch(r'[0-9]{1,7}',s):
        return int(s)
    return None


def dict_rows(raw,header):
    if not 0<len(raw)<=LIMIT:
        raise ValueError('CSV bytes missing or exceed 6 MiB')
    rd=csv.DictReader(io.StringIO(raw.decode('utf-8-sig'),newline=''),strict=True)
    if tuple(rd.fieldnames or ())!=header:
        raise ValueError('Unexpected CSV header or field order')
    for i,r in enumerate(rd):
        if i>=100000 or None in r or any(s is None for s in r.values()):
            raise ValueError('CSV exceeds row limit or has a malformed row')
        yield r


def station_rows(raw,metadata):
    m=meta_from(metadata)
    out=defaultdict(dict)
    for x in dict_rows(raw,STATION_HEADER):
        k=x['station_id']
        if k not in m:
            raise ValueError('Station missing from metadata')
        t=clock(x['timestamp'],m[k])
        quality=x['quality']
        if quality not in QUALITY:
            raise ValueError('Unexpected quality flag')
        y=covalue(x['vehicle_count'])
        if quality in ('observed','estimated') and y is None:
            raise ValueError('Observed/estimated row requires an integer nonnegative vehicle count')
        if quality in ('missing','bad') and x['vehicle_count']!='':
            raise ValueError('Missing/bad row must not contain a count')
        if t in out[k]:
            raise ValueError('Duplicate station UTC hour')
        out[k][t]=(y,quality)
    return m,out,{'native_resolution':'hourly','quarters':None,'withheld_civil_quarters':None}


def nyc_rows(raw,zone):
    if zone!='America/New_York':
        raise ValueError('NYC import requires explicit America/New_York interpretation')
    tz=ZoneInfo(zone)
    quarters=defaultdict(lambda:defaultdict(dict))
    lost=0
    known={}
    dates=defaultdict(set)
    total=0
    for r in dict_rows(raw,NYC_HEADER):
        request,segment,direction,*p=(r[k] for k in NYC_HEADER)
        if not re.fullmatch('[0-9]{1,12}',request) or not re.fullmatch('[0-9]{1,12}',segment) or not re.fullmatch('[A-Z]{1,8}',direction):
            raise ValueError('Invalid NYC request, segment or direction')
        k=f'{request}-{segment}-{direction}'
        if len(known)>=32 and k not in known:
            raise ValueError('NYC import exceeds 32 request/segment/direction groups; project permitted source first')
        label=f'Request {request} · segment {segment} {direction}'
        known[k]={'id':k,'label':label,'timezone':zone,'timestamp_basis':'local_wall'}
        y,m,d,h,v=map(int,p[:-1])
        if v not in (0,15,30,45):
            raise ValueError('Expected four exact quarter starts per clock hour')
        local=datetime(y,m,d,h,v)
        if local in dates[k]:
            raise ValueError('Duplicate NYC request/segment/direction quarter; isolate the source revision')
        dates[k].add(local); total+=1
        iso=utc_labels(local,tz)
        if len(iso)!=1:
            lost+=1; continue
        t=iso[0]-timedelta(minutes=v)
        value=covalue(p[-1])
        if value is None and p[-1] not in ('','-1'):
            raise ValueError('Invalid NYC quarter count')
        quarters[k][t][v]=value
    result=defaultdict(dict)
    for k,hours in quarters.items():
        for t,q in hours.items():
            v=[q.get(x) for x in (0,15,30,45)]
            result[k][t]=(None,'missing') if None in v else (sum(v),'observed')
    return known,result,{'native_resolution':'15-minute','quarters':total,'withheld_civil_quarters':lost}


def fixture():
    metas=[{'id':k,'label':name,'timezone':tz,'timestamp_basis':'local_offset'} for k,name,tz in
           (('north','Fictional north corridor','America/Chicago'),('harbor','Fictional harbor road','America/New_York'))]
    for m in metas:
        m.update(latitude=42.5 if m['id']=='north' else 40.7,longitude=-88.0 if m['id']=='north' else -72.8)
    out=io.StringIO(newline=''); csv_out=csv.writer(out)
    csv_out.writerow(STATION_HEADER)
    begin=datetime(2025,10,20,tzinfo=UTC)
    for j,m in enumerate(metas):
        zone=ZoneInfo(m['timezone'])
        for i in range(24*25):
            x=(begin+i*HOUR).astimezone(zone)
            val=150+85*((7<=x.hour<=9) or (15<=x.hour<=18))+11*j+((i*13+3*j)%33)+20*(i>=450)
            status='missing' if i%127==0 else 'estimated' if i%181==0 else 'observed'
            csv_out.writerow([m['id'],x.isoformat(),'' if status=='missing' else val,status])
    return out.getvalue().encode('utf-8'),metas


def quantile(errors,p=.90):
    if len(errors)<24:
        return None
    return sorted(errors)[min(len(errors),math.ceil(p*(len(errors)+1)))-1]


def scores(rows):
    n=len(rows)
    return {m:{'n':n,'mae':round(statistics.mean(abs(r['actual']-r['point'][m]) for r in rows),3),
              'bias':round(statistics.mean(r['point'][m]-r['actual'] for r in rows),3)}
            for m in MODELS} if n else {}


def iso(s):
    if not re.fullmatch(r'\d{4}-\d\d-\d\d',s):
        raise ValueError('Use YYYY-MM-DD UTC display dates')
    return date.fromisoformat(s)


def analyse_station(data,meta,horizon,feedback_delay,lag_basis,hold_days,view_start,view_end):
    if not data:
        return {}
    dates=sorted(data)
    first,last=dates[0],dates[-1]
    full_n=int((last-first)/HOUR)+1
    if full_n>24*366:
        raise ValueError('Limit each station capture to at most 366 days')
    to_observed=lambda t:data.get(t,(None,'absent'))[0] if data.get(t,(None,'absent'))[1]=='observed' else None
    zone=ZoneInfo(meta['timezone'])
    def lag(t,days):
        if lag_basis=='elapsed':
            return t-days*24*HOUR
        wall=t.astimezone(zone).replace(tzinfo=None)-days*24*HOUR
        possible=utc_labels(wall,zone)
        return possible[0] if len(possible)==1 else None
    start_test=last-(hold_days*24-1)*HOUR
    shape=Counter()
    snapshots=[]
    history=deque()
    pending=deque()
    pretest_errors=[]
    fixed=None
    test_started=False
    compared=[]
    held_n=0; eligible=0
    last_local_fold=0
    for i in range(full_n):
        t=first+i*HOUR
        here=t.astimezone(zone)
        last_local_fold+=here.fold==1
        y,q=data.get(t,(None,'absent'))
        shape[q]+=1
        held=t>=start_test
        if held:held_n+=1
        observed_through=t-(horizon+feedback_delay)*HOUR
        old_cap=observed_through-168*HOUR
        while pending and pending[0][0]<=observed_through:
            pt,error,bias=pending.popleft()
            history.append((pt,error,bias))
            if pt<start_test:pretest_errors.append(error)
        while history and history[0][0]<old_cap:
            history.popleft()
        if held and not test_started:
            fixed=quantile(pretest_errors)
            test_started=True
        d,w=lag(t,1),lag(t,7)
        p=to_observed(observed_through)
        daily=to_observed(d) if d is not None and d<=observed_through else None
        weekly=to_observed(w) if w is not None and w<=observed_through else None
        predicted=None if None in (p,daily,weekly) else dict(zip(MODELS,(p,daily,weekly,(daily+weekly)/2)))
        rolling=quantile([e for _,e,_ in history])
        signed=[b for _,_,b in history]
        shift_score=(abs(statistics.mean(signed[-24:])-statistics.mean(signed[:-24]))/
                     max(25,statistics.mean(abs(e) for e in signed[:-24]))) if len(signed)>=72 else None
        compact_shift_score=(abs(statistics.mean(signed[-12:])-statistics.mean(signed[:-12]))/
                             max(25,statistics.mean(abs(e) for e in signed[:-12]))) if len(signed)>=36 else None
        shift=shift_score>1 if shift_score is not None else None
        actual=y if q=='observed' else None
        if predicted is not None and actual is not None:
            err=predicted['seasonal_blend']-actual
            pending.append((t,abs(err),err))
            if held:
                eligible+=1
                item={'utc':t.isoformat(),'actual':actual,'point':predicted,'fixed_radius':fixed,
                      'rolling_radius':rolling,'strength_warning':shift}
                compared.append(item)
        if (not view_start or t.date()>=view_start) and (not view_end or t.date()<=view_end):
            point=predicted['seasonal_blend'] if held and predicted else None
            bounds=lambda radius:[max(0,point-radius),point+radius] if point is not None and radius is not None else None
            snapshots.append({'utc':t.isoformat(),'source_local':here.isoformat(),'fold':here.fold,'quality':q,
                              'actual':actual,'point':point,'fixed_band':bounds(fixed),'rolling_band':bounds(rolling),
                              'prior_residual_shift_warning':shift if point is not None else None,
                              'prior_residual_shift_score':shift_score if point is not None else None,
                              'prior_residual_shift_score_compact':compact_shift_score if point is not None else None,
                              'feedback_clock_utc':observed_through.isoformat() if held else None,'is_holdout':held})
    def band(key):
        usable=[x for x in compared if x[key] is not None]
        if not usable:return {'n':0,'covered':None,'coverage':None,'mean_width':None}
        covered=sum(max(0,x['point']['seasonal_blend']-x[key])<=x['actual']<=x['point']['seasonal_blend']+x[key] for x in usable)
        width=statistics.mean(x['point']['seasonal_blend']+x[key]-max(0,x['point']['seasonal_blend']-x[key]) for x in usable)
        return {'n':len(usable),'covered':covered,'coverage':round(covered/len(usable),4),'mean_width':round(width,3)}
    return {'metadata':meta,'period':{'first_utc':first.isoformat(),'last_utc':last.isoformat(),
                 'first_holdout_utc':max(first,start_test).isoformat()},
            'quality':dict(shape),'observed_span_hours':full_n,'fold1_hours_in_span':last_local_fold,
            'holdout_hours':held_n,'eligible_holdout':eligible,'no_paired_forecast_or_label':held_n-eligible,
            'baseline_metrics':scores(compared),'fixed_band':band('fixed_radius'),'rolling_band':band('rolling_radius'),
            'residual_shift_warnings':sum(r['strength_warning'] is True for r in compared),
            'time_series':snapshots}

def bundle(raw,provider,vintage,metadata=None,nyc_zone=None):
    stamped=iso(vintage)
    if stamped>datetime.now(UTC).date():
        raise ValueError('Operator acquisition date cannot be in the future')
    if provider=='nyc-dot':
        metas,series,audit=nyc_rows(raw,nyc_zone)
    elif provider in ('operator','fictional'):
        metas,series,audit=station_rows(raw,metadata)
    else:
        raise ValueError('Unknown provider')
    unpopulated=sorted(set(metas)-set(series))
    if not series:
        raise ValueError('No hourly data admitted')
    latest=max(max(times) for times in series.values())
    if latest.date()>stamped+timedelta(days=1):
        raise ValueError('Observed UTC hours must be consistent with the declared acquisition date')
    src={'id':provider,'reference':NYC_SOURCE if provider=='nyc-dot' else None,
         'raw_sha256':digest(raw),'acquisition_date_declared':vintage,'publication_date':None,
         'last_observed_utc_label':latest.isoformat(),
         'latest_selection_not_current':True,'units':'motor vehicles per hour','unrepresented_stations':unpopulated,**audit}
    if provider=='nyc-dot':
        src['time_note']='America/New_York civil-time interpretation chosen by operator; source timezone basis not independently verified.'
    return src,metas,series


def run(inputs,site_ids=None,horizons=(1,),delay=0,lag_basis='elapsed',hold_days=3,start=None,end=None,search=""):
    source,metas,data=inputs
    if not 1<=len(horizons)<=3 or not set(horizons)<=set(HORIZONS) or len(set(horizons))!=len(horizons):
        raise ValueError('Choose up to three of the 1, 3, 6, 12 and 24-hour horizons')
    if not 0<=delay<=12 or lag_basis not in ('elapsed','civil') or not 1<=hold_days<=28:
        raise ValueError('Delay must be 0–12; holdout 1–28 days; lag choice civil/elapsed')
    if not isinstance(search,str) or len(search)>64:
        raise ValueError('Search must be at most 64 characters')
    a=iso(start) if start else None;b=iso(end) if end else None
    if a and b and a>b:
        raise ValueError('Start must be no later than end')
    if not site_ids:
        site_ids=sorted(data,key=lambda k:(-len(data[k]),k))[:2]
    if len(site_ids)>4 or len(site_ids)!=len(set(site_ids)) or not set(site_ids)<=data.keys():
        raise ValueError('Choose up to four distinct imported stations')
    site_result={}
    for s in site_ids:
        site_result[s]={str(h):analyse_station(data[s],metas[s],h,delay,lag_basis,hold_days,a,b) for h in horizons}
    from station_map import reviewed
    return {'source':source,'station_map':reviewed(source,{k:metas[k] for k in data}),
            'available_stations':[{**metas[k],'explicit_hour_rows':len(data[k])} for k in sorted(data) if k in site_ids or search.casefold() in metas[k]['label'].casefold()],
            'controls':{'stations':site_ids,'horizons':list(horizons),'delay':delay,'lag_basis':lag_basis,
                        'holdout_days':hold_days,'start':start,'end':end,'search':search},
            'scope':'Retrospective motor vehicle volume counts only. Not speeds, incidents, congestion, current traffic or travel advice.',
            'protocol':'Identical holdout targets for all four deterministic methods. Holdout is each station’s final selected number of 24-hour UTC days; date filters change the plot only. '
                       'Calibration errors enter at or before the simulated last available observation. Rolling uses preceding 168 observed-timestamp hours with at least 24 residuals. '
                       'Empirical 90% bands assume neither independence nor guaranteed coverage. Missing/estimated/bad values never replace an observation.',
            'stations':site_result}


STYLE="""*,*::before,*::after{box-sizing:border-box}body{max-width:70rem;margin:0 auto;padding:1rem;background:#eef4f7;color:#153147;font:16px/1.55 system-ui}h1{font-size:clamp(1.8rem,6vw,2.8rem);line-height:1.1;margin:.3rem 0}
section,form{background:white;border:1px solid #aebfc9;border-radius:.75rem;margin-top:1rem;padding:1rem}
form{display:flex;gap:.8rem;flex-wrap:wrap;align-items:end}label{display:flex;flex-direction:column}select,input,button{padding:.35rem;font:inherit;border:1px solid #365c68;border-radius:.3rem;max-width:100%}
button{background:#23576b;color:white}table{border-collapse:collapse;width:100%}caption{font-weight:bold;text-align:left}th,td{text-align:left;padding:.4rem;border-bottom:1px solid #c6d5df}
.scroll{overflow:auto}a{color:#125774}a:focus-visible,input:focus-visible,select:focus-visible,button:focus-visible,div:focus-visible,summary:focus-visible{outline:3px solid #176f99;outline-offset:2px}
svg{display:block;width:100%;height:auto}.pill{background:#d7e8f0;padding:.2rem .55rem;display:inline-block;border-radius:2rem}
@media(max-width:540px){form{display:grid;grid-template-columns:minmax(0,1fr)}form input,form select,form select[name=station]{width:100%;min-width:0}}code{overflow-wrap:anywhere}
"""


def chart(points):
    observed=[r['actual'] for r in points if r['actual'] is not None]
    plotted=[r['point'] for r in points if r['point'] is not None]
    upper=[r['rolling_band'][1] for r in points if r.get('rolling_band')]
    if not observed and not plotted:
        return '<p>No qualified observations or forecasts in this displayed interval.</p>'
    top=max([1,*observed,*plotted,*upper])
    links=[]
    coords=lambda n,y:(45+n*610/max(len(points)-1,1),125-103*y/top)
    for i,r in enumerate(points):
        if r.get('rolling_band'):
            lo,hi=r['rolling_band']
            x,y=coords(i,lo);_,q=coords(i,hi)
            links.append(f'<path d="M{x:.2f} {y:.2f} V{q:.2f}" stroke="#c9b9a6" opacity=".7"/>')
    for k,color,pattern in (('actual','#206980',''),('point','#9b3b24',' stroke-dasharray="4 2"')):
        prev=None
        for i,r in enumerate(points):
            v=r[k]
            if v is None:continue
            x,y=coords(i,v)
            if prev and i==prev[0]+1:links.append(f'<path d="M{prev[1]:.2f} {prev[2]:.2f} L{x:.2f} {y:.2f}" stroke="{color}"{pattern}/>')
            else:links.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2" fill="{color}"/>')
            prev=(i,x,y)
    first=escape(points[0]['utc'][:10]);last=escape(points[-1]['utc'][:10])
    return ('<p>Blue: observed. Rust dashed: held-out blend. Shaded strokes: rolling empirical interval when supported. Gaps are not joined.</p>'
            '<svg viewBox="0 0 675 150" role="img" aria-label="Observed and retrospective forecast motor-vehicle count; numeric table follows">'
            f'<path d="M45 20 V125 H655" fill="none" stroke="#78909c"/><text x="1" y="25" font-size="10">{top:.0f}</text>'
            f'<text x="45" y="145" font-size="10">{first}</text><text x="595" y="145" font-size="10">{last}</text>{"".join(links)}</svg>')


def source_panel(q=None,attempt=None,prior=False,available=False):
    q=q or {'year':2024,'month':11,'borough':'all'}
    options=''.join(f'<option'+(' selected' if q['borough']==b else '')+f'>{escape(b)}</option>' for b in nyc_archive.BOROUGHS)
    help_='Public archive, not live traffic. One bounded request with no auto-retry; keep local cache if offline.'
    receipt=''
    if attempt:
        aq=attempt['query']
        receipt=(f'<p>Latest request: {aq["year"]}-{aq["month"]:02} / {escape(aq["borough"])} at '
                 f'{escape(attempt["time_utc"])} ({escape(attempt["state"])}).</p>')
    prior_link='<p><a href="/?archive=active">Open active verified snapshot</a></p>' if prior else '<p><a href="/?archive=previous">Inspect previous verified snapshot without replacing active</a></p>' if available else ''
    return (f'<section><h2>Official NYC DOT archive</h2><p>{help_}</p>{receipt}{prior_link}'
            f'<form action="/refresh-nyc" method="post"><label>Study year<input name="year" type="number" min="2000" max="2099" value="{q["year"]}" required></label>'
            f'<label>Study month<input name="month" type="number" min="1" max="12" value="{q["month"]}" required></label>'
            f'<label>Borough<select name="borough">{options}</select></label><button>Refresh public archive</button></form></section>')


def display(result,controls=False):
    esc=lambda v:escape('' if v is None else str(v))
    top=f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>F01 | Traffic Count Workbench</title><style>{STYLE}</style></head><body><a href="#workbench">Skip to traffic workbench</a><main id="workbench" tabindex="-1"><p>F01 · Historical transport analytics</p><h1>Traffic Count Workbench</h1>'
    top+='<nav><a href="/?view=shift&amp;study=archive">Compare dated archives</a> · <a href="/?view=fleet">Held-station warning review</a> · <a href="/?view=shift&amp;study=controlled">Controlled shift benchmark</a></nav>'
    if 'error' in result:
        fallback=source_panel(attempt=result.get('attempt')) if result.get('operator') else ''
        return top+f'<section><h2>Selection not available</h2><p>{esc(result["error"])}</p><a href="/">Reset controls</a></section>{fallback}</main></body></html>'
    def table(caption,cols,rows):
        header=''.join(f'<th scope="col">{esc(c)}</th>' for c in cols)
        tr=''.join('<tr>'+''.join(f'<td>{esc(x)}</td>' for x in row)+'</tr>' for row in rows)
        return f'<div tabindex="0" class="scroll"><table><caption>{esc(caption)}</caption><thead><tr>{header}</tr></thead><tbody>{tr}</tbody></table></div>'
    src=result['source'];settings=result['controls']
    banner={'nyc-dot':'NYC DOT ARCHIVED COUNTS','fictional':'FICTIONAL DEMO','operator':'OPERATOR-SUPPLIED COUNTS'}[src['id']]
    panels=f'<section><span class="pill">{banner}</span><p>{esc(result["scope"])}</p><p>Latest source label: {esc(src["last_observed_utc_label"])}. Operator date: {esc(src["acquisition_date_declared"])}. Publication vintage unverified.</p>'
    if src['reference']:
        panels+=f'<p><a href="{NYC_SOURCE}">NYC DOT source and field definitions</a>. {esc(src.get("time_note"))}</p>'
    if src.get('source_query'):
        q=src['source_query']
        panels+=f'<p>Survey scope {q["year"]}-{q["month"]:02} / {esc(q["borough"])}. Qualified source rows: {src["raw_rows"]:,}. Cache: {esc(src["cache_version"])}. Retrieved {esc(src["snapshot_acquired_utc"])}.</p>'
    if result.get('operator_notice'):
        panels+=f'<p role="status">{esc(result["operator_notice"])}</p>'
    panels+='</section>'
    if result.get('operator'):
        panels+=source_panel(src.get('source_query'),src.get('refresh_receipt'),src.get('cache_version')=='previous',src.get('prior_available',False))
    if controls:
        options=''.join(f'<option value="{esc(x["id"])}"'+(' selected' if x['id'] in settings['stations'] else '')+
                        f'>{esc(x["label"])}</option>' for x in result['available_stations'])
        horizon=''.join(f'<option value="{h}"'+(' selected' if h in settings['horizons'] else '')+f'>{h} h</option>' for h in HORIZONS)
        basis=''.join(f'<option'+(' selected' if b==settings['lag_basis'] else '')+f'>{b}</option>' for b in ('elapsed','civil'))
        q=urlencode([('station',x) for x in settings['stations']]+[('horizon',h) for h in settings['horizons']]+
                    [(k,v) for k,v in settings.items() if k not in ('stations','horizons') and v is not None])
        if src.get('cache_version')=='previous':
            q+='&archive=previous'
        panels+=(f'<form action="/" method="get">'+('<input type="hidden" name="archive" value="previous">' if src.get('cache_version')=='previous' else '')+
                 f'<label>Find station or borough<input name="search" maxlength="64" value="{esc(settings["search"])}"></label>'
                 f'<label>Stations (up to four)<select multiple size="4" name="station">{options}</select></label>'
                 f'<label>Horizons (up to three)<select multiple size="3" name="horizon">{horizon}</select></label>'
                 f'<label>Day/week lag<select name="lag_basis">{basis}</select></label><label>Extra delay (h)<input name="delay" type="number" min="0" max="12" value="{settings["delay"]}"></label>'
                 f'<label>Holdout days<input name="holdout_days" type="number" min="1" max="28" value="{settings["holdout_days"]}"></label>'
                 f'<label>Plot start (UTC)<input name="start" type="date" value="{esc(settings["start"])}"></label>'
                 f'<label>Plot end (UTC)<input name="end" type="date" value="{esc(settings["end"])}"></label><button>Apply</button></form>'
                 f'<p><a href="/?{esc(q)}&amp;format=json">Export private JSON</a></p>')
    from station_map import panel
    panels+=panel(result,controls)
    panels+=f'<section><h2>Evaluation protocol</h2><p>{esc(result["protocol"])}</p></section>'
    for key,ss in result['stations'].items():
        series=next(iter(ss.values()));meta=series['metadata']
        counts=', '.join(f'{esc(k)} {v}' for k,v in sorted(series['quality'].items()))
        panel=f'<section><h2>{esc(meta["label"])}</h2><p>{esc(meta["timezone"])} · {counts} · repeated civil fold hours: {series["fold1_hours_in_span"]}</p>'
        # Keep the page responsive while JSON contains full data.
        draw=series['time_series'][-168:]
        panel+=chart(draw)
        panel+='<details><summary>Last seven days of chart values and local offsets</summary>'
        panel+=table('Motor-vehicle counts',('UTC start','Station clock','Fold','Quality','Observed','Blend','Rolling band'),
                     [[x['utc'],x['source_local'],x['fold'],x['quality'],x['actual'] if x['actual'] is not None else 'Not observed',
                       x['point'] if x['point'] is not None else 'Unavailable',
                       '–'.join(f'{v:.1f}' for v in x['rolling_band']) if x.get('rolling_band') else 'Unavailable'] for x in draw])
        panel+='</details>'
        for h,model in ss.items():
            panel+=f'<h3>{h} hour horizon</h3><p>Paired holdout targets: {model["eligible_holdout"]}/{model["holdout_hours"]}. Prior-residual shift warnings: {model["residual_shift_warnings"]}.</p>'
            if not model['baseline_metrics']:
                panel+='<p>Not enough paired evaluation targets; missing or early hours are not scored.</p>';continue
            panel+=table('Forecast baseline comparison',('Method','MAE (vehicles/hour)','Bias'),
                         [[m,x['mae'],x['bias']] for m,x in model['baseline_metrics'].items()])
            panel+=table('Empirical 90% interval, seasonal blend',('Method','Scored bands','Covered','Mean width'),
                         [[k,model[k]['n'],model[k]['covered'],model[k]['mean_width']] for k in ('fixed_band','rolling_band')])
        panels+=panel+'</section>'
    return top+panels+'</main></body></html>'


def serve(inputs,settings,port,cache_state=None,earlier=None):
    import vintage_shift
    import fleet_validation
    if inputs is not None:
        run(inputs,**settings)

    def current(query=None):
        query=query or {}
        data=inputs if cache_state is None else nyc_archive.cached(cache_state,bundle,query.get('archive')==['previous'])
        one=lambda k,value=None:query.get(k,[value])[0]
        chosen=run(data,site_ids=query.get('station',settings['site_ids']),
                   horizons=tuple(map(int,query.get('horizon',settings['horizons']))),
                   delay=int(one('delay',settings['delay'])),lag_basis=one('lag_basis',settings['lag_basis']),
                   hold_days=int(one('holdout_days',settings['hold_days'])),
                   start=one('start',settings['start']),end=one('end',settings['end']),
                   search=one('search',settings['search']))
        chosen['operator']=cache_state is not None
        return chosen

    class Handler(BaseHTTPRequestHandler):
        def host_ok(self):
            return self.headers.get_all('Host',[])==[f'127.0.0.1:{self.server.server_port}']

        def respond(self,status,payload,mime='text/html'):
            blob=payload.encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type',mime+'; charset=utf-8')
            self.send_header('Content-Length',str(len(blob)))
            if mime=='application/json':
                self.send_header('Content-Disposition','attachment; filename="f01-traffic-evidence.json"')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header('X-Content-Type-Options','nosniff')
            self.end_headers();self.wfile.write(blob)

        def not_available(self,status,msg):
            try: attempt=nyc_archive.receipt(cache_state) if cache_state is not None else None
            except (ValueError,OSError): attempt=None
            self.respond(status,display({'error':msg,'operator':cache_state is not None,'attempt':attempt}))

        def do_GET(self):
            if not self.host_ok():
                self.send_error(403);return
            u=urlsplit(self.path)
            if u.netloc or u.scheme or u.path!='/' or len(u.query)>1024:
                self.send_error(404);return
            try:
                q=parse_qs(u.query,max_num_fields=20)
                if q.get('view')==['fleet']:
                    if cache_state is None:
                        self.not_available(400,'The held-station warning review needs two verified local NYC DOT archives. Use the fictional station workbench or the controlled shift benchmark without them.')
                        return
                    aq=parse_qs(u.query,keep_blank_values=True,max_num_fields=12)
                    if set(aq)-{'view','cal','held','horizon','delay','format','profile'} or any(len(v)!=1 for k,v in aq.items() if k not in ('cal','held')):
                        raise ValueError('Unexpected fleet review field.')
                    a=earlier if earlier is not None else nyc_archive.cached(cache_state,bundle,True)
                    b=nyc_archive.cached(cache_state,bundle)
                    profile=aq.get('profile',['standard'])[0]
                    options=fleet_validation.defaults(a,b,profile)
                    z=fleet_validation.validate(a,b,aq.get('cal',options[0]),aq.get('held',options[1]),
                                                int(aq.get('horizon',['1'])[0]),int(aq.get('delay',['0'])[0]),profile)
                    mode=aq.get('format',['html'])[0]
                    if mode=='json':
                        self.respond(200,json.dumps(z,allow_nan=False),'application/json')
                    elif mode=='html':
                        self.respond(200,fleet_validation.page(z,a,b,STYLE))
                    else:
                        raise ValueError('Use HTML or aggregate evidence JSON.')
                    return
                if q.get('view')==['shift']:
                    try:
                        allq=parse_qs(u.query,keep_blank_values=True,max_num_fields=10)
                        if set(allq)-{'view','study','start1','end1','start2','end2','threshold','pin','format'} or any(len(x)!=1 for x in allq.values()):
                            raise ValueError('Unknown, repeated or unsupported comparison input')
                        opts={k:v[0] for k,v in allq.items()}
                        mode=opts.get('study','archive')
                        if mode=='controlled': frames=vintage_shift.controlled()
                        elif mode=='archive' and cache_state is not None:
                            frames=None
                        else:
                            raise ValueError('Start with an active NYC cache and a verified earlier archive or use the controlled benchmark.')
                        if frames is None: result,proof=archive_comparison(cache_state,earlier,opts)
                        else:
                            result=vintage_shift.compare(frames,opts)
                            proof=vintage_shift.fingerprint(result)
                        pin=opts.get('pin')
                        if pin is not None and pin!=proof:
                            raise ValueError('Pinned archive, controls, or computed result changed. Open an unpinned comparison to review current inputs.')
                        if opts.get('format','html')=='html':
                            self.respond(200,vintage_shift.page(result,STYLE,pin))
                        elif opts['format']=='json':
                            self.respond(200,json.dumps(result,allow_nan=False),'application/json')
                        else:
                            raise ValueError('Use HTML or evidence JSON')
                    except (ValueError,OSError,TypeError,KeyError,OverflowError) as exc:
                        error=str(exc) if isinstance(exc,ValueError) else 'Required local archives are unavailable.'
                        self.respond(400,vintage_shift.page(None,STYLE,error=error))
                    return
                chosen=current(q)
                if q.get('format')==['json']:
                    self.respond(200,json.dumps(chosen,allow_nan=False),'application/json')
                else:
                    self.respond(200,display(chosen,True))
            except nyc_archive.SourceRefused as e:
                self.not_available(400,str(e))
            except (ValueError,TypeError,OSError,KeyError,OverflowError):
                self.not_available(400,'Check station IDs, ranges, horizon and cached source availability.')

        def do_POST(self):
            if not self.host_ok() or self.headers.get_all('Origin',[])!=[f'http://127.0.0.1:{self.server.server_port}']:
                self.send_error(403);return
            if self.path!='/refresh-nyc' or cache_state is None:
                self.send_error(404);return
            if self.headers.get_content_type()!='application/x-www-form-urlencoded' or self.headers.get('Transfer-Encoding'):
                self.send_error(415);return
            status=200
            notice=None
            try:
                lens=self.headers.get_all('Content-Length',[])
                if len(lens)!=1 or not lens[0].isdecimal() or not 0<int(lens[0])<=768:
                    self.send_error(413);return
                form=parse_qs(self.rfile.read(int(lens[0])).decode('utf-8'),max_num_fields=3)
                if set(form)!={'year','month','borough'} or any(len(v)!=1 for v in form.values()):
                    raise ValueError('Malformed archive form')
                v=lambda k:form[k][0]
                result=nyc_archive.refresh(cache_state,int(v('year')),int(v('month')),v('borough'),bundle)
                notice=f"Official bounded source response verified: {result['state']}, {result['raw_rows']:,} source rows."
            except nyc_archive.SourceRefused as e:
                notice=str(e);status=429 if e.code in ('cooldown','rate_limited') else 503
            except (ValueError,OSError,TypeError,KeyError,OverflowError,TimeoutError):
                notice='Invalid archive filters or local cache error';status=400
            try:
                data=current()
                data['operator_notice']=notice
                self.respond(status,display(data,True))
            except (ValueError,OSError,TypeError,KeyError):
                self.not_available(status if status!=200 else 400,notice)

        def log_message(self,*_):
            pass
    class Server(HTTPServer):
        def get_request(self):
            conn,addr=super().get_request()
            conn.settimeout(4)
            return conn,addr
    with Server(('127.0.0.1',port),Handler) as http:
        print(f'F01 listening on http://127.0.0.1:{http.server_port}',flush=True)
        try:http.serve_forever()
        except KeyboardInterrupt:return


def read_private(path,limit):
    if not path.is_file() or path.is_symlink():
        raise ValueError('Use a permitted regular local file')
    with path.open('rb') as f:data=f.read(limit+1)
    if not 0<len(data)<=limit:
        raise ValueError('Local file empty or over size bound')
    return data


def require_hash(expected,actual,label):
    if not re.fullmatch('[0-9a-f]{64}',expected or '') or not hmac.compare_digest(expected,actual):
        raise ValueError(f'{label} fingerprint mismatch; no comparison proof emitted')


def local_earlier(path,expected,vintage):
    raw=read_private(path,nyc_archive.LIMIT)
    require_hash(expected,digest(raw),'Earlier archive')
    return bundle(raw,'nyc-dot',vintage,nyc_zone=nyc_archive.FIPS_ZONE)


def archive_comparison(state,earlier,choices,*,earlier_expected=None,active_expected=None,
                       result_expected=None):
    import vintage_shift
    frames=(earlier if earlier is not None else nyc_archive.cached(state,bundle,True),
            nyc_archive.cached(state,bundle))
    if earlier_expected is not None:
        require_hash(earlier_expected,frames[0][0]['raw_sha256'],'Earlier archive')
    if active_expected is not None:
        require_hash(active_expected,frames[1][0]['raw_sha256'],'Active archive')
    result=vintage_shift.compare(frames,choices)
    proof=vintage_shift.fingerprint(result)
    if result_expected is not None:
        require_hash(result_expected,proof,'Computed comparison')
    return result,proof


def comparison_receipt(result,proof):
    covered=[r for r in result['sites'] if r['evidence'] is not None]
    return dict(schema='f01.private-retrospective-receipt.v1',comparison_version=result['version'],
                earlier_sha256=result['sources'][0]['sha256'],active_sha256=result['sources'][1]['sha256'],
                result_sha256=proof,controls=result['controls'],clock_compatible_groups=len(result['sites']),
                scored_groups=len(covered),meaning='Exact local sampled retrospective replay; no live or operational inference')


def main(argv):
    p=argparse.ArgumentParser(description=__doc__)
    commands=p.add_subparsers(dest='cmd',required=True)
    refresh=commands.add_parser('refresh-nyc',help='One attended, bounded official NYC DOT archive request')
    refresh.add_argument('--state-dir',type=Path,required=True)
    refresh.add_argument('--year',type=int,required=True);refresh.add_argument('--month',type=int,required=True)
    refresh.add_argument('--borough',choices=nyc_archive.BOROUGHS,default='all')
    comp=commands.add_parser('compare-nyc',help='Replay two exact existing NYC archives offline; no refresh')
    comp.add_argument('--nyc-cache',type=Path,required=True)
    comp.add_argument('--comparison-earlier',type=Path,help='Authorized earlier projection, or omit to use the prior verified cache')
    comp.add_argument('--comparison-earlier-vintage',help='Required declared acquisition date for standalone earlier projection')
    comp.add_argument('--expected-earlier-sha256',required=True)
    comp.add_argument('--expected-active-sha256',required=True)
    comp.add_argument('--expected-result-sha256',help='Compare against an existing browser bookmark or CLI receipt')
    for name in ('start1','end1','start2','end2','threshold'):comp.add_argument('--'+name)
    comp.add_argument('--format',choices=('receipt','json'),default='receipt',help='Stable hash-only receipt, or full private aggregate report')
    for name in ('station','serve-station'):
        s=commands.add_parser(name)
        g=s.add_mutually_exclusive_group(required=True)
        g.add_argument('--demo',action='store_true');g.add_argument('--csv',type=Path);g.add_argument('--nyc-cache',type=Path)
        s.add_argument('--format',choices=('json','html'),default='json')
        s.add_argument('--provider',choices=('operator','nyc-dot'),default='operator')
        s.add_argument('--metadata',type=Path);s.add_argument('--vintage');s.add_argument('--nyc-zone')
        s.add_argument('--expected-sha256');s.add_argument('--station',action='append')
        s.add_argument('--search',default='');s.add_argument('--previous',action='store_true',help='Read previous verified NYC cache version')
        s.add_argument('--horizon',action='append',type=int)
        s.add_argument('--extra-delay',type=int,default=0)
        s.add_argument('--lag-basis',choices=('elapsed','civil'),default='elapsed')
        s.add_argument('--holdout-days',type=int,default=3);s.add_argument('--start');s.add_argument('--end')
        s.add_argument('--port',type=int,default=8771)
        if name=='serve-station':
            s.add_argument('--comparison-earlier',type=Path,help='Offline verified historical NYC projection CSV')
            s.add_argument('--comparison-earlier-sha256',help='Exact earlier archive byte fingerprint')
            s.add_argument('--comparison-earlier-vintage',help='Earlier archive acquisition date YYYY-MM-DD')
    a=p.parse_args(argv)
    try:
        if a.cmd=='refresh-nyc':
            result=nyc_archive.refresh(a.state_dir,a.year,a.month,a.borough,bundle)
            print(json.dumps(result,indent=2,allow_nan=False))
            return
        if a.cmd=='compare-nyc':
            if (a.comparison_earlier is None)!=(a.comparison_earlier_vintage is None):
                raise ValueError('Provide both earlier archive path and declared acquisition date, or use the prior cache')
            earlier=local_earlier(a.comparison_earlier,a.expected_earlier_sha256,a.comparison_earlier_vintage) if a.comparison_earlier else None
            options={k:getattr(a,k) for k in ('start1','end1','start2','end2','threshold') if getattr(a,k) is not None}
            result,proof=archive_comparison(a.nyc_cache,earlier,options,earlier_expected=a.expected_earlier_sha256,
                    active_expected=a.expected_active_sha256,result_expected=a.expected_result_sha256)
            print(json.dumps(comparison_receipt(result,proof) if a.format=='receipt' else result,indent=2,allow_nan=False))
            return
        if a.previous and (a.nyc_cache is None or a.cmd=='serve-station'):
            raise ValueError('--previous is for the station command with --nyc-cache; use the browser link to change views')
        if a.nyc_cache:
            source=None if a.cmd=='serve-station' else nyc_archive.cached(a.nyc_cache,bundle,a.previous)
            if a.expected_sha256 and source and a.expected_sha256!=source[0]['raw_sha256']:
                raise ValueError('Cached source fingerprint mismatch')
        elif a.demo:
            raw,m=fixture()
            source=bundle(raw,'fictional','2025-11-20',m)
        else:
            if not a.vintage:
                raise ValueError('Declare local snapshot acquisition date (--vintage)')
            raw=read_private(a.csv,LIMIT)
            if a.expected_sha256 and digest(raw)!=a.expected_sha256:
                raise ValueError('Input fingerprint mismatch')
            if a.provider=='operator' and a.metadata is None:
                raise ValueError('Station CSV needs companion metadata JSON')
            m=json.loads(read_private(a.metadata,32768)) if a.metadata else None
            source=bundle(raw,a.provider,a.vintage,m,a.nyc_zone)
        settings=dict(site_ids=a.station,horizons=tuple(a.horizon or (1,)),delay=a.extra_delay,
                      lag_basis=a.lag_basis,hold_days=a.holdout_days,start=a.start,end=a.end,search=a.search)
        if a.cmd=='serve-station':
            keys=(a.comparison_earlier,a.comparison_earlier_sha256,a.comparison_earlier_vintage)
            earlier=None
            if any(keys):
                if not all(keys) or not a.nyc_cache:
                    raise ValueError('Earlier comparison needs one cache and all three verified earlier archive options')
                earlier=local_earlier(a.comparison_earlier,a.comparison_earlier_sha256,a.comparison_earlier_vintage)
            serve(source,settings,a.port,a.nyc_cache,earlier)
        else:
            r=run(source,**settings)
            print(display(r) if a.format=='html' else json.dumps(r,indent=2,allow_nan=False))
    except (ValueError,TypeError,OSError,OverflowError,csv.Error) as e:
        p.error(str(e))
