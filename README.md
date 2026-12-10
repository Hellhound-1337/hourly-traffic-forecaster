# Hourly Traffic Forecaster

Forecast observed traffic across practical horizons and show where warning intervals fail or widen.

## Run locally

Use Python 3.12 and the standard library. Run from this directory. 

    python3.12 -B f01.py serve-station --demo --port 0

Open the printed loopback URL and stop with Ctrl+C.

## Demonstration

Choose the fictional traffic station, compare horizon and baseline, and inspect uncertainty. No live traffic feed required.

## A forecast needs both event time and availability time

The forecasting history separates station, direction and observation time from the moment a value was available to the evaluator. The comparison uses lag and seasonal points at horizons of 1, 12 or 24 hours; uncertainty is estimated from past errors, not from the held targets. If the selected feedback delay leaves necessary prior information unavailable, the retrospective score is withheld. Aligning by timestamp alone would look correct in a spreadsheet and still leak data from the future.

The standard archived cohort registered no crossings over eight direction-days, while compact held slices registered 2/12 and 0/2. A 24-hour run with an extra hour of feedback lag withheld scoring. None of these threshold crossings was verified as an incident. Correlated time windows provide fewer independent observations than a raw hour count suggests. Further work should compare additional stations and windows, stating how much useful coverage remains after availability gating.

**Reproduce:** With Python 3.12 run `python3.12 -B f01.py serve-station --demo --port 0`. On the printed local page use the fictional station data, switch direction and horizon, compare baselines and inspect the uncertainty bands. Stop with Ctrl+C. No live NYC feed is necessary; the approved archival feedback-delay study is separate.

## Checkout map

- [f01.py](f01.py)

## Visual evidence

No screenshot is bundled with this review snapshot. The professional case study retains the existing labeled visual evidence.

[Professional case study: decisions, findings and limits](https://app.notion.com/p/43298b9d1809814ca687f8135472b252)

## Sources and redistribution

Private review snapshot; no public distribution license is granted here.
