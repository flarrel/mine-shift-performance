"""Validate and load revisioned dispatch extracts transactionally."""
import csv
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import duckdb

from .fixtures import FIELDS

SCHEMA = Path(__file__).resolve().parents[1] / "sql" / "warehouse.sql"
DELAY_CODES = {
    "queue": "Queue at dump point",
    "maintenance": "Unplanned maintenance",
    "weather": "Weather interruption",
}


@dataclass
class LoadResult:
    inserted: dict[str, int] = field(default_factory=dict)
    rejected: int = 0
    new_rejects: int = 0


def bounded_int(value, minimum, maximum=2_147_483_647):
    number = int(value)
    if not minimum <= number <= maximum:
        raise ValueError(f"expected integer between {minimum} and {maximum}")
    return number


def typed_row(name, row):
    if None in row or any(value is None for value in row.values()):
        raise ValueError("incorrect number of fields")
    record_id, revision, timestamp, fleet, value, *reason = (
        row[key].strip() for key in FIELDS[name]
    )
    if not record_id or not fleet:
        raise ValueError("record ID and fleet are required")
    revision = bounded_int(revision, 1)
    timestamp = datetime.fromisoformat(timestamp)
    if timestamp.tzinfo is not None:
        raise ValueError("expected a timezone-free site-local timestamp")
    if name == "plans":
        if timestamp.hour not in (6, 18) or any(
            (timestamp.minute, timestamp.second, timestamp.microsecond)
        ):
            raise ValueError("shift starts must be exactly 06:00 or 18:00")
        return record_id, revision, timestamp, fleet, bounded_int(value, 0)
    if name == "trips":
        return record_id, revision, timestamp, fleet, bounded_int(value, 1)
    label = DELAY_CODES.get(reason[0].casefold())
    if label is None:
        raise ValueError("unknown delay reason")
    if timestamp.hour >= 18:
        shift_start = timestamp.replace(hour=18, minute=0, second=0, microsecond=0)
    elif timestamp.hour >= 6:
        shift_start = timestamp.replace(hour=6, minute=0, second=0, microsecond=0)
    else:
        shift_start = (timestamp - timedelta(days=1)).replace(
            hour=18, minute=0, second=0, microsecond=0
        )
    minutes = bounded_int(value, 1, 720)
    if timestamp + timedelta(minutes=minutes) > shift_start + timedelta(hours=12):
        raise ValueError("delay segment must end within its starting shift")
    return record_id, revision, timestamp, fleet, minutes, label


def read_extracts(source):
    extracted, rejects = {}, []
    for name, fields in FIELDS.items():
        path = source / f"{name}.csv"
        with path.open(encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            if reader.fieldnames != list(fields):
                raise ValueError(f"{path.name}: expected header {', '.join(fields)}")
            records = []
            for row in reader:
                try:
                    records.append(typed_row(name, row))
                except ValueError as error:
                    payload = json.dumps(list(row.items()), ensure_ascii=False)
                    fingerprint = hashlib.sha256(f"{name}:{payload}".encode()).hexdigest()
                    rejects.append((fingerprint, name, payload, str(error)))
            extracted[name] = records
    return extracted, rejects


def validate_mart(connection):
    duplicate = connection.execute("""
        SELECT shift_start, fleet FROM mart.fact_shift_plan
        GROUP BY shift_start, fleet HAVING count(*) > 1 LIMIT 1
    """).fetchone()
    if duplicate:
        raise ValueError(f"multiple plans for shift and fleet {duplicate}")
    for table in ("fact_trip", "fact_delay"):
        orphan = connection.execute(f"""
            SELECT event.record_id FROM mart.{table} AS event
            ANTI JOIN mart.fact_shift_plan AS plan USING (shift_start, fleet)
            LIMIT 1
        """).fetchone()
        if orphan:
            raise ValueError(f"{table}: no shift plan for event {orphan[0]}")


def load(database: Path, source: Path):
    events, rejects = read_extracts(source)
    result = LoadResult(rejected=len(rejects))
    database.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(database)) as connection:
        connection.begin()
        try:
            connection.execute(SCHEMA.read_text(encoding="utf-8"))
            for name, rows in events.items():
                placeholders = ", ".join("?" for _ in FIELDS[name])
                result.inserted[name] = 0
                if not rows:
                    continue
                connection.execute(f"""
                    CREATE OR REPLACE TEMP TABLE incoming AS
                    SELECT * FROM raw.{name} WHERE false
                """)
                connection.executemany(f"INSERT INTO incoming VALUES ({placeholders})", rows)
                # An identical replay is fine. Reusing a revision for changed data is not.
                conflict = connection.execute(f"""
                    SELECT record_id, revision FROM (
                        SELECT DISTINCT * FROM (
                            SELECT * FROM incoming
                            UNION ALL
                            SELECT existing.* FROM raw.{name} AS existing
                            SEMI JOIN incoming USING (record_id, revision)
                        )
                    )
                    GROUP BY record_id, revision HAVING count(*) > 1 LIMIT 1
                """).fetchone()
                if conflict:
                    raise ValueError(f"{name}: conflicting revision {conflict}")
                result.inserted[name] = connection.execute(f"""
                    INSERT INTO raw.{name} SELECT DISTINCT * FROM incoming
                    ON CONFLICT DO NOTHING
                """).fetchone()[0]
            for reject in rejects:
                result.new_rejects += connection.execute("""
                    INSERT INTO raw.rejects VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING
                """, reject).fetchone()[0]
            validate_mart(connection)
            connection.execute("DELETE FROM mart.shift_snapshot")
            connection.execute("INSERT INTO mart.shift_snapshot SELECT * FROM mart.shift_performance")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return result
