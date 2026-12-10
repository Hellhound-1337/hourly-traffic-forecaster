import argparse,csv,hashlib,json,math,random
from datetime import datetime,timedelta,timezone
from html import escape
from pathlib import Path
START=datetime(2025,1,6,tzinfo=timezone.utc)
N=24*56
TRAIN=24*28
CAL=24*42
LOC=('FICT-EAST','FICT-WEST')

def fixture():
    out={}
    for si,loc in enumerate(LOC):
        rng=random.Random(502+si)
        values=[]
        autocorr=0
        for i in range(N):
            h=i%24; weekend=(i//24)%7>=5
            rush=200*math.exp(-((h-8)/2.4)**2)+160*math.exp(-((h-17)/2.8)**2)
            autocorr=.78*autocorr+rng.gauss(0,13)
            values.append(max(0,round(100+130*si+(0.55 if weekend else 1)*rush+autocorr)))
        out[loc]=values
    return out

def vec(y,t):
    return [1,(y[t-1]-y[t-169])/100,(y[t-24]-y[t-192])/100]

def solve(ys):
    S=[(vec(ys,t),ys[t]-ys[t-168]) for t in range(192,len(ys))]
    A=[[sum(x[i]*x[j] for x,z in S)+(1 if i==j and i else 0) for j in range(3)]+[sum(x[i]*z for x,z in S)] for i in range(3)]
    for i in range(3):
        pivot=max(range(i,3),key=lambda j:abs(A[j][i]))
        A[i],A[pivot]=A[pivot],A[i]
        k=A[i][i]
        if abs(k)<1e-10:raise ValueError('singular regression')
        A[i]=[x/k for x in A[i]]
        for j in range(3):
            if i!=j:A[j]=[x-A[j][i]*y for x,y in zip(A[j],A[i])]
    return [r[-1] for r in A]

def pred(y,t,b):
    if not 192<=t<=len(y): raise ValueError('origin outside history')
    return max(0,y[t-168]+sum(x*w for x,w in zip(vec(y,t),b)))

def backtest(y):
    if len(y)!=N:raise ValueError('expected exact synthetic fixture length')
    fit=solve(y[:TRAIN])
    residuals=sorted(abs(y[t]-pred(y[:t],t,fit)) for t in range(TRAIN,CAL))
    band=residuals[min(len(residuals),math.ceil(.9*(len(residuals)+1)))-1]
    rows=[]
    for t in range(CAL,N):
        point=pred(y[:t],t,fit)
        rows.append({'time':(START+timedelta(hours=t)).isoformat(),'actual':y[t],
                     'weekly_naive':y[t-168],'estimate':round(point,6),
                     'lower':round(max(0,point-band),6),'upper':round(point+band,6)})
    return {'training_hours':TRAIN,'calibration_hours':CAL-TRAIN,'test_hours':N-CAL,
            'fitted_coefficients':fit,'band_calibrated_abs_error':band,
            'naive_mae':sum(abs(r['actual']-r['weekly_naive']) for r in rows)/len(rows),
            'regression_mae':sum(abs(r['actual']-r['estimate']) for r in rows)/len(rows),
            'heldout_interval_coverage':sum(r['lower']<=r['actual']<=r['upper'] for r in rows)/len(rows),
            'rows':rows}

def html(result):
    def tr(cols):return '<tr>'+''.join('<td>'+escape(str(x))+'</td>' for x in cols)+'</tr>'
    tables=[]
    for loc,r in result['sites'].items():
        s='<h2>'+escape(loc)+'</h2><p>MAE seasonal naive: %.2f; regression: %.2f vehicles/hour. Held-out interval coverage: %.1f%%.</p>'%(r['naive_mae'],r['regression_mae'],100*r['heldout_interval_coverage'])
        s+='<table><thead><tr><th>UTC hour</th><th>Observed</th><th>Weekly baseline</th><th>Prediction</th><th>Lower estimate</th><th>Upper estimate</th></tr></thead><tbody>'
        s+=''.join(tr([d[x] if x!='estimate' else round(d[x],2) for x in ('time','actual','weekly_naive','estimate','lower','upper')]) for d in r['rows'][-12:])+'</tbody></table>'
        tables.append(s)
    return """<!doctype html><html lang='en'><meta charset='utf-8'><title>F01 Synthetic Traffic Forecast</title>
<style>body{font:16px system-ui;color:#172033;margin:2rem auto;max-width:66rem;padding:0 1rem}p{color:#475569}th,td{padding:.5rem;text-align:left;border-bottom:1px solid #bbc}a{color:#1D4ED8}</style>
<h1>F01 · Synthetic hourly traffic forecast</h1><p>Fictional sites; vehicle count per hour only, not delay or congestion prediction. One-hour rolling-origin test. Training, calibration and test are disjoint.</p>"""+ ''.join(tables)+"""<p><a href='report.json'>Full backtest and exact metrics</a></p></html>
"""

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--output',type=Path,required=True,help='new output directory')
    args=p.parse_args()
    data=fixture()
    result={'scope':'synthetic hourly vehicle counts only, no transportation guidance',
            'horizon_hours':1,'interval_target':0.9,'interval_caveat':'Empirical residual band; serial dependence means no formal coverage guarantee.',
            'split':'28 days fit, 14 disjoint days calibrate, 14 disjoint days test, UTC.',
            'sites':{loc:backtest(y) for loc,y in data.items()}}
    args.output.mkdir(parents=True,exist_ok=False)
    p=args.output/'fixture.csv'
    with p.open('w',newline='') as f:
        w=csv.writer(f,lineterminator='\n')
        w.writerow(('site','utc_hour','vehicle_count'))
        for loc,y in data.items():
            for i,v in enumerate(y):w.writerow((loc,(START+timedelta(hours=i)).isoformat(),v))
    result['fixture_sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
    (args.output/'report.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
    (args.output/'report.html').write_text(html(result))
    print(args.output/'report.html')
if __name__=='__main__':
    import sys
    if len(sys.argv)>1 and sys.argv[1] in {'station','serve-station','refresh-nyc','compare-nyc'}:
        from station_workbench import main as station_main
        station_main(sys.argv[1:])
    else:
        main()
