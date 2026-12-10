"""Attended NYC DOT archive refresh with fingerprinted local cache."""
from __future__ import annotations
import base64
from datetime import datetime, timezone
import fcntl
import csv
import hashlib
import io
import json
import os
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.error import HTTPError, URLError

ENDPOINT='https://data.cityofnewyork.us/resource/7ym2-wayt.csv'
FIPS_ZONE='America/New_York'
FIELDS=('requestid','segmentid','direction','yr','m','d','hh','mm','vol','boro')
BOROUGHS=('all','Bronx','Brooklyn','Manhattan','Queens','Staten Island')
LIMIT=1_500_000
ROWS=12_000
CACHE_LIMIT=2_100_000
SCHEMA='f01.nyc-dot-cache.v1'
ATTEMPT='nyc-dot-refresh.json'
CURRENT='nyc-dot-current.snapshot'
PRIOR='nyc-dot-previous.snapshot'


class SourceRefused(ValueError):
    def __init__(self,msg,code='invalid'):
        super().__init__(msg);self.code=code


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*_args,**_kwargs):
        raise SourceRefused('Unexpected source redirect; no redirect was followed','invalid_response')


def tagged_query(year,month,borough,now):
    if type(year) is not int or not 2000<=year<=now.year or type(month) is not int or not 1<=month<=12:
        raise SourceRefused('Choose a supported historical study month','invalid_query')
    if (year,month)>=(now.year,now.month) or borough not in BOROUGHS:
        raise SourceRefused('Only completed months and documented borough filters are allowed','invalid_query')
    return {'year':year,'month':month,'borough':borough,'zone':FIPS_ZONE,'row_limit':ROWS}


def source_request(q):
    where=f"yr={q['year']} and m={q['month']}"
    if q['borough']!='all':
        where+=f" and boro='{q['borough']}'"
    params={'$select':','.join(FIELDS),'$where':where,
            '$order':'requestid,segmentid,direction,yr,m,d,hh,mm','$limit':ROWS+1}
    req=Request(ENDPOINT+'?'+urlencode(params),headers={'Accept':'text/csv','User-Agent':'F01-TrafficCountResearch/0.8.1'})
    try:
        with build_opener(NoRedirect).open(req,timeout=8) as r:
            if r.status!=200 or r.headers.get_content_type() not in ('text/csv','application/csv','application/octet-stream'):
                raise SourceRefused('Expected an official tabular CSV response','invalid_response')
            announced=r.headers.get('Content-Length')
            if announced and (not announced.isdecimal() or int(announced)>LIMIT):
                raise SourceRefused('Source response exceeds the byte limit','invalid_response')
            deadline=time.monotonic()+10
            f=bytearray()
            while len(f)<=LIMIT and time.monotonic()<deadline:
                piece=r.read1(min(16384,LIMIT+1-len(f)))
                if not piece:
                    if not f or (announced is not None and len(f)!=int(announced)):
                        raise SourceRefused('Empty or incomplete public source response','invalid_response')
                    return bytes(f)
                f.extend(piece)
            raise SourceRefused('Source response exceeded byte or elapsed-time limit','invalid_response')
    except HTTPError as e:
        if e.code in (401,403):
            raise SourceRefused(f'Public NYC DOT access was declined (HTTP {e.code}); further network refresh is suspended','access_denied') from None
        if e.code==429:
            raise SourceRefused('NYC DOT requested rate limiting (HTTP 429); leave cached data in view','rate_limited') from None
        raise SourceRefused(f'NYC DOT returned HTTP {e.code}; leaving cached data in place','http_error') from None
    except (URLError,TimeoutError,OSError):
        raise SourceRefused('The official source could not be reached; cached data remains available','network_error') from None


def blob(path,limit):
    if not path.is_file() or path.is_symlink():
        raise SourceRefused('No regular operator cache file is available','no_cache')
    with path.open('rb') as f: raw=f.read(limit+1)
    if not 0<len(raw)<=limit:
        raise SourceRefused('Cache exceeds its size limit','invalid_cache')
    return raw


def json_value(raw):
    def unique(pairs):
        v={}
        for k,x in pairs:
            if k in v:raise SourceRefused('Duplicate JSON key','invalid_cache')
            v[k]=x
        return v
    return json.loads(raw,object_pairs_hook=unique)


