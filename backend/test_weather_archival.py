"""Isolated tests for automated historical weather archival (KAVACH P0)."""

from __future__ import annotations

from datetime import date, timedelta
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import requests

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_weather_archival_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "weather_archival_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-weather-archival-2026"

from ingestion.engine import IngestionEngine  # noqa: E402
from ingestion.weather_archival import OpenMeteoHistoricalWeatherAdapter  # noqa: E402
from operations_repository import SQLiteOperationsRepository  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402
from scheduler import IngestionScheduler  # noqa: E402


def _mock_archive_payload(dates: list[str], overrides: dict | None = None, units: dict | None = None) -> dict:
    n = len(dates)
    daily = {
        "time": dates,
        "temperature_2m_max": [33.5 for _ in range(n)],
        "temperature_2m_min": [21.2 for _ in range(n)],
        "temperature_2m_mean": [26.8 for _ in range(n)],
        "relative_humidity_2m_mean": [54.0 for _ in range(n)],
        "wind_speed_10m_max": [14.2 for _ in range(n)],
        "shortwave_radiation_sum": [18.4 for _ in range(n)],
    }
    if overrides:
        daily.update(overrides)
    daily_units = {
        "temperature_2m_max": "°C",
        "temperature_2m_min": "°C",
        "temperature_2m_mean": "°C",
        "relative_humidity_2m_mean": "%",
        "wind_speed_10m_max": "km/h",
        "shortwave_radiation_sum": "MJ/m²",
    }
    if units:
        daily_units.update(units)
    return {"daily": daily, "daily_units": daily_units}


