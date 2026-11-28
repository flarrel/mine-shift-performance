"""Deterministic, fictional dispatch extracts for a single mine."""
import csv
from datetime import datetime, timedelta
from pathlib import Path

FIELDS = {
    "plans": ("record_id", "revision", "shift_start", "fleet", "target_tonnes"),
    "trips": ("record_id", "revision", "event_at", "fleet", "tonnes"),
    "delays": ("record_id", "revision", "event_at", "fleet", "minutes", "reason"),
}
DEMO_SHIFT = "2026-08-02 18:00:00"
DEMO_FLEET = "Fleet A"


def write_extract(folder, rows):
    folder.mkdir(parents=True, exist_ok=True)
    for name, fields in FIELDS.items():
        with (folder / f"{name}.csv").open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(fields)
            writer.writerows(rows.get(name, ()))


def seed(root: Path):
    plans, trips, delays = [], [], []
    start = datetime(2026, 8, 1, 6)
    for shift_index in range(24):
        shift = start + timedelta(hours=12 * shift_index)
        for fleet_index, fleet in enumerate(("Fleet A", "Fleet B", "Fleet C")):
            key = f"{shift_index:02}-{fleet_index}"
            demo = shift.isoformat(" ") == DEMO_SHIFT and fleet == DEMO_FLEET
            plans.append((f"P-{key}", 1, shift, fleet, 1200))
            trip_count = 10 if demo else 10 + (shift_index + fleet_index) % 4
            for trip_index in range(trip_count):
                # Trip 0 for the demo shift is after midnight.
                hours = 7 if demo and trip_index == 0 else 1
                time = shift + timedelta(hours=hours, minutes=trip_index * 18)
                trips.append((f"T-{key}-{trip_index:02}", 1, time, fleet, 100))
            reasons = (("queue", 80), ("maintenance", 25)) if demo else (
                ("weather", 15 + shift_index % 5), ("queue", 10 + fleet_index),
            )
            for delay_index, (reason, minutes) in enumerate(reasons):
                time = shift + timedelta(minutes=30 + delay_index * 120)
                delays.append((f"D-{key}-{delay_index}", 1, time, fleet, minutes, reason))
    write_extract(root / "initial", {"plans": plans, "trips": trips, "delays": delays})
    write_extract(root / "correction", {"trips": [
        ("T-03-0-00", 2, datetime(2026, 8, 3, 1), DEMO_FLEET, 125),
        ("T-bad", 1, datetime(2026, 8, 3, 2), DEMO_FLEET, -5),
    ]})
