"""Serve the same warehouse measures in the dashboard and handover report."""
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import duckdb

from .fixtures import DEMO_FLEET, DEMO_SHIFT

STYLESHEET = Path(__file__).resolve().parents[1] / "web" / "dashboard.css"


def number(value):
    return f"{value:,}"


def percent(value):
    return "—" if value is None else f"{value:.1f}%"


def shift_label(shift):
    return shift.strftime("%d %b %Y · %H:%M")


def selection_url(path, fleet, shift):
    query = urlencode({"fleet": fleet, "shift": shift.isoformat(" ")})
    return escape(f"{path}?{query}", quote=True)


def read_dashboard(database, query):
    with duckdb.connect(str(database), read_only=True) as connection:
        fleets = [row[0] for row in connection.execute(
            "SELECT fleet FROM mart.dim_fleet ORDER BY fleet"
        ).fetchall()]
        if not fleets:
            raise ValueError("There are no shift plans to display.")
        fallback = DEMO_FLEET if DEMO_FLEET in fleets else fleets[0]
        fleet = query.get("fleet", [fallback])[0]
        if fleet not in fleets:
            raise ValueError("Choose a fleet from the available options.")

        history = connection.execute("""
            SELECT shift_start, shift_name, target_tonnes, hauled_tonnes,
                variance_tonnes, attainment_pct, trip_count, delay_minutes
            FROM mart.shift_performance WHERE fleet = ? ORDER BY shift_start
        """, [fleet]).fetchall()
        shifts = {row[0].isoformat(" "): row for row in history}
        default = DEMO_SHIFT if DEMO_SHIFT in shifts else history[-1][0].isoformat(" ")
        shift_id = query.get("shift", [default])[0]
        if shift_id not in shifts:
            # A fleet change can invalidate the previous fleet's shift selection.
            if query.get("apply") == ["1"]:
                shift_id = default
            else:
                raise ValueError("Choose a shift from the available options.")
        selected = shifts[shift_id]
        key = [selected[0], fleet]
        reasons = connection.execute("""
            SELECT reason, minutes, events FROM mart.delay_by_reason
            WHERE shift_start = ? AND fleet = ? ORDER BY minutes DESC, reason
        """, key).fetchall()
        events = connection.execute("""
            SELECT event_at, 'Haul trip' AS kind, record_id, revision, tonnes,
                't' AS unit, '' AS reason
            FROM mart.fact_trip WHERE shift_start = ? AND fleet = ?
            UNION ALL
            SELECT event_at, 'Delay', record_id, revision, minutes, 'min', reason
            FROM mart.fact_delay WHERE shift_start = ? AND fleet = ?
            ORDER BY event_at, record_id
        """, key + key).fetchall()
    return fleet, fleets, selected, history, reasons, events


def option(value, label, selected):
    checked = " selected" if value == selected else ""
    return f'<option value="{escape(value, quote=True)}"{checked}>{escape(label)}</option>'


def layout(title, body, page_class=""):
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · Mine Shift Performance</title>
<link rel="stylesheet" href="/dashboard.css">
</head><body class="{page_class}">{body}</body></html>"""


def kpis(selected):
    _, _, target, actual, variance, attainment, trips, delay = selected
    balance = f"{variance:+,} t vs plan" if variance else "On plan"
    values = (
        ("Hauled tonnes", f"{number(actual)} t", f"{number(trips)} trips"),
        ("Shift target", f"{number(target)} t", "Planned tonnes"),
        ("Plan attainment", percent(attainment), balance),
        ("Recorded delay", f"{number(delay)} min", "Sum of delay events"),
    )
    return '<div class="kpis">' + "".join(
        f'<article class="kpi"><span>{label}</span><strong>{value}</strong><small>{note}</small></article>'
        for label, value, note in values
    ) + "</div>"


def delay_breakdown(reasons):
    if not reasons:
        return '<p class="empty">No delay events were recorded for this selection.</p>'
    total = sum(row[1] for row in reasons)
    return '<ol class="delays">' + "".join(
        f'<li><span>{escape(reason)}</span><strong>{number(minutes)} min</strong>'
        f'<div class="delay-track" aria-hidden="true"><span style="width:{100 * minutes / total:.2f}%"></span></div>'
        f'<small>{events} {"event" if events == 1 else "events"}</small></li>'
        for reason, minutes, events in reasons
    ) + "</ol>"


def trend(history, fleet, selected):
    history = history[-24:]
    ceiling = max(110, *(row[5] or 0 for row in history))
    bars = []
    for shift, _, _, _, _, attainment, _, _ in history:
        label = f"{shift_label(shift)} · {percent(attainment)}"
        current = ' aria-current="true"' if shift == selected else ""
        height = 100 * (attainment or 0) / ceiling
        status = "met" if attainment is not None and attainment >= 100 else "below"
        if attainment is None:
            status = "unknown"
        bars.append(
            f'<a class="column {status}" href="{selection_url("/", fleet, shift)}"{current}'
            f' aria-label="{escape(label, quote=True)}" title="{escape(label, quote=True)}">'
            f'<span style="height:{height:.3f}%"></span></a>'
        )
    return f"""<div class="trend" aria-label="Plan attainment by shift">
