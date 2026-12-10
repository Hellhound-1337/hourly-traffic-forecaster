"""Native, offline selectable station location diagrams from pinned or declared data."""
from hashlib import sha256
from html import escape
from pathlib import Path
from urllib.parse import urlencode
import json
import math

MAP_PIN='ef513b1484f7413b0745d4605d499aa468e6b689034f8323c9562fac9a25de75'
URL='https://data.cityofnewyork.us/Transportation/Automated-Traffic-Volume-Counts/7ym2-wayt'


def declared(lat,lon):
    if any(type(v) not in (int,float) or not math.isfinite(v) for v in (lat,lon)) or not -90<=lat<=90 or not -180<=lon<=180:
        raise ValueError('Provide both finite latitude and longitude within their geographic bounds.')
    return {'x':lon,'y':lat,'borough':None}


def reviewed(source,metas):
    kind=source['id']; items=[];source_reference=None;period=None
    if kind=='nyc-dot':
        try:
            p=Path(__file__).with_name('reference')/'NYC-station-points-review.json'
            if p.is_symlink():raise ValueError
            with p.open('rb') as f: raw=f.read(16385)
            if len(raw)>16384 or sha256(raw).hexdigest()!=MAP_PIN:raise ValueError
            a=json.loads(raw)
            period=a['points_per_retained_source'].get(source['raw_sha256'])
            points=a['periods'].get(period,{})
            if period: source_reference=a['source_projection_sha256']
            for key,m in metas.items():
                if key in points: items.append({'id':key,'label':m['label'],**points[key]})
        except (ValueError,OSError,KeyError,TypeError):
            pass
        caption='Verified NYC DOT provider planar survey points; only relative positions. No CRS inference, street overlay, or navigation.'
    else:
        for key,m in metas.items():
            if 'location' in m:items.append({'id':key,'label':m['label'],**m['location']})
        caption=('Authored fictional station locations, not surveyed positions.'
                 if kind=='fictional' else 'Operator-declared latitude/longitude; not validated for exact position or navigation.')
    return dict(coverage=len(items),unmapped=len(metas)-len(items),points=items,caption=caption,
                reviewed_period=period,source_reference=source_reference,
                terms_url=URL if source_reference else None)


def panel(result,native=False):
    q=result['station_map'];out='<section><h2>Station map</h2>'
    points=q['points']; esc=lambda v:escape(str(v),quote=True)
    if not points:return out+'<p>No verified location metadata matches this input. Counts and forecasts remain available in the station controls.</p></section>'
    maxx,minx=max(z['x'] for z in points),min(z['x'] for z in points)
    maxy,miny=max(z['y'] for z in points),min(z['y'] for z in points)
    def place(x,y):
        size=max(maxx-minx,maxy-miny)
        if not size:return 220,110
        return round(220+(x-(maxx+minx)/2)*180/size,2),round(110-(y-(maxy+miny)/2)*180/size,2)
    out+=f'<p>{esc(q["caption"])} {q["coverage"]} mapped directions; {q["unmapped"]} without a matched point.</p>'
    if q['terms_url']:
        out+=f'<p><a href="{esc(q["terms_url"])}">NYC DOT station position field definitions</a>; survey month {esc(q["reviewed_period"])}. Coordinate metadata SHA-256: <code>{esc(q["source_reference"])}</code>.</p>'
    selected=result['controls']['stations']
    archive=result['source'].get('cache_version')
    controls=result['controls']
    def href(z):
        q0=[('station',z['id']),*[('horizon',h) for h in controls['horizons']],
            *[(k,controls[k]) for k in ('delay','lag_basis','holdout_days','start','end') if controls[k] is not None]]
        if archive=='previous':q0.append(('archive','previous'))
        return '/?'+esc(urlencode(q0))
    out+='<svg viewBox="0 0 440 220" width="440" height="220" role="img" aria-label="Relative point map; exact station link equivalent follows"><rect x="1" y="1" width="438" height="218" rx="10" fill="#eef4f7" stroke="#b5c6d0"/>'
    for z in sorted(points,key=lambda t:t['id'] in selected):
        x,y=place(z['x'],z['y']); chosen=z['id'] in selected
        dot=f'<circle cx="{x}" cy="{y}" r="{7 if chosen else 4}" fill="{ "#14617a" if chosen else "#657e91" }" stroke="#fff"><title>{esc(z["label"])}</title></circle>'
        out+=f'<a href="{href(z)}" aria-label="Open {esc(z["label"])}" tabindex="-1">{dot}</a>' if native else dot
    out+='</svg><details><summary>Station map directions and links</summary><ul>'
    for z in points:
        label=esc(z["label"])
        tag=f'<a href="{href(z)}">{label}</a>' if native else label
        out+=f'<li>{tag} · {esc(z.get("borough") or "declared location")} · {esc(z["x"])}, {esc(z["y"])}'+(' · selected' if z['id'] in selected else '')+'</li>'
    return out+'</ul></details></section>'
