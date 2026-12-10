"""Predict-then-score follow-up for fictional hourly traffic counts, stdlib only."""
import argparse
from collections import deque
from hashlib import sha256
import json
import math
from pathlib import Path
import random
from statistics import mean, median

import f01

TUNE=(12011,12037,12041,12043)
EVAL=(13001,13003,13007,13009,13033,13037,13043,13049)
SHORT=(12,24,36)
LAGS=(0,24)
SCENARIOS=("ordinary","persistent_noise","temporary_pulse")
ONSET=96
TARGET=.90
METHODS=("static","rolling72","two_window_max")
MODEL_SHA="8a71bc69d6d1306ca3097890604c3b1fdd0ae31828c05d9d393139c2cc46fc70"


def q(errors):
    values=sorted(errors)
    return values[min(len(values),math.ceil(TARGET*(len(values)+1)))-1]


def bounds(p, w):
    return max(0.,p-w),p+w


def miss(b,y):
    return not b[0]<=y<=b[1]


def replay(cal, future, lag, short):
    # future items are (point estimate, outcome); no current score can affect its publication.
    if lag < 0 or short not in SHORT or len(cal)<72:
        raise ValueError("invalid replay settings")
    static=q(abs(p-y) for p,y in cal)
    recent=deque((abs(p-y) for p,y in cal[-72:]),maxlen=72)
    misses=deque((miss(bounds(p,static),y) for p,y in cal[-24:]),maxlen=24)
    pending=deque()
    rows=[]
    for i,(p,y) in enumerate(future):
        while pending and pending[0][0]<=i:
            _,error,failed=pending.popleft()
            recent.append(error);misses.append(failed)
        rolling=q(recent)
        rapid=q(list(recent)[-short:])
        bands={k:bounds(p,w) for k,w in zip(METHODS,(static,rolling,max(rolling,rapid)),strict=True)}
        rows.append({"origin":i,"prediction":p,"bands":bands,"warn":sum(misses)>=6,
                     "revealed_labels":i-len(pending),"actual":y})
        pending.append((i+lag+1,abs(p-y),miss(bands["static"],y)))
    return rows


def series(seed,scenario):
    rng=random.Random(seed)
    state=0.
    y=[]
    for t in range(f01.N):
        j=t-f01.CAL
        h=t%24
        factor=2.7 if scenario=="persistent_noise" and j>=ONSET else 1.
        state=.62*state+rng.gauss(0,1)*(8+4*(7<=h<=9 or 16<=h<=18))*factor
        pulses=(48*(h in (7,8,16,17)) if scenario=="temporary_pulse" and ONSET<=j<ONSET+60 else 0)
        rush=136*math.exp(-((h-8)/2.4)**2)+115*math.exp(-((h-17)/2.8)**2)
        y.append(max(0,round(144+state+pulses+(0.61 if (t//24)%7>=5 else 1)*rush)))
    return y


def inputs(seed,scenario):
    y=series(seed,scenario)
    w=f01.solve(y[:f01.TRAIN])
    pairs=[(f01.pred(y[:i],i,w),y[i]) for i in range(f01.TRAIN,f01.N)]
    b=f01.CAL-f01.TRAIN
    return pairs[:b],pairs[b:]


def score(b,y):
    lo,hi=b
    return hi-lo+20*(max(0,lo-y)+max(0,y-hi))


def metrics(rows):
    return {"n":len(rows),"warning_hours":sum(row["warn"] for row in rows),
            "warning_rate":mean(row["warn"] for row in rows),
            "methods":{k:{"covered":sum(not miss(r["bands"][k],r["actual"]) for r in rows),
                          "coverage":mean(not miss(r["bands"][k],r["actual"]) for r in rows),
                          "mean_width":mean(r["bands"][k][1]-r["bands"][k][0] for r in rows),
                          "mean_interval_score":mean(score(r["bands"][k],r["actual"]) for r in rows)}
                       for k in METHODS}}


def cases(seeds):
    return {(scenario,seed):inputs(seed,scenario) for scenario in SCENARIOS for seed in seeds}


def windows(scenario):
    if scenario=="ordinary":
        return (("all",0,None),)
    if scenario=="temporary_pulse":
        return (("during_pulse",ONSET,ONSET+60),("after_pulse",ONSET+60,None))
    return (("post_onset",ONSET,None),)


def tune(training):
    # Equal weight per scenario×delay×window, then smaller window on ties.
    scores={}
    for short in SHORT:
        cells=[]
        for scenario in SCENARIOS:
            for lag in LAGS:
                runs=[replay(*training[scenario,seed],lag,short) for seed in TUNE]
                for _,a,b in windows(scenario):
                    rows=[r for run in runs for r in run[a:b]]
                    cells.append(metrics(rows)["methods"]["two_window_max"]["mean_interval_score"])
        scores[short]=mean(cells)
    return min(scores,key=lambda w:(scores[w],w)),scores


def report():
    path=Path(f01.__file__)
    if sha256(path.read_bytes()).hexdigest()!=MODEL_SHA:
        raise ValueError("frozen F01 point model does not match recorded digest")
    short,tuning=tune(cases(TUNE))
    validation=cases(EVAL)
    output=[]
    for scenario in SCENARIOS:
        for lag in LAGS:
            runs={seed:replay(*validation[scenario,seed],lag,short) for seed in EVAL}
            for phase,a,b in windows(scenario):
                row={"scenario":scenario,"phase":phase,"lag_hours":lag,
                     "seeds":list(EVAL),**metrics([r for run in runs.values() for r in run[a:b]])}
                output.append(row)
            if scenario!="ordinary":
                start=ONSET+lag+1
                activations=[]
                for seed,run in runs.items():
                    ordinary=replay(*validation["ordinary",seed],lag,short)
                    if [x["warn"] for x in run[:start]]!=[x["warn"] for x in ordinary[:start]]:
                        raise AssertionError("shift affected warning before first available residual feedback")
                    activations.append(next((r["origin"]-ONSET for r in run[start:] if r["warn"]),None))
                measured=[x for x in activations if x is not None]
                output[-1]["warning_timing_whole_post_onset_not_just_phase"]={
                    "first_possible_shift_feedback_hours":lag+1,
                    "first_active_warning_at_or_after_feedback_by_seed":activations,
                    "seeds_with_warning":len(measured),"median_if_warned":median(measured) if measured else None}
    return {"scope":"Fictional hourly counts only; no production replacement or field validation.",
            "design":{"point_model_sha256":MODEL_SHA,"target":TARGET,"fit_hours":f01.TRAIN,
                      "calibration_hours":f01.CAL-f01.TRAIN,"evaluation_hours_per_trial":f01.N-f01.CAL,
                      "tuning_seeds":TUNE,"locked_eval_seeds":EVAL,"frozen_rolling_window_hours":72,
                      "candidate_short_windows":SHORT,"selected_short_hours":short,
                      "tuning_scores_lower_is_better":tuning,"change_onset_test_hour":ONSET,
                      "warning":"Shared frozen warning: at least six static-band misses in the last 24 eligible residuals; not a probability.",
                      "delay":"At origin i, residual label at j is available only if j+lag+1 <= i; lag is for residual QA only, not already-observed lagged sensor features.",
                      "score":"Width + 20× distance outside, lower is better; coverage nominal not guaranteed under dependence or shift."},
            "heldout":output}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    result=report()
    with args.output.open("x",encoding="utf-8") as f:
        json.dump(result,f,indent=2,allow_nan=False)
        f.write("\n")


if __name__=="__main__":
    main()