<div class="target-line" style="bottom:{10000 / ceiling:.3f}%"><span>100% plan</span></div>
<div class="columns">{''.join(bars)}</div></div>
<div class="axis"><span>{history[0][0]:%d %b}</span><span>{history[-1][0]:%d %b}</span></div>"""


def trace_table(events):
    if not events:
        return '<p class="empty">No source events were recorded for this selection.</p>'
    records = "".join(
        f"<tr><td>{timestamp:%d %b %H:%M}</td><td>{kind}</td>"
        f"<td><code>{escape(record_id)}</code></td><td>{revision}</td>"
        f"<td>{number(value)} {unit}</td><td>{escape(reason) if reason else '—'}</td></tr>"
        for timestamp, kind, record_id, revision, value, unit, reason in events
    )
    return f"""<div class="table-wrap"><table><thead><tr><th scope="col">Site time</th>
<th scope="col">Event</th><th scope="col">Record</th><th scope="col">Revision</th>
<th scope="col">Value</th><th scope="col">Reason</th></tr></thead>
<tbody>{records}</tbody></table></div>"""


def render_dashboard(data):
    fleet, fleets, selected, history, reasons, events = data
    shift, shift_name, *_ = selected
    fleet_options = "".join(option(item, item, fleet) for item in fleets)
    shift_options = "".join(
        option(row[0].isoformat(" "), shift_label(row[0]), shift.isoformat(" "))
        for row in reversed(history)
    )
    return layout("Shift overview", f"""
<header class="mast"><div class="shell mast-inner"><a href="/">Mine <span>Shift</span></a>
<span class="dataset">Simulated dispatch data</span></div></header>
<main class="shell">
<div class="page-head"><div><h1>Shift performance</h1>
<p>Compare hauled tonnes with plan and review the delays recorded on each shift.</p></div>
<a class="button secondary" href="{selection_url("/report", fleet, shift)}">Handover report</a></div>
<form class="filters" action="/" method="get">
<label>Fleet<select name="fleet">{fleet_options}</select></label>
<label>Shift start (site time)<select name="shift">{shift_options}</select></label>
<button class="button" type="submit" name="apply" value="1">Apply filters</button>
</form>
<div class="selection"><span>{escape(fleet)}</span> · {shift_name} shift · {shift_label(shift)}</div>
{kpis(selected)}
<div class="panels">
<section class="panel"><h2>Plan attainment</h2><p>Choose a bar to open that shift.</p>
{trend(history, fleet, shift)}</section>
<section class="panel"><h2>Delays by reason</h2><p>Recorded minutes for this shift.</p>
{delay_breakdown(reasons)}</section>
</div>
<section class="panel sources"><h2>Source records</h2>
<p>Latest accepted revisions for the selected fleet and shift. Times are site-local.</p>
{trace_table(events)}</section>
</main>""")


def render_report(data):
    fleet, _, selected, _, reasons, events = data
    shift, shift_name, _, _, variance, _, _, _ = selected
    if variance < 0:
        summary = f"Hauled tonnes were {number(-variance)} t below plan."
    elif variance > 0:
        summary = f"Hauled tonnes were {number(variance)} t above plan."
    else:
        summary = "Hauled tonnes matched the shift plan."
    follow_up = (
        f"Review {escape(reasons[0][0].lower())}, the largest recorded delay category "
        f"at {number(reasons[0][1])} minutes, against the dispatch notes."
        if reasons else "No delay events were recorded. Check dispatch notes for missing events."
    )
    return layout("Shift handover", f"""
<main class="shell report">
<nav class="report-nav"><a href="{selection_url("/", fleet, shift)}">Back to shift performance</a>
<button class="button secondary" type="button" id="print-report">Print report</button></nav>
<p class="dataset">Simulated dispatch data</p>
<h1>Shift handover</h1><p>{escape(fleet)} · {shift_name} shift · {shift_label(shift)} site time</p>
{kpis(selected)}
<section class="panel"><h2>Follow-up</h2><p>{summary} {follow_up}</p>
<p>Delay durations come from dispatch records and do not attribute the tonnage variance to a cause.</p></section>
<section class="panel"><h2>Delays by reason</h2>{delay_breakdown(reasons)}</section>
<section class="panel"><h2>Source records</h2>{trace_table(events)}</section>
</main><script>document.getElementById('print-report').addEventListener('click', () => window.print());</script>""",
        page_class="printable",
    )


def make_handler(database):
    class DashboardHandler(BaseHTTPRequestHandler):
        def send_content(self, status, body, content_type="text/html; charset=utf-8"):
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            request = urlsplit(self.path)
            if request.path == "/dashboard.css":
                self.send_content(HTTPStatus.OK, STYLESHEET.read_text(encoding="utf-8"), "text/css")
                return
            renderers = {"/": render_dashboard, "/report": render_report}
            if request.path not in renderers:
                self.send_content(HTTPStatus.NOT_FOUND, "Page not found", "text/plain")
                return
            try:
                data = read_dashboard(database, parse_qs(request.query, max_num_fields=8))
            except ValueError as error:
                self.send_content(HTTPStatus.BAD_REQUEST, layout(
                    "Invalid selection", f'<main class="shell"><h1>{escape(str(error))}</h1>'
                    '<a href="/">Open shift performance</a></main>',
                ))
                return
            self.send_content(HTTPStatus.OK, renderers[request.path](data))
    return DashboardHandler


def serve(database, port):
    with duckdb.connect(str(database), read_only=True) as connection:
        connection.execute("SELECT 1 FROM mart.shift_performance LIMIT 1")
    with HTTPServer(("127.0.0.1", port), make_handler(database)) as server:
        print(f"Mine Shift Performance is running at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