class TestHistoricalWeatherArchival(unittest.TestCase):
    def _new_repo(self, name: str) -> tuple[PlatformRepository, Path]:
        db_path = Path(_TEST_TMP_DIR) / f"{name}.db"
        if db_path.exists():
            db_path.unlink()
        ops = SQLiteOperationsRepository(db_path=db_path)
        return PlatformRepository(ops), db_path

    def test_1_migration_v8_schema_and_glofas_preservation(self) -> None:
        repo, db_path = self._new_repo("t1_migration")
        # Seed a GloFAS hazard_observation to verify complete isolation & preservation
        with repo.ops._connect() as conn:
            conn.execute(
                """
                INSERT INTO hazard_observations (
                    observation_id, source_id, hazard_type, observation_type,
                    canonical_location_id, source_location_name, state, district,
                    latitude, longitude, geographic_precision, metric_name, metric_value,
                    unit, observed_at, retrieved_at, data_classification, quality_status, created_at
                ) VALUES (
                    'OBS-GLOFAS-KEEP-1', 'SRC-OM-FLOOD', 'Flood', 'RIVER_DISCHARGE',
                    'musi-hyderabad-tg', 'Musi River', 'Telangana', 'Hyderabad',
                    17.3753, 78.4744, 'BASIN_NODE', 'river_discharge', 95.4,
                    'm3/s', '2026-11-28', '2026-11-28T12:00:00+05:30', 'LIVE', 'MODEL_SCREENING', '2026-11-28T12:00:00+05:30'
                )
                """
            )

        with sqlite3.connect(str(db_path)) as conn:
            ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            self.assertGreaterEqual(ver, 8)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(historical_weather_observations)").fetchall()}
            self.assertTrue(
                {
                    "weather_obs_id",
                    "source_id",
                    "location_id",
                    "observed_date",
                    "timezone",
                    "temperature_2m_max",
                    "temperature_2m_min",
                    "temperature_2m_mean",
                    "relative_humidity_2m_mean",
                    "wind_speed_10m_max",
                    "shortwave_radiation_sum",
                    "temperature_unit",
                    "humidity_unit",
                    "wind_speed_unit",
                    "radiation_unit",
                    "is_forecast",
                    "retrieved_at",
                }.issubset(cols)
            )
            glofas_cnt = conn.execute(
                "SELECT COUNT(*) FROM hazard_observations WHERE observation_id = 'OBS-GLOFAS-KEEP-1'"
            ).fetchone()[0]
            self.assertEqual(glofas_cnt, 1)

    def test_2_multi_location_collection_incremental_resume_and_dedup(self) -> None:
        repo, _ = self._new_repo("t2_multi_inc")
        locs = repo.list_weather_archival_locations()
        self.assertGreaterEqual(len(locs), 10)

        fixed_today = date(2026, 11, 30)
        initial_dates = ["2026-11-26", "2026-11-27", "2026-11-28"]
        adapter = OpenMeteoHistoricalWeatherAdapter(
            provider_lag_days=2,
            initial_lookback_days=3,
            today_fn=lambda: fixed_today,
            sleep_fn=lambda _: None,
        )
        engine = IngestionEngine(repo, adapters=[adapter], max_retries=0)

        with patch("ingestion.weather_archival.requests.get") as mock_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.raise_for_status.return_value = None
            mock_get.return_value.json.return_value = _mock_archive_payload(initial_dates)

            runs = engine.run(source_id="SRC-OPENMETEO-WEATHER", trigger_mode="MANUAL")
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["status"], "CONNECTED")
            expected_total = len(locs) * len(initial_dates)
            self.assertEqual(runs[0]["inserted"], expected_total)
            self.assertEqual(runs[0]["duplicates"], 0)
            self.assertEqual(runs[0]["alerts_created"], 0)

        rows = repo.list_historical_weather_observations(limit=200)
        self.assertEqual(len(rows), expected_total)
        self.assertTrue(all(r["timezone"] == "Asia/Kolkata" for r in rows))
        self.assertTrue(all(r["is_forecast"] == 0 for r in rows))
        self.assertTrue(all(r["radiation_unit"] == "MJ/m²" for r in rows))

        # Second run with same fixed_today: start_date > end_date -> 0 HTTP calls, 0 new rows
        with patch("ingestion.weather_archival.requests.get") as mock_get_2:
            runs_2 = engine.run(source_id="SRC-OPENMETEO-WEATHER", trigger_mode="SCHEDULER")
            self.assertEqual(mock_get_2.call_count, 0)
            self.assertEqual(runs_2[0]["inserted"], 0)

        # Next day (fixed_today = 2026-12-01): resumes incrementally from 2026-11-29 only
        next_today = date(2026, 12, 1)
        adapter_day2 = OpenMeteoHistoricalWeatherAdapter(
            provider_lag_days=2,
            initial_lookback_days=3,
            today_fn=lambda: next_today,
            sleep_fn=lambda _: None,
        )
        engine_day2 = IngestionEngine(repo, adapters=[adapter_day2], max_retries=0)
        with patch("ingestion.weather_archival.requests.get") as mock_get_3:
            mock_get_3.return_value.status_code = 200
            mock_get_3.return_value.raise_for_status.return_value = None
            # Include an overlapping duplicate date (2026-11-28) + new date (2026-11-29) + today forecast (2026-12-01)
            mock_get_3.return_value.json.return_value = _mock_archive_payload(
                ["2026-11-28", "2026-11-29", "2026-12-01"]
            )
            runs_3 = engine_day2.run(source_id="SRC-OPENMETEO-WEATHER", trigger_mode="SCHEDULER")
            # Verify start_date requested was 2026-11-29
            first_call_params = mock_get_3.call_args_list[0].kwargs["params"]
            self.assertEqual(first_call_params["start_date"], "2026-11-29")
            self.assertEqual(first_call_params["end_date"], "2026-11-29")
            self.assertEqual(first_call_params["timezone"], "Asia/Kolkata")
            # 2026-12-01 rejected (not historical), 2026-11-28 deduplicated, 2026-11-29 inserted
            self.assertEqual(runs_3[0]["inserted"], len(locs))
            self.assertEqual(runs_3[0]["duplicates"], len(locs))

        self.assertEqual(len(repo.list_historical_weather_observations(limit=200)), expected_total + len(locs))

    def test_3_data_quality_rejects_missing_nan_invalid_bounds_and_bad_units(self) -> None:
        repo, _ = self._new_repo("t3_quality")
        fixed_today = date(2026, 11, 30)
        adapter = OpenMeteoHistoricalWeatherAdapter(
            provider_lag_days=2,
            initial_lookback_days=6,
            today_fn=lambda: fixed_today,
            sleep_fn=lambda _: None,
        )
        adapter.bind_repository(repo)
        # Keep just one test location
        adapter._resolve_target_locations = lambda: [  # type: ignore[method-assign]
            {
                "location_id": "yamnampet-tg",
                "canonical_name": "Yamnampet",
                "state": "Telangana",
                "district": "Medchal-Malkajgiri",
                "latitude": 17.4547,
                "longitude": 78.6611,
            }
        ]

        # 1 valid row, 5 invalid rows (None, NaN, tmin>tmax, humidity>100, negative wind)
        bad_payload = {
            "daily": {
                "time": [
                    "2026-11-23",
                    "2026-11-24",
                    "2026-11-25",
                    "2026-11-26",
                    "2026-11-27",
                    "2026-11-28",
                ],
                "temperature_2m_max": [32.0, None, float("nan"), 20.0, 31.0, 31.0],
                "temperature_2m_min": [20.0, 19.0, 19.0, 25.0, 20.0, 20.0],
                "temperature_2m_mean": [26.0, 25.0, 25.0, 22.0, 25.0, 25.0],
                "relative_humidity_2m_mean": [50.0, 50.0, 50.0, 50.0, 105.0, 50.0],
                "wind_speed_10m_max": [10.0, 10.0, 10.0, 10.0, 10.0, -2.0],
                "shortwave_radiation_sum": [18.0, 18.0, 18.0, 18.0, 18.0, 18.0],
            },
            "daily_units": {
                "temperature_2m_max": "°C",
                "temperature_2m_min": "°C",
                "temperature_2m_mean": "°C",
                "relative_humidity_2m_mean": "%",
                "wind_speed_10m_max": "km/h",
                "shortwave_radiation_sum": "MJ/m²",
            },
        }
        with patch("ingestion.weather_archival.requests.get") as mock_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.raise_for_status.return_value = None
            mock_get.return_value.json.return_value = bad_payload
            res = adapter.fetch_events([])
            self.assertEqual(res.status, "CONNECTED")
            self.assertEqual(len(res.weather_observations or []), 1)
            self.assertEqual(res.weather_observations[0]["observed_date"], "2026-11-23")

        # Unexpected radiation unit -> location fails cleanly
        bad_unit_payload = _mock_archive_payload(["2026-11-28"], units={"shortwave_radiation_sum": "Wh/m²"})
        with patch("ingestion.weather_archival.requests.get") as mock_get_u:
            mock_get_u.return_value.status_code = 200
            mock_get_u.return_value.raise_for_status.return_value = None
            mock_get_u.return_value.json.return_value = bad_unit_payload
            res_u = adapter.fetch_events([])
            self.assertEqual(res_u.status, "FAILED")
            self.assertEqual(len(res_u.weather_observations or []), 0)

    def test_4_retry_partial_failure_and_scheduler_integration(self) -> None:
        repo, _ = self._new_repo("t4_retry_sched")
        fixed_today = date(2026, 11, 30)
        sleep_calls: list[float] = []
        adapter = OpenMeteoHistoricalWeatherAdapter(
            provider_lag_days=2,
            initial_lookback_days=2,
            max_location_retries=2,
            backoff_base_seconds=0.5,
            sleep_fn=sleep_calls.append,
            today_fn=lambda: fixed_today,
        )
        adapter.bind_repository(repo)
        adapter._resolve_target_locations = lambda: [  # type: ignore[method-assign]
            {
                "location_id": "yamnampet-tg",
                "canonical_name": "Yamnampet",
                "state": "Telangana",
                "district": "Medchal-Malkajgiri",
                "latitude": 17.4547,
                "longitude": 78.6611,
            },
            {
                "location_id": "hyderabad-tg",
                "canonical_name": "Hyderabad",
                "state": "Telangana",
                "district": "Hyderabad",
                "latitude": 17.3850,
                "longitude": 78.4867,
            },
        ]

        # Location 1: transient failure then success on retry; Location 2: persistent 503 failure
        ok_resp = unittest.mock.MagicMock()
        ok_resp.status_code = 200
        ok_resp.raise_for_status.return_value = None
        ok_resp.json.return_value = _mock_archive_payload(["2026-11-27", "2026-11-28"])

        err_exc = requests.Timeout("Simulated Open-Meteo timeout")

        with patch(
            "ingestion.weather_archival.requests.get",
            side_effect=[err_exc, ok_resp, err_exc, err_exc, err_exc],
        ):
            engine = IngestionEngine(repo, adapters=[adapter], max_retries=0)
            scheduler = IngestionScheduler(
                lambda: repo,
                engine_factory=lambda r: engine,
                tick_seconds=30.0,
            )
            # Clear next_run_at so SRC-OPENMETEO-WEATHER is due
            with repo.ops._connect() as conn:
                conn.execute("UPDATE source_registry SET next_run_at = NULL")
            sched_res = scheduler.run_due_sources_once(force_all=False)
            self.assertTrue(sched_res["lease_acquired"])
            self.assertEqual(len(sched_res["executed_sources"]), 1)
            run_summary = sched_res["executed_sources"][0]
            self.assertEqual(run_summary["source_id"], "SRC-OPENMETEO-WEATHER")
            self.assertEqual(run_summary["status"], "DEGRADED")
            self.assertEqual(run_summary["inserted"], 2)
            self.assertGreaterEqual(len(sleep_calls), 3)

        # Verify source_registry & ingestion_runs updated cleanly
        src = next(s for s in repo.list_sources() if s["source_id"] == "SRC-OPENMETEO-WEATHER")
        self.assertEqual(src["config_status"], "DEGRADED")
        self.assertEqual(src["records_ingested"], 2)
        self.assertEqual(src["latest_event_at"], "2026-11-28")
        self.assertIsNotNone(src["next_run_at"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
