# Mine Shift Performance

Mine Shift Performance helps shift supervisors compare hauled tonnes against plan, investigate recorded delays, and print a handover report. The dashboard and report use the same DuckDB measures, so totals can be traced back to dispatch records. The project runs locally in a browser using sample data from a fictional mine.

## Run locally

From the repository root, using Python 3.12:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --no-cache-dir -r requirements.txt
.venv/bin/python -m mine_shift seed
.venv/bin/python -m mine_shift load work/dispatch/initial
.venv/bin/python -m mine_shift load work/dispatch/correction
.venv/bin/python -m mine_shift serve
```

Open [the shift dashboard](http://127.0.0.1:8765). Select a fleet and shift, or click a bar in the attainment chart. Open **Handover report** to print the current selection. The server listens only on this machine. Stop it with Ctrl+C.

## Data and calculations

- The inputs are shift targets, dispatch trips, and delay events. One target belongs to each fleet and shift. Trips and delays have stable source IDs and revisions.
- Loading validates types, normalizes delay codes, keeps the latest revision, and retains malformed rows in `raw.rejects`. Identical replays add zero rows. Conflicting revisions, duplicate shift plans, and events without a matching plan roll back the batch.
- Shifts start at 06:00 or 18:00 in site-local time. A timestamp at 06:00 belongs to the new day shift. A source delay spanning two shifts must be split into segments before loading.
- SQL aggregates each event table to the fleet-and-shift grain before joining to targets. Attainment is hauled tonnes divided by target tonnes. A zero target produces an undefined percentage. Delay minutes are summed across events and may include overlaps. Delay duration alone cannot establish why hauled tonnes missed the plan.
- The load transaction refreshes the reporting snapshot that serves the dashboard and handover report. Stop the local dashboard before running a batch if a reader has the database open.

## Verify

```sh
.venv/bin/python -m unittest discover -s tests -v
```

The initial load contains 72 fleet-shift plans, 825 trips, and 144 delay events. With the sample data loaded, the dashboard opens on Fleet A's 2 August night shift. The initial load shows 1,000 hauled tonnes against a 1,200-tonne target. The correction changes one trip from 100 to 125 tonnes and rejects a separate negative-tonnage row.

After the correction, the dashboard and handover report show **1,025 t**, **85.4%** attainment, and **105 min** of recorded delay, including **80 min** queued at the dump point. The handover report flags that queue for review. Replaying the correction adds zero rows and zero new rejections.