def decode_csv(raw,q,when,station_bundle):
    if not 0<len(raw)<=LIMIT:
        raise SourceRefused('Source CSV exceeded cap or was empty','invalid_response')
    r=csv.DictReader(io.StringIO(raw.decode('utf-8-sig'),newline=''),strict=True)
    if tuple(r.fieldnames or ())!=FIELDS:
        raise SourceRefused('Source CSV columns changed; review required','invalid_response')
    out=io.StringIO(newline='');w=csv.writer(out)
    w.writerow(FIELDS[:-1]);n=0; boroughs={}
    for line in r:
        n+=1
        if n>ROWS:
            raise SourceRefused('More than 12,000 rows; this sample would be truncated. Choose a single borough.','limit')
        if None in line or any(v is None for v in line.values()):
            raise SourceRefused('Unexpected CSV structure','invalid_response')
        if line['yr']!=str(q['year']) or int(line['m'])!=q['month'] or line['boro'] not in BOROUGHS[1:] or q['borough'] not in ('all',line['boro']):
            raise SourceRefused('Rows do not match the declared query scope','invalid_response')
        ident='-'.join(line[k] for k in FIELDS[:3])
        if ident in boroughs and boroughs[ident]!=line['boro']:
            raise SourceRefused('Group crossed a borough boundary; cannot combine survey grains','invalid_response')
        boroughs[ident]=line['boro']
        w.writerow([line[k] for k in FIELDS[:-1]])
    if not n:
        raise SourceRefused('No reported rows in this month and borough','no_rows')
    projected=out.getvalue().encode()
    source,meta,data=station_bundle(projected,'nyc-dot',when[:10],nyc_zone=FIPS_ZONE)
    for k in meta:
        meta[k]['borough']=boroughs[k]
        meta[k]['label']+=f" · {boroughs[k]}"
    return ({**source,'raw_sha256':hashlib.sha256(raw).hexdigest(),'projected_sha256':source['raw_sha256'],
             'source_query':q,'raw_rows':n,'operator_clock_assumption':FIPS_ZONE,
             'snapshot_acquired_utc':when,'source_path':'Official fixed NYC Open Data API; historic sampled surveys only'},meta,data)


def atomic(path,raw):
    d,temporary=tempfile.mkstemp(prefix='.archive-',dir=path.parent)
    try:
        with os.fdopen(d,'wb') as f:
            f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(temporary,path)
    finally:
        if os.path.exists(temporary):os.unlink(temporary)


def receipt(state):
    p=state/ATTEMPT
    if not p.exists():return None
    x=json_value(blob(p,16384))
    if type(x) is not dict or x.get('schema')!='f01.nyc-dot-refresh.v1':
        raise SourceRefused('Invalid refresh receipt','invalid_cache')
    return x


def cached(state,station_bundle,prior=False):
    p=state/(PRIOR if prior else CURRENT)
    x=json_value(blob(p,CACHE_LIMIT))
    if type(x) is not dict or x.get('schema')!=SCHEMA:
        raise SourceRefused('Unexpected cache schema','invalid_cache')
    raw=base64.b64decode(x['csv'],validate=True)
    sha=hashlib.sha256(raw).hexdigest()
    if x['source_sha256']!=sha:
        raise SourceRefused('Cached source fingerprint does not match','invalid_cache')
    at=datetime.fromisoformat(x['fetched_utc'])
    if at.utcoffset()!=timezone.utc.utcoffset(at):
        raise SourceRefused('Cache acquisition must use UTC','invalid_cache')
    q=x['query']
    canon=tagged_query(q['year'],q['month'],q['borough'],at)
    if q!=canon:
        raise SourceRefused('Stored NYC query details do not match the allowlist','invalid_cache')
    src,meta,data=decode_csv(raw,q,x['fetched_utc'],station_bundle)
    src.update(cache_version='previous' if prior else 'active',prior_available=(state/PRIOR).is_file(),
               refresh_receipt=receipt(state))
    return src,meta,data


def refresh(state,year,month,borough,station_bundle,fetch=source_request,now=None):
    now=now or datetime.now(timezone.utc)
    q=tagged_query(year,month,borough,now)
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd=os.open(state/'nyc-dot.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise SourceRefused('One archive request is already in progress','busy') from None
        last=receipt(state)
        if last:
            if last['state']=='access_denied':
                raise SourceRefused('Access remains suspended; use local import or a verified cache instead','access_denied')
            since=(now-datetime.fromisoformat(last['time_utc'])).total_seconds()
            if since<(14400 if last['state']=='rate_limited' else 3600):
                raise SourceRefused('Archive refresh is on cooldown; previous cached data remains readable','cooldown')
        def note(code,**extra):
            out={'schema':'f01.nyc-dot-refresh.v1','state':code,'time_utc':now.isoformat(),'query':q,**extra}
            atomic(state/ATTEMPT,json.dumps(out,sort_keys=True).encode());return out
        note('started')
        try:
            raw=fetch(q)
            source,meta,_=decode_csv(raw,q,now.isoformat(),station_bundle)
            old=state/CURRENT
            old_hash=None
            if old.exists():
                prior,_,_=cached(state,station_bundle)
                old_hash=prior['raw_sha256']
                if old_hash==source['raw_sha256'] and prior['source_query']==q:
                    return note('unchanged',source_sha256=old_hash,raw_rows=source['raw_rows'],stations=len(meta))
                atomic(state/PRIOR,blob(old,CACHE_LIMIT))
            envelope={'schema':SCHEMA,'query':q,'fetched_utc':now.isoformat(),
                      'source_sha256':source['raw_sha256'],'csv':base64.b64encode(raw).decode()}
            atomic(old,json.dumps(envelope,separators=(',',':')).encode())
            return note('updated',source_sha256=source['raw_sha256'],projected_sha256=source['projected_sha256'],raw_rows=source['raw_rows'],
                        stations=len(meta),previous_source_sha256=old_hash)
        except SourceRefused as exc:
            note(exc.code,detail=str(exc));raise
        except (ValueError,AttributeError,OSError,KeyError,TypeError,csv.Error,OverflowError):
            note('validation_refused',detail='The official response could not be verified; no unvalidated promotion')
            raise SourceRefused('Source/cached validation failed; previous good snapshot was not replaced','validation_refused') from None
    finally:
        os.close(fd)
