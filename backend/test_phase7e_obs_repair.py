"""Isolated tests for Phase 7E Historical Observation Completeness Repair."""

from __future__ import annotations

from datetime import date, timedelta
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

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_p7e_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "p7e_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-phase7e-2026"

from historical_backfill import repair_yamnampet_observation_completeness  # noqa: E402
from operations_repository import SQLiteOperationsRepository  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402


class TestPhase7EObsRepair(unittest.TestCase):
    def test_1_migration_v11_precipitation_and_14_day_completeness_repair(self) -> None:
        db_path = Path(_TEST_TMP_DIR) / "t1_p7e.db"
        if db_path.exists():
            db_path.unlink()
        repo = PlatformRepository(SQLiteOperationsRepository(db_path=db_path))

        # Seed existing 14 days (2026-11-15..2026-11-28) with precipitation_sum = NULL
        with repo.ops._connect() as conn:
            ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            self.assertGreaterEqual(ver, 11)
            for i in range(14):
                d_str = (date(2026, 11, 15) + timedelta(days=i)).isoformat()
                conn.execute(
                    """
                    INSERT INTO historical_weather_observations (
                        weather_obs_id, source_id, location_id, location_name,
                        state, district, latitude, longitude, observed_date, timezone,
                        temperature_2m_max, temperature_2m_min, temperature_2m_mean,
                        relative_humidity_2m_mean, wind_speed_10m_max, shortwave_radiation_sum,
                        precipitation_sum,
                        temperature_unit, humidity_unit, wind_speed_unit, radiation_unit, precipitation_unit,
                        data_classification, quality_status, provider_name, api_endpoint,
                        is_forecast, retrieved_at, created_at
                    ) VALUES (?, 'SRC-OPENMETEO-WEATHER', 'yamnampet-tg', 'Yamnampet',
                              'Telangana', 'Medchal-Malkajgiri', 17.4547, 78.6611, ?, 'Asia/Kolkata',
                              31.5, 19.5, 25.5, 50.0, 11.0, 18.0,
                              NULL, '°C', '%', 'km/h', 'MJ/m²', 'mm',
                              'HISTORICAL', 'VERIFIED', 'Open-Meteo', 'https://archive-api.open-meteo.com/v1/archive',
                              0, '2026-11-30T19:00:00+05:30', '2026-11-30T19:00:00+05:30')
                    """,
                    (f"W-EXIST-{i}", d_str),
                )

        # Mock Open-Meteo Archive payload for 2026-11-10..2026-11-28 (19 days)
        all_dates = [(date(2026, 11, 10) + timedelta(days=i)).isoformat() for i in range(19)]
        mock_payload = {
            "daily": {
                "time": all_dates,
                "temperature_2m_max": [33.0 for _ in all_dates],
                "temperature_2m_min": [21.0 for _ in all_dates],
                "temperature_2m_mean": [27.0 for _ in all_dates],
                "relative_humidity_2m_mean": [52.0 for _ in all_dates],
                "wind_speed_10m_max": [12.0 for _ in all_dates],
                "shortwave_radiation_sum": [19.0 for _ in all_dates],
                "precipitation_sum": [0.0 if i % 4 else 2.4 for i in range(19)],
            },
            "daily_units": {
                "temperature_2m_max": "°C",
                "temperature_2m_min": "°C",
                "temperature_2m_mean": "°C",
                "relative_humidity_2m_mean": "%",
                "wind_speed_10m_max": "km/h",
                "shortwave_radiation_sum": "MJ/m²",
                "precipitation_sum": "mm",
            },
        }

        with patch("ingestion.weather_archival.requests.get") as mock_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.raise_for_status.return_value = None
            mock_get.return_value.json.return_value = mock_payload

            res = repair_yamnampet_observation_completeness(repo)
            self.assertEqual(res["inserted_new_days"], 5)  # 2026-11-10..14
            self.assertEqual(res["precip_repaired_existing_days"], 14)  # 2026-11-15..28
            self.assertEqual(res["already_complete_days"], 0)

            # Re-running is idempotent: 0 inserted, 0 repaired, 19 already complete
            res2 = repair_yamnampet_observation_completeness(repo)
            self.assertEqual(res2["inserted_new_days"], 0)
            self.assertEqual(res2["precip_repaired_existing_days"], 0)
            self.assertEqual(res2["already_complete_days"], 19)

        with sqlite3.connect(str(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM historical_weather_observations WHERE location_id = 'yamnampet-tg' ORDER BY observed_date"
            ).fetchall()
            self.assertEqual(len(rows), 19)
            self.assertEqual(rows[0]["observed_date"], "2026-11-10")
            self.assertEqual(rows[-1]["observed_date"], "2026-11-28")
            self.assertTrue(all(r["precipitation_sum"] is not None for r in rows))
            self.assertTrue(all(r["precipitation_unit"] == "mm" for r in rows))
            # Existing 2026-11-15 row kept original tmax=31.5 (not overwritten with 33.0!)
            nov15 = next(r for r in rows if r["observed_date"] == "2026-11-15")
            self.assertEqual(nov15["temperature_2m_max"], 31.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
