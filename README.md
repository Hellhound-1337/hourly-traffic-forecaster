# Hourly Traffic Forecaster

What happens when an hourly count arrives an hour late? At a 24-hour horizon, that delay was enough to withhold a retrospective score in one archived run.

## Try the local example

From the repository root, use Python 3.12 and its standard library.

```sh
python3.12 -B f01.py serve-station --demo --port 0
```

Open the local URL printed in the terminal. Choose a direction at the fictional station. Compare the lag and seasonal forecasts at 1, 12 and 24 hours. Inspect the uncertainty bands, which use earlier errors. The demo needs no live feed. Stop the server with Ctrl+C.

## What the comparison shows

The evaluator checks both the observation time and when the count became available. A separate archived study found no threshold crossings over eight direction-days in its standard cohort. Smaller held slices had 2/12 and 0/2. No crossing was verified as an incident. Neighboring hours can reflect the same event.

## Command-line check

```sh
python3.12 -B f01.py --output example
```

Use a new output directory. Open example/report.html for the separate synthetic run. The directory also contains the input CSV and JSON report.

[Entry point](f01.py) · [Private case study](https://app.notion.com/p/43298b9d1809814ca687f8135472b252)

## Sources and redistribution

Private review snapshot; no public distribution license is granted here.
