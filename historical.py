"""Offline historical F01 replay for the exact CC BY 4.0 UCI hourly archive."""
import argparse
from collections import defaultdict
import csv
from datetime import datetime,timedelta
import gzip
import hashlib
import io
import json
import re
from pathlib import Path
from statistics import mean

import f01
import f01_intervals as intervals

ROOT=Path(__file__).resolve().parent
PIN="0b3679ac15173f79c6dc6c5ef8a0798d806fa5c5d7f05c84a5fa711bd1b05f07"
SOURCE="https://archive.ics.uci.edu/dataset/492/metro+interstate+traffic+volume"
DATE_FORMAT="%Y-%m-%d %H:%M:%S"
START=datetime(2017,4,14)
HOUR=timedelta(hours=1)
FIELDS="holiday temp rain_1h snow_1h clouds_all weather_main weather_description date_time traffic_volume".split()
CLOCK=re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:00:00\Z",re.ASCII)
COUNT=re.compile(r"(?:0|[1-9][0-9]{0,5})\Z",re.ASCII)


def read_table(stream):
    reader=csv.DictReader(stream,strict=True)
    if reader.fieldnames!=FIELDS:
        raise ValueError("unexpected UCI columns")
    rows=defaultdict(set)
    count=0
    for row in reader:
        count+=1
        if count>50_000 or None in row or any(v is None for v in row.values()):
            raise ValueError("invalid row shape or row bound")
        stamp,obs=row["date_time"],row["traffic_volume"]
        if not CLOCK.fullmatch(stamp) or not COUNT.fullmatch(obs):
            raise ValueError("noncanonical local hour or vehicle count")
        when=datetime.strptime(stamp,DATE_FORMAT)
        rows[when].add(int(obs))
    if not rows:
        raise ValueError("empty input")
    return rows,count


def pinned(path):
    with path.open("rb") as stream:
        compressed=stream.read(650001)
    if len(compressed)>650000 or hashlib.sha256(compressed).hexdigest()!=PIN:
        raise ValueError("not the exact authorized UCI gzip snapshot")
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        raw=stream.read(6_000_001)
    if len(raw)>6_000_000:
        raise ValueError("uncompressed data exceeds bound")
    return read_table(io.StringIO(raw.decode("utf-8"),newline=""))


def window(rows,start=START):
    values=[]
    for step in range(f01.N):
        timestamp=start+step*HOUR
        found=rows.get(timestamp,set())
        if len(found)!=1:
            reason="missing" if not found else "conflicting"
            raise ValueError(f"{reason} target at {timestamp.isoformat(sep=' ')}")
        values.append(next(iter(found)))
    return values


def compare(values):
    if len(values)!=f01.N:
        raise ValueError("requires exact contiguous 56-day window")
    coefficients=f01.solve(values[:f01.TRAIN])
    pairs=[(f01.pred(values[:t],t,coefficients),values[t]) for t in range(f01.TRAIN,f01.N)]
    split=f01.CAL-f01.TRAIN
    calib,future=pairs[:split],pairs[split:]
    rolling={}
    for lag in (0,24):
        metrics=intervals.metrics(intervals.replay(calib,future,lag,36))
        metrics["methods"].pop("two_window_max")  # exploratory appendix variant not adopted.
        rolling[str(lag)]=metrics
    return dict(training=672,calibration=336,test=336,naive_weekly_mae=mean(abs(values[t]-values[t-168])
                    for t in range(f01.CAL,f01.N)),frozen_f01_mae=mean(abs(p-y) for p,y in future),intervals=rolling)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--csv-gz",type=Path,default=ROOT/"data/Metro_Interstate_Traffic_Volume.csv.gz")
    a=p.parse_args(argv)
    try:
        rows,n=pinned(a.csv_gz)
        values=window(rows)
        r=dict(mode="opt-in historical one-site offline backtest; not production",
            source=SOURCE,source_gzip_sha256=PIN,source_rows=n,unique_local_hours=len(rows),
            duplicate_hour_excess=n-len(rows),conflicting_target_hours=sum(len(x)>1 for x in rows.values()),
            window_start=START.isoformat(sep=" "),window_end=(START+(f01.N-1)*HOUR).isoformat(sep=" "),
            timestamp_basis="source-local hour labels; no UTC or DST inference",
            known_at_forecast=["previously observed vehicle counts under replay assumption","fixed lag offsets"],
            excluded=["all weather and holiday fields","target-hour observations","future counts"],
            feature_label_latency="Feature history used through t-1; calibration feedback lag sensitivity not sensor-feed latency",
            operational_qualification=False,metrics=compare(values))
        print(json.dumps(r,indent=2,allow_nan=False))
    except (ValueError,OSError,csv.Error,EOFError) as exc:
        p.exit(2,f"F01 historical input refused: {exc}\n")


if __name__=="__main__":
    main()
