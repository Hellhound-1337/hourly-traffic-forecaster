"""Cross-station transfer of archived residual warning thresholds, not alerts."""
from datetime import datetime
from html import escape
import math
from urllib.parse import urlencode

MIN_DAYS=9
ANCHOR_UTC=18
EARLIER_SHA='871652c2d57e226d06b87680351273bcf40752c93e921e739f486fd22c162179'
LATER_SHA='a0eab6ab9636d68db455353e6369f7d4879b6469bf775c7d7a81caf4563f2ffd'
CAL_FIXED=('38108-34332-NB','38108-72887-EB','38108-72887-WB')
HELD_FIXED=('38108-71036-EB','38108-71036-WB')
HELD_COMPACT=(*HELD_FIXED,'38228-97314-EB','38228-97314-WB')
PROFILE={'standard':(72,24,'prior_residual_shift_score'),
         'compact':(36,12,'prior_residual_shift_score_compact')}


def defaults(earlier,later,profile='standard'):
    if profile not in PROFILE:
        raise ValueError('Choose a reviewed residual support profile.')
    if earlier[0]['raw_sha256']==EARLIER_SHA and later[0]['raw_sha256']==LATER_SHA:
        return CAL_FIXED,HELD_COMPACT if profile=='compact' else HELD_FIXED
    return (),()


def support(samples):
    return {'direction_days':len(samples),'sites':len({x['site'] for x in samples}),
            'segments':len({segment(x['site']) for x in samples}),
            'dates':len({x['utc'][:10] for x in samples})}


def segment(site):
    # Toronto-like custom IDs are not admitted to this NYC-specific transfer.
    return site.split('-')[1]


def threshold(samples):
    z=support(samples)
    if z['direction_days']<MIN_DAYS or z['dates']<3 or z['segments']<2:
        return None
    values=sorted(x['score'] for x in samples)
    return values[math.ceil(.9*len(values))-1]


def samples(frame,sites,horizon,delay,profile='standard'):
    from station_workbench import run
    selected=run(frame,site_ids=list(sites),horizons=(horizon,),delay=delay,hold_days=14)['stations']
    rows=[]
    score_key=PROFILE[profile][2]
    station=[]
    for key in sites:
        view=selected[key][str(horizon)]
        n=0
        for t in view['time_series']:
            timestamp=datetime.fromisoformat(t['utc'])
            if timestamp.hour==ANCHOR_UTC and t[score_key] is not None:
                rows.append({'site':key,'utc':t['utc'],'asof':t['feedback_clock_utc'],
                             'score':round(t[score_key],8)})
                n+=1
        station.append({'station':key,'paired_holdouts':view['eligible_holdout'],'score_days':n,
                        'mae':{name:r['mae'] for name,r in view['baseline_metrics'].items()},
                        'rolling_band':view['rolling_band']})
    return rows,station


def validate(earlier,later,cal,held,horizon,delay,profile='standard'):
    from station_workbench import HORIZONS
    if horizon not in HORIZONS or not 0<=delay<=12:
        raise ValueError('Review requires an allowed hour horizon and a bounded feedback delay.')
    if profile not in PROFILE:
        raise ValueError('Choose a reviewed residual support profile.')
    minimum,recent,_=PROFILE[profile]
    out={'mode':'Archive cross-station diagnostics, no alerts or operating recommendation',
         'profile':profile,'minimum_prior_residuals':minimum,'recent_residuals':recent,
         'earlier_sha256':earlier[0]['raw_sha256'],'later_sha256':later[0]['raw_sha256'],
         'selected_reference':list(cal),'selected_held':list(held),'horizon_hours':horizon,'feedback_delay_hours':delay,
         'score_rule':f'{profile.title()}: absolute mean of last {recent} past signed errors minus previous mean, divided by larger of 25 veh/h or older mean absolute error. Require at least {minimum} prior residuals. These profiles recalibrate separately; results are not pooled.',
         'date_admission':'Sample one 18:00 UTC target-clock score per site-day from final 14-day replay; the score only uses earlier feedback available at the modeled origin.',
         'minimum_reference':'At least 9 direction-days across at least 3 dates and 2 separate earlier segments.',
         'meaning':'Empirical reference P90 diagnostic. A crossing is not an incident, missing data or a forecast. Overlapping residual windows and directions are dependent; neither sensitivity nor false-positive rate is established.',
         'reference_summary':None,'holdout_summary':None,'held_station_results':[],'cutoff':None}
    if not cal and not held:
        out['status']='Choose separate earlier calibration and later held-out station directions.'
        return out
    if not (1<=len(cal)<=4 and 1<=len(held)<=4) or len(set(cal))!=len(cal) or len(set(held))!=len(held):
        raise ValueError('Choose one to four unique station directions from each archive.')
    if (earlier[0]['id'],later[0]['id'])!=('nyc-dot','nyc-dot') or not set(cal)<=earlier[2].keys() or not set(held)<=later[2].keys():
        raise ValueError('Only admitted station directions in the matching verified NYC archive can be used.')
    if {segment(s) for s in cal}&{segment(s) for s in held}:
        raise ValueError('Use held-out segments not used for reference calibration.')
    boundary=max(max(earlier[2][s]) for s in cal)
    if boundary>=min(min(later[2][s]) for s in held):
        raise ValueError('Reference observations must chronologically precede every held-out station observation.')
    out['reference_last_utc']=boundary.isoformat()
    ref,_=samples(earlier,cal,horizon,delay,profile)
    test,stations=samples(later,held,horizon,delay,profile)
    assert all(datetime.fromisoformat(x['utc'])<=boundary for x in ref)
    assert all(datetime.fromisoformat(x['asof'])<datetime.fromisoformat(x['utc']) for x in ref+test)
    cut=threshold(ref)
    out.update(reference_summary=support(ref),holdout_summary=support(test),cutoff=cut,
               held_station_results=[{**s,'threshold_crossings':sum(x['score']>cut for x in test if x['site']==s['station'])
                                      if cut is not None and s['score_days'] else None} for s in stations])
    out['status']='Measured retrospective crossings; no operating rule' if cut is not None and test else 'Withheld: insufficient earlier reference or later usable warnings.'
    return out


