"""Isolated tests for Phase 7C Historical NWP Forecast-Run Archival."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_p7c_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "p7c_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-phase7c-2026"

from nwp_forecast_archival import (  # noqa: E402
    fetch_and_archive_nwp_pilot,
    persist_nwp_forecast_run,
    validate_and_parse_nwp_run,
)
from operations_repository import SQLiteOperationsRepository  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402


def _mock_single_run_payload(issue_hour_strs: list[str], overrides: dict | None = None, units: dict | None = None) -> dict:
    n = len(issue_hour_strs)
    hourly = {
        "time": issue_hour_strs,
        "temperature_2m": [28.0 + i * 0.5 for i in range(n)],
        "relative_humidity_2m": [55.0 for _ in range(n)],
        "wind_speed_10m": [10.0 for _ in range(n)],
        "shortwave_radiation": [300.0 for _ in range(n)],
    }
    if overrides:
        hourly.update(overrides)
    hourly_units = {
        "time": "iso8601",
        "temperature_2m": "°C",
        "relative_humidity_2m": "%",
        "wind_speed_10m": "km/h",
        "shortwave_radiation": "W/m²",
    }
    if units:
        hourly_units.update(units)
    return {"latitude": 17.4547, "longitude": 78.6611, "hourly": hourly, "hourly_units": hourly_units}


class TestPhase7CNwpForecastArchival(unittest.TestCase):
    def _new_repo(self, name: str) -> tuple[PlatformRepository, Path]:
        db_path = Path(_TEST_TMP_DIR) / f"{name}.db"
        if db_path.exists():
            db_path.unlink()
        return PlatformRepository(SQLiteOperationsRepository(db_path=db_path)), db_path

    def test_1_issue_valid_lead_times_separate_runs_and_duplicate_prevention(self) -> None:
        repo, db_path = self._new_repo("t1_nwp")
        with sqlite3.connect(str(db_path)) as conn:
            ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            self.assertGreaterEqual(ver, 10)

        # Two separate runs (00Z and 12Z) with overlapping valid time 2026-11-24T12:00Z
        p_00z = _mock_single_run_payload(["2026-11-24T00:00", "2026-11-24T12:00", "2026-11-25T00:00"])
        p_12z = _mock_single_run_payload(["2026-11-24T12:00", "2026-11-25T00:00"])

        with patch("nwp_forecast_archival.requests.get") as mock_get:
            r0 = unittest.mock.MagicMock(status_code=200)
            r0.raise_for_status.return_value = None
            r0.json.return_value = p_00z
            r1 = unittest.mock.MagicMock(status_code=200)
            r1.raise_for_status.return_value = None
            r1.json.return_value = p_12z
            mock_get.side_effect = [r0, r1]

            res1 = fetch_and_archive_nwp_pilot(
                repo,
                location_id="yamnampet-tg",
                run_cycles=("2026-11-24T00:00", "2026-11-24T12:00"),
                sleep_fn=lambda _: None,
            )
            self.assertEqual(res1["runs_succeeded"], 2)
            self.assertEqual(res1["total_inserted"], (3 + 2) * 4)  # 20 rows (4 vars/step)
            self.assertEqual(res1["total_duplicates"], 0)

        # Re-archiving 00Z run must skip duplicates cleanly
        parsed_00 = validate_and_parse_nwp_run(
            p_00z,
            location_id="yamnampet-tg",
            latitude=17.4547,
            longitude=78.6611,
            issue_time_utc_raw="2026-11-24T00:00",
        )
        dup_res = persist_nwp_forecast_run(repo, parsed_00)
        self.assertEqual(dup_res["inserted"], 0)
        self.assertEqual(dup_res["duplicates"], 12)

        # Verify overlapping valid_time 2026-11-24T12:00Z has TWO separate rows for temperature_2m (lead 12h vs 0h)
        with sqlite3.connect(str(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT issue_time_utc, valid_time_utc, lead_time_hours, data_classification "
                "FROM historical_nwp_forecast_runs "
                "WHERE valid_time_utc = '2026-11-24T12:00:00Z' AND variable_name = 'temperature_2m' "
                "ORDER BY issue_time_utc ASC"
            ).fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["issue_time_utc"], "2026-11-24T00:00:00Z")
            self.assertEqual(rows[0]["lead_time_hours"], 12)
            self.assertEqual(rows[1]["issue_time_utc"], "2026-11-24T12:00:00Z")
            self.assertEqual(rows[1]["lead_time_hours"], 0)
            self.assertEqual(rows[0]["data_classification"], "FORECAST_RUN")

    def test_2_validation_rejects_bad_coords_timestamps_units_nan_and_observations(self) -> None:
        valid_p = _mock_single_run_payload(["2026-11-24T00:00", "2026-11-24T01:00"])

        # 1. Observation masquerading as forecast
        obs_p = dict(valid_p, data_classification="HISTORICAL")
        with self.assertRaises(ValueError):
            validate_and_parse_nwp_run(
                obs_p, location_id="yamnampet-tg", latitude=17.4547, longitude=78.6611, issue_time_utc_raw="2026-11-24T00:00"
            )

        # 2. Outside India coordinates
        with self.assertRaises(ValueError):
            validate_and_parse_nwp_run(
                valid_p, location_id="yamnampet-tg", latitude=31.52, longitude=74.35, issue_time_utc_raw="2026-11-24T00:00"
            )

        # 3. Missing required variable
        miss_p = _mock_single_run_payload(["2026-11-24T00:00"])
        del miss_p["hourly"]["wind_speed_10m"]
        with self.assertRaises(ValueError):
            validate_and_parse_nwp_run(
                miss_p, location_id="yamnampet-tg", latitude=17.4547, longitude=78.6611, issue_time_utc_raw="2026-11-24T00:00"
            )

        # 4. Bad unit
        bad_u = _mock_single_run_payload(["2026-11-24T00:00"], units={"shortwave_radiation": "MJ/m²"})
        with self.assertRaises(ValueError):
            validate_and_parse_nwp_run(
                bad_u, location_id="yamnampet-tg", latitude=17.4547, longitude=78.6611, issue_time_utc_raw="2026-11-24T00:00"
            )

        # 5. Non-finite step & negative lead time skipped; valid step kept
        mixed_p = _mock_single_run_payload(
            ["2026-11-23T23:00", "2026-11-24T00:00", "2026-11-24T01:00"],
            overrides={"temperature_2m": [25.0, float("nan"), 29.0]},
        )
        parsed = validate_and_parse_nwp_run(
            mixed_p, location_id="yamnampet-tg", latitude=17.4547, longitude=78.6611, issue_time_utc_raw="2026-11-24T00:00"
        )
        self.assertEqual(parsed["rejected_steps"], 2)
        self.assertEqual(parsed["accepted_rows"], 4)  # 1 valid step * 4 vars


if __name__ == "__main__":
    unittest.main(verbosity=2)
