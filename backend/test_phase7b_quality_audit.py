"""Isolated tests for Phase 7B read-only weather quality audit & 1-day ML evaluation."""

from __future__ import annotations

from datetime import date, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_p7b_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "p7b_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-phase7b-2026"

from operations_repository import SQLiteOperationsRepository  # noqa: E402
from weather_quality_audit import (  # noqa: E402
    audit_historical_weather_archive,
    run_read_only_1day_heatwave_evaluation,
)


class TestPhase7BQualityAuditAndEvaluation(unittest.TestCase):
    def _new_db(self, name: str) -> Path:
        db_path = Path(_TEST_TMP_DIR) / f"{name}.db"
        if db_path.exists():
            db_path.unlink()
        SQLiteOperationsRepository(db_path=db_path)
        return db_path

    def test_1_audit_detects_missing_dates_bad_bounds_units_timezone_and_dups(self) -> None:
        db_path = self._new_db("t1_audit")
        ops = SQLiteOperationsRepository(db_path=db_path)

        with ops._connect() as conn:
            # Drop unique constraint on a temp check? No, test with real schema:
            # Insert 5 days for yamnampet-tg (1 missing date gap: day 2 missing), 1 bad row for hyderabad-tg
            for idx in (0, 1, 3, 4):
                d_str = (date(2026, 11, 20) + timedelta(days=idx)).isoformat()
                conn.execute(
                    """
                    INSERT INTO historical_weather_observations (
                        weather_obs_id, source_id, location_id, location_name,
                        state, district, latitude, longitude, observed_date, timezone,
                        temperature_2m_max, temperature_2m_min, temperature_2m_mean,
                        relative_humidity_2m_mean, wind_speed_10m_max, shortwave_radiation_sum,
                        temperature_unit, humidity_unit, wind_speed_unit, radiation_unit,
                        data_classification, quality_status, provider_name, api_endpoint,
                        is_forecast, retrieved_at, created_at
                    ) VALUES (?, 'SRC-OPENMETEO-WEATHER', 'yamnampet-tg', 'Yamnampet',
                              'Telangana', 'Medchal-Malkajgiri', 17.4547, 78.6611, ?, 'Asia/Kolkata',
                              32.0, 20.0, 26.0, 50.0, 12.0, 18.0,
                              '°C', '%', 'km/h', 'MJ/m²',
                              'HISTORICAL', 'VERIFIED', 'Open-Meteo', 'https://archive-api.open-meteo.com/v1/archive',
                              0, '2026-11-30T19:00:00+05:30', '2026-11-30T19:00:00+05:30')
                    """,
                    (f"W-YAM-{idx}", d_str),
                )
            # Insert an invalid row: tmin > tmax, RH=120, bad timezone='UTC', bad unit='Wh/m²'
            conn.execute(
                """
                INSERT INTO historical_weather_observations (
                    weather_obs_id, source_id, location_id, location_name,
                    state, district, latitude, longitude, observed_date, timezone,
                    temperature_2m_max, temperature_2m_min, temperature_2m_mean,
                    relative_humidity_2m_mean, wind_speed_10m_max, shortwave_radiation_sum,
                    temperature_unit, humidity_unit, wind_speed_unit, radiation_unit,
                    data_classification, quality_status, provider_name, api_endpoint,
                    is_forecast, retrieved_at, created_at
                ) VALUES ('W-HYD-BAD', 'SRC-OPENMETEO-WEATHER', 'hyderabad-tg', 'Hyderabad',
                          'Telangana', 'Hyderabad', 17.3850, 78.4867, '2026-11-20', 'UTC',
                          20.0, 25.0, 22.0, 120.0, -3.0, 18.0,
                          '°C', '%', 'km/h', 'Wh/m²',
                          'HISTORICAL', 'VERIFIED', 'Open-Meteo', 'https://archive-api.open-meteo.com/v1/archive',
                          0, '2026-11-30T19:00:00+05:30', '2026-11-30T19:00:00+05:30')
                """
            )

        audit = audit_historical_weather_archive(db_path)
        self.assertEqual(audit["sqlite_integrity"], "ok")
        self.assertEqual(audit["actual_total_observations"], 5)
        self.assertEqual(audit["complete_locations_count"], 0)
        self.assertEqual(audit["incomplete_locations_count"], 10)  # all 10 seeded locs incomplete
        qc = audit["quality_checks"]
        self.assertEqual(qc["duplicate_keys_count"], 0)
        self.assertEqual(qc["tmin_gt_tmax_count"], 1)
        self.assertEqual(qc["out_of_bounds_by_var"]["relative_humidity_2m_mean"], 1)
        self.assertEqual(qc["out_of_bounds_by_var"]["wind_speed_10m_max"], 1)
        self.assertEqual(qc["bad_timezone_rows"], 1)
        self.assertEqual(qc["bad_unit_rows"], 1)

    def test_2_read_only_1day_eval_separates_yamnampet_and_insufficient_history(self) -> None:
        db_path = self._new_db("t2_eval")
        ops = SQLiteOperationsRepository(db_path=db_path)
        with ops._connect() as conn:
            # 8 contiguous days for yamnampet-tg -> 3 causal 5-day windows
            for i in range(8):
                d_str = (date(2026, 11, 20) + timedelta(days=i)).isoformat()
                conn.execute(
                    """
                    INSERT INTO historical_weather_observations (
                        weather_obs_id, source_id, location_id, location_name,
                        state, district, latitude, longitude, observed_date, timezone,
                        temperature_2m_max, temperature_2m_min, temperature_2m_mean,
                        relative_humidity_2m_mean, wind_speed_10m_max, shortwave_radiation_sum,
                        temperature_unit, humidity_unit, wind_speed_unit, radiation_unit,
                        data_classification, quality_status, provider_name, api_endpoint,
                        is_forecast, retrieved_at, created_at
                    ) VALUES (?, 'SRC-OPENMETEO-WEATHER', 'yamnampet-tg', 'Yamnampet',
                              'Telangana', 'Medchal-Malkajgiri', 17.4547, 78.6611, ?, 'Asia/Kolkata',
                              ?, 20.0, 26.0, 48.0, 11.0, 19.0,
                              '°C', '%', 'km/h', 'MJ/m²',
                              'HISTORICAL', 'VERIFIED', 'Open-Meteo', 'https://archive-api.open-meteo.com/v1/archive',
                              0, '2026-11-30T19:00:00+05:30', '2026-11-30T19:00:00+05:30')
                    """,
                    (f"W-YAM-{i}", d_str, 31.0 + i * 0.4),
                )
            # 3 days only for hyderabad-tg -> insufficient (<6)
            for i in range(3):
                d_str = (date(2026, 11, 20) + timedelta(days=i)).isoformat()
                conn.execute(
                    """
                    INSERT INTO historical_weather_observations (
                        weather_obs_id, source_id, location_id, location_name,
                        state, district, latitude, longitude, observed_date, timezone,
                        temperature_2m_max, temperature_2m_min, temperature_2m_mean,
                        relative_humidity_2m_mean, wind_speed_10m_max, shortwave_radiation_sum,
                        temperature_unit, humidity_unit, wind_speed_unit, radiation_unit,
                        data_classification, quality_status, provider_name, api_endpoint,
                        is_forecast, retrieved_at, created_at
                    ) VALUES (?, 'SRC-OPENMETEO-WEATHER', 'hyderabad-tg', 'Hyderabad',
                              'Telangana', 'Hyderabad', 17.3850, 78.4867, ?, 'Asia/Kolkata',
                              32.0, 20.0, 26.0, 48.0, 11.0, 19.0,
                              '°C', '%', 'km/h', 'MJ/m²',
                              'HISTORICAL', 'VERIFIED', 'Open-Meteo', 'https://archive-api.open-meteo.com/v1/archive',
                              0, '2026-11-30T19:00:00+05:30', '2026-11-30T19:00:00+05:30')
                    """,
                    (f"W-HYD-{i}", d_str),
                )

        ev = run_read_only_1day_heatwave_evaluation(db_path)
        yam = ev["original_training_coverage"]
        self.assertIsNotNone(yam)
        self.assertEqual(yam["regime"], "OUT_OF_SAMPLE_VALIDATED_SITE")
        self.assertEqual(yam["sample_count"], 3)
        self.assertEqual(yam["date_start"], "2026-11-25")
        self.assertEqual(yam["date_end"], "2026-11-27")
        self.assertIn("hyderabad-tg", ev["insufficient_history_locations"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
