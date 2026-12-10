"""F01 opt-in two-block historical replay from one explicit, pinned local cache."""
import argparse
from datetime import datetime,timedelta
import json
from pathlib import Path

import historical as hist

BLOCKS={"frozen-2017":hist.START,"fresh-2018":datetime(2018,6,3)}

def report(cache, block):
    rows,count=hist.pinned(cache)
    out={}
    for name,start in BLOCKS.items():
        if block!="both" and name!=block:
            continue
        values=hist.window(rows,start)
        out[name]={"window_start_local_hour":start.isoformat(sep=" "),
                   "window_end_local_hour":(start+(hist.f01.N-1)*hist.HOUR).isoformat(sep=" "),
                   "test_start_local_hour":(start+hist.f01.CAL*hist.HOUR).isoformat(sep=" "),
                   "metrics":hist.compare(values)}
    return {"schema":"f01-opt-in-historical-blocks-v1",
            "scope":"Two fixed historical backtests at one station; no activity, service or incident monitor.",
            "input_source":hist.SOURCE,"input_gzip_sha256":hist.PIN,"source_rows":count,"source_unique_local_hours":len(rows),
            "timestamp_basis":"Source-local hour labels only, unzoned.",
            "data_license":"CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)",
            "attribution":"John Hogue (2019), Metro Interstate Traffic Volume, UCI, https://doi.org/10.24432/C5X60B",
            "fit_and_feedback":"Same frozen method refit within each chronological block; lagged observed counts only, no current/tomorrow counts or weather. Feedback delay affects residuals only.",
            "diagnostic_limits":"Historical interval crossings or warnings are unverified residual diagnostics, not incidents. No live alert or current forecast.",
            "operational_qualification":False,"blocks":out}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv-gz",type=Path,required=True,help="existing exact UCI gzip from approved private archive")
    parser.add_argument("--block",choices=("both",*BLOCKS),default="both")
    args=parser.parse_args()
    try:
        result=report(args.csv_gz,args.block)
        print(json.dumps(result,indent=2,allow_nan=False))
    except (ValueError,OSError,EOFError) as exc:
        parser.exit(2,f"F01 opt-in history refused: {exc}\n")

if __name__=="__main__":main()