def page(r,earlier,later,style):
    e=lambda x:escape(str(x)) if x is not None else 'Withheld'
    def options(frame,selected):
        return ''.join(f'<option value="{e(k)}"'+(' selected' if k in selected else '')+f'>{e(v["label"])}</option>'
                       for k,v in sorted(frame[1].items()) if k in frame[2])
    def tab(cap,keys,rows):
        heads=''.join(f'<th scope="col">{e(k)}</th>' for k in keys)
        cells=''.join('<tr>'+''.join(f'<td>{e(c)}</td>' for c in line)+'</tr>' for line in rows)
        return f'<div class="scroll" tabindex="0"><table><caption>{cap}</caption><thead><tr>{heads}</tr></thead><tbody>{cells}</tbody></table></div>'
    fields=[('view','fleet'),*[('cal',x) for x in r['selected_reference']],*[('held',x) for x in r['selected_held']],
            ('horizon',r['horizon_hours']),('delay',r['feedback_delay_hours']),('profile',r['profile']),('format','json')]
    query=urlencode(fields)
    hdr=f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>F01 held-station review</title><style>{style}</style><a href="#fleet">Skip to held-station review</a><main id="fleet" tabindex="-1"><p><a href="/">Back to station workbench</a></p><h1>Held-station warning review</h1>'
    if defaults(earlier,later)[0]:
        hdr+='<p>Reviewed cases: <a href="/?view=fleet&amp;profile=standard">Standard longer history</a> · <a href="/?view=fleet&amp;profile=compact">Compact two-segment holdout</a>.</p>'
    profiles=''.join(f'<option value="{v}"'+(' selected' if v==r['profile'] else '')+f'>{v.title()} ({PROFILE[v][0]} prior residuals)</option>' for v in PROFILE)
    selections=''.join(f'<option value="{v}"'+(' selected' if v==r['horizon_hours'] else '')+f'>{v} h</option>' for v in (1,3,6,12,24))
    form=f'''<form method="get" action="/"><input type="hidden" name="view" value="fleet">
<label>Earlier reference directions<select name="cal" multiple size="4">{options(earlier,r['selected_reference'])}</select></label>
<label>Later held-out directions<select name="held" multiple size="4">{options(later,r['selected_held'])}</select></label>
<label>Origin horizon<select name="horizon">{selections}</select></label>
<label>Residual support profile<select name="profile">{profiles}</select></label>
<label>Extra feedback delay (h)<input name="delay" type="number" min="0" max="12" value="{r['feedback_delay_hours']}"></label>
<button>Compare earlier and held-out archives</button></form>'''
    rows=[[x['station'],x['score_days'],x['threshold_crossings'],x['paired_holdouts'],x['mae'].get('week_naive'),
           x['mae'].get('seasonal_blend'),x['rolling_band']['covered'],x['rolling_band']['n'],x['rolling_band']['mean_width']]
          for x in r['held_station_results']]
    bases=tab('Reference and held-out score coverage',('Scope','Direction-days','Sites','Segments','Distinct dates'),
              [[name,*[d.get(x) for x in ('direction_days','sites','segments','dates')]]
               for name,d in [('Earlier',r['reference_summary'] or {}),('Held out',r['holdout_summary'] or {})]])
    later_table=tab('Held-out conditional design evidence, not a live warning',
                    ('Station','Warning-clock days','Threshold crossings','Paired regression targets','Weekly MAE','Blend MAE','Bands inside','Bands scored','Mean width'),rows)
    return (hdr+form+f'<p><a href="/?{e(query)}">Export exact aggregate review</a></p><section><h2>{e(r["status"])}</h2>'
            f'<p>P90 earlier threshold: {e(r["cutoff"])}. {e(r["meaning"])}</p>{bases}{later_table}'
            f'<p>{e(r["date_admission"])} {e(r["minimum_reference"])}</p><p>{e(r["score_rule"])}</p>'
            f'<p>Earlier <code>{e(r["earlier_sha256"])}</code><br>Later <code>{e(r["later_sha256"])}</code>.</p></section></main></html>')
