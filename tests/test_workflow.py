"""Regression checks for dispatch loading and shift review."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import duckdb

from mine_shift.dashboard import read_dashboard, render_dashboard, render_report
from mine_shift.fixtures import DEMO_FLEET, DEMO_SHIFT, seed, write_extract
from mine_shift.pipeline import load


class ShiftWorkflow(unittest.TestCase):
    def setUp(self):
        workspace = Path("work")
        workspace.mkdir(exist_ok=True)
        sandbox = tempfile.TemporaryDirectory(dir=workspace)
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.database = self.root / "mine.duckdb"
        self.dispatch = self.root / "dispatch"
        seed(self.dispatch)

    def scalar(self, sql):
        with duckdb.connect(str(self.database), read_only=True) as connection:
            return connection.execute(sql).fetchone()[0]

    def test_shift_reconciles_and_late_correction_is_idempotent(self):
        first = load(self.database, self.dispatch / "initial")
        self.assertEqual(first.inserted, {"plans": 72, "trips": 825, "delays": 144})
        self.assertEqual(self.scalar("SELECT sum(target_tonnes) FROM mart.shift_snapshot"), 72 * 1200)
        base = read_dashboard(self.database, {})
        self.assertEqual(base[2][2:5], (1200, 1000, -200))
        self.assertEqual(len(base[5]), 12)

        corrected = load(self.database, self.dispatch / "correction")
        self.assertEqual((corrected.inserted["trips"], corrected.rejected, corrected.new_rejects), (1, 1, 1))
        replay = load(self.database, self.dispatch / "correction")
        self.assertEqual(sum(replay.inserted.values()), 0)
        self.assertEqual(replay.new_rejects, 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM raw.rejects"), 1)
        self.assertEqual(self.scalar("SELECT sum(hauled_tonnes) FROM mart.shift_snapshot"), 82_525)
        updated = read_dashboard(self.database, {})
        self.assertEqual(updated[2][2:5], (1200, 1025, -175))
        self.assertAlmostEqual(updated[2][5], 100 * 1025 / 1200)
        self.assertEqual(updated[2][6:], (10, 105))
        self.assertEqual(updated[4][0], ("Queue at dump point", 80, 1))
        event = next(row for row in updated[5] if row[2] == "T-03-0-00")
        self.assertEqual(event[:5], (datetime(2026, 8, 3, 1), "Haul trip", "T-03-0-00", 2, 125))

        latest = read_dashboard(self.database, {"fleet": ["Fleet B"], "shift": ["2026-08-12 18:00:00"]})
        self.assertEqual(latest[0], "Fleet B")
        self.assertEqual(latest[2][2:5], (1200, 1000, -200))
        self.assertEqual(latest[4][0], ("Weather interruption", 18, 1))
        self.assertTrue(all(row[2].startswith(("T-23-1-", "D-23-1-")) for row in latest[5]))
        for render in (render_dashboard, render_report):
            page = render(updated)
            for expected in ("1,025 t", "1,200 t", "85.4%", "105 min", "T-03-0-00"):
                self.assertIn(expected, page)
        self.assertIn("175 t below plan", render_report(updated))
        self.assertIn("Review queue at dump point", render_report(updated))

    def test_conflicting_revision_and_orphan_leave_last_successful_load(self):
        load(self.database, self.dispatch / "initial")
        demo_event = datetime(2026, 8, 3, 1)
        bad = self.root / "bad"
        write_extract(bad, {"trips": [("T-03-0-00", 1, demo_event, DEMO_FLEET, 125)]})
        with self.assertRaisesRegex(ValueError, "conflicting revision"):
            load(self.database, bad)
        write_extract(bad, {"trips": [
            ("T-03-0-00", 2, demo_event, "Unknown fleet", 125),
            ("T-bad", 1, demo_event, DEMO_FLEET, -1),
        ]})
        with self.assertRaisesRegex(ValueError, "no shift plan"):
            load(self.database, bad)
        self.assertEqual(self.scalar("SELECT count(*) FROM raw.trips"), 825)
        self.assertEqual(self.scalar("SELECT count(*) FROM raw.rejects"), 0)
        self.assertEqual(read_dashboard(self.database, {})[2][3], 1000)

    def test_shift_boundary_and_zero_plan(self):
        extracts = self.root / "zero"
        write_extract(extracts, {
            "plans": [("P-N", 1, DEMO_SHIFT, DEMO_FLEET, 0),
                      ("P-D", 1, "2026-08-03 06:00:00", DEMO_FLEET, 10)],
            "trips": [("T-boundary", 1, "2026-08-03 06:00:00", DEMO_FLEET, 9)],
            "delays": [("D-cross", 1, "2026-08-03 05:55:00", DEMO_FLEET, 10, "queue")],
        })
        result = load(self.database, extracts)
        self.assertEqual(result.rejected, 1)
        night = read_dashboard(self.database, {})
        self.assertEqual(night[2][3], 0)
        self.assertIsNone(night[2][5])
        day = read_dashboard(self.database, {"shift": ["2026-08-03 06:00:00"]})
        self.assertEqual(day[2][3], 9)
        self.assertEqual(day[2][5], 90)

    def test_invalid_filter_is_rejected(self):
        load(self.database, self.dispatch / "initial")
        with self.assertRaisesRegex(ValueError, "Choose a fleet"):
            read_dashboard(self.database, {"fleet": ["' OR 1=1"]})
        with self.assertRaisesRegex(ValueError, "Choose a shift"):
            read_dashboard(self.database, {"shift": ["invalid"]})


if __name__ == "__main__":
    unittest.main()
