"""Optional fixed-source one-step historical research controls; never live."""
import argparse
from collections import deque
from datetime import date, datetime, timedelta
from fractions import Fraction
import json
from pathlib import Path
from statistics import mean
import sys
import f01
import f01_intervals as intervals
import historical as hist

TRAIN=24*28
CAL=24*14
SHIFT_N=24*7
SHIFT_THRESHOLD=Fraction(15,100)
MODELS=("f01","weekly-naive")

def day(s):
    d=date.fromisoformat(s)
    if s!=d.isoformat():
        raise ValueError("Use canonical YYYY-MM-DD dates")
    return datetime.combine(d,datetime.min.time())

def slice_counts(rows,start,hours):
    out=[]
    for i in range(hours):
        t=start+i*hist.HOUR
        v=rows.get(t,set())
        if len(v)!=1:
            raise ValueError(f"Missing or conflicting source-local hour: {t.isoformat(sep=' ')}")
        out.append(next(iter(v)))
    return out

def metrics(rows,method):
    return {"covered":sum(not intervals.miss(r["bands"][method],r["observed"]) for r in rows),
            "coverage":mean(not intervals.miss(r["bands"][method],r["observed"]) for r in rows),
            "mean_width":mean(r["bands"][method][1]-r["bands"][method][0] for r in rows),
            "mean_interval_score":mean(intervals.score(r["bands"][method],r["observed"]) for r in rows)}

def retrospective_shift(values,origin):
    a,b=values[origin-SHIFT_N:origin],values[origin:origin+SHIFT_N]
    if len(a)!=SHIFT_N or len(b)!=SHIFT_N or sum(a)==0:
        return {"status":"insufficient_support","reason":"Need two complete adjacent 168-hour weeks and a positive preceding-week count.","threshold_relative":str(SHIFT_THRESHOLD)}
    relative=Fraction(sum(b)-sum(a),sum(a))
    return {"status":"descriptive_shift" if abs(relative)>=SHIFT_THRESHOLD else "below_threshold",
        "hours_each":SHIFT_N,"preceding_calibration_week_total":sum(a),"following_holdout_week_total":sum(b),
        "relative_change_exact":str(relative),"threshold_relative":str(SHIFT_THRESHOLD),
        "note":"Retrospective fixed undeseasonalized week-over-week volume comparison; not used in forecasts, not significance or an incident."}

def analyze(values,start,lag,point,band):
    start_test=TRAIN+CAL
    if not 0<=lag<=48 or not 7*24<=len(values)-start_test<=28*24 or point not in MODELS or band not in ("both","static","rolling72"):
        raise ValueError("Invalid bounded replay controls")
    fit=f01.solve(values[:TRAIN])
    def predictors(t):
        return {"f01":f01.pred(values[:t],t,fit),"weekly-naive":values[t-168]}
    cal=[(j,predictors(j)[point],values[j]) for j in range(TRAIN,start_test)]
    # A label at j is not eligible before j+lag+1, including at the cal/test boundary.
    eligible=[(j,p,y) for j,p,y in cal if j+lag+1<=start_test]
    static=intervals.q(abs(p-y) for _,p,y in eligible)
    pending=deque((j+lag+1,j,abs(p-y),intervals.miss(intervals.bounds(p,static),y))
                   for j,p,y in cal if j+lag+1>start_test)
    recent=deque((abs(p-y) for _,p,y in eligible[-72:]),maxlen=72)
    misses=deque((intervals.miss(intervals.bounds(p,static),y) for _,p,y in eligible[-24:]),maxlen=24)
    last=eligible[-1][0]
    modes=("static","rolling72") if band=="both" else (band,)
    results=[]
    for j in range(start_test,len(values)):
        while pending and pending[0][0]<=j:
            _,last,res,failed=pending.popleft()
            recent.append(res);misses.append(failed)
        points=predictors(j);p=points[point]
        widths={"static":static,"rolling72":intervals.q(recent)}
        bands={m:intervals.bounds(p,widths[m]) for m in modes}
        y=values[j]
        results.append({"origin":(start+j*hist.HOUR).isoformat(sep=" "),"origin_offset_hours":j,
          "score_feedback_last_available_offset":last,"point_predictions":points,"observed":y,
          "bands":bands,"band_half_widths":{m:widths[m] for m in modes},"diagnostic_warning":sum(misses)>=6})
        pending.append((j+lag+1,j,abs(p-y),intervals.miss(intervals.bounds(p,static),y)))
    return {"chronology":{"fit_hours":TRAIN,"calibration_hours":CAL,"holdout_hours":len(results),"first_holdout_offset":start_test,
                         "calibration_labels_eligible_at_first_origin":len(eligible),"interval_feedback_lag_hours":lag},
        "point_mae":{m:mean(abs(r["point_predictions"][m]-r["observed"]) for r in results) for m in MODELS},
        "interval_point":point,"intervals":{m:metrics(results,m) for m in modes},
        "diagnostic_warning_hours":sum(r["diagnostic_warning"] for r in results),
        "retrospective_shift":retrospective_shift(values,start_test),"holdout":results}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--csv-gz",required=True,type=Path)
    p.add_argument("--start",required=True,help="First fit day (local calendar date YYYY-MM-DD)")
    duration=p.add_mutually_exclusive_group(required=True)
    duration.add_argument("--end",help="End date exclusive; 28 fit + 14 calibration + 7–28 test days")
    duration.add_argument("--holdout-days",type=int)
    p.add_argument("--lag",type=int,default=0)
    p.add_argument("--point",choices=MODELS,default="f01")
    p.add_argument("--interval",choices=("both","static","rolling72"),default="both")
    a=p.parse_args()
    try:
        start=day(a.start)
        n=(day(a.end)-start).days-42 if a.end is not None else a.holdout_days
        if not 7<=n<=28 or not 0<=a.lag<=48:
            raise ValueError("Use 7–28 holdout days and lag 0–48 hours")
        if not a.csv_gz.is_file() or a.csv_gz.is_symlink():
            raise ValueError("Use the exact local licensed gzip as a regular file")
        rows,count=hist.pinned(a.csv_gz)
        values=slice_counts(rows,start,(42+n)*24)
        report={"schema":"f01-historical-controls-v1","scope":"Retrospective one-hour count replay, not live forecasting or incident monitoring.",
                 "source":hist.SOURCE,"gzip_sha256":hist.PIN,"source_rows":count,
                 "data_attribution":"John Hogue (2019), UCI, DOI 10.24432/C5X60B, CC BY 4.0.",
                 "start_local_day":a.start,"end_local_day_exclusive":(start+timedelta(days=42+n)).date().isoformat(),
                 "limits":"Unzoned local hours; reject missing/conflicting hours. Point features use observed counts through t-1; lag applies to error feedback only, not sensor latency. 90% target is nominal. No alerts or actions.",
                 **analyze(values,start,a.lag,a.point,a.interval)}
        sys.stdout.write(json.dumps(report,indent=2,allow_nan=False)+"\n")
    except (ValueError,OSError,EOFError) as e:
        p.exit(2,f"F01 historical controls refused: {e}\n")

if __name__=="__main__":main()
