"""Isolated tests for Phase 6B historical backfills and Heatwave evaluation pipeline."""

from __future__ import annotations

from datetime import date, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_p6b_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "p6b_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-phase6b-2026"

from heatwave_evaluation import evaluate_heatwave_models_on_archive  # noqa: E402
from historical_backfill import (  # noqa: E402
    backfill_multi_district_weather,
    backfill_usgs_earthquakes,
    register_adm2_district_centroids,
)
from operations_repository import SQLiteOperationsRepository  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402


class TestPhase6BBackfillAndEvaluation(unittest.TestCase):
    def _new_repo(self, name: str) -> PlatformRepository:
        db_path = Path(_TEST_TMP_DIR) / f"{name}.db"
        if db_path.exists():
            db_path.unlink()
        return PlatformRepository(SQLiteOperationsRepository(db_path=db_path))

    def test_1_usgs_earthquake_backfill_idempotency_resume_and_geo_filter(self) -> None:
        repo = self._new_repo("t1_usgs")
        mock_geojson = {
            "type": "FeatureCollection",
            "features": [
                {
                    "id": "us_eq_assam_01",
                    "properties": {
                        "mag": 4.6,
                        "place": "12 km N of Guwahati, India",
                        "time": 1793491200000,  # 2026-10-31T00:00:00Z -> 2026-10-31T05:30:00+05:30
                        "status": "reviewed",
                        "magType": "mb",
                        "tsunami": 0,
                        "url": "https://earthquake.usgs.gov/earthquakes/eventpage/us_eq_assam_01",
                    },
                    "geometry": {"type": "Point", "coordinates": [91.7362, 26.1445, 14.2]},
                },
                {
                    # Outside India (Lahore) -> must be rejected by India boundary validator
                    "id": "us_eq_outside_02",
                    "properties": {"mag": 4.9, "place": "Near Lahore", "time": 1793494800000, "status": "reviewed"},
                    "geometry": {"type": "Point", "coordinates": [74.3587, 31.5204, 10.0]},
                },
            ],
        }

        with patch("historical_backfill.requests.get") as mock_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.raise_for_status.return_value = None
            mock_get.return_value.json.return_value = mock_geojson

            res1 = backfill_usgs_earthquakes(
                repo,
                start_date="2026-10-01",
                end_date="2026-11-15",
                chunk_days=60,
                max_chunks=1,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(res1["status"], "COMPLETED")
            self.assertEqual(res1["fetched_raw"], 2)
            self.assertEqual(res1["inserted"], 1)
            self.assertEqual(res1["rejected"], 1)

            # Idempotent re-run on same window -> 0 inserted, 1 duplicate
            res2 = backfill_usgs_earthquakes(
                repo,
                start_date="2026-10-01",
                end_date="2026-11-15",
                chunk_days=60,
                max_chunks=1,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(res2["inserted"], 0)
            self.assertEqual(res2["duplicates"], 1)

        recs = repo.list_historical_hazard_records(hazard_type="Earthquake")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["state"], "Assam")
        self.assertEqual(recs[0]["measurements"]["magnitude"], 4.6)
        self.assertEqual(recs[0]["measurements"]["depth_km"], 14.2)
        self.assertTrue(recs[0]["observed_at"].endswith("+05:30"))

        # Checkpoint resume without start_date starts after 2026-10-31 -> 2026-11-01
        with patch("historical_backfill.requests.get") as mock_get2:
            mock_get2.return_value.status_code = 200
            mock_get2.return_value.raise_for_status.return_value = None
            mock_get2.return_value.json.return_value = {"type": "FeatureCollection", "features": []}
            res3 = backfill_usgs_earthquakes(
                repo,
                end_date="2026-11-10",
                chunk_days=30,
                max_chunks=1,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(res3["start_date"], "2026-11-02")

    def test_2_adm2_district_registration_and_multi_district_weather_backfill(self) -> None:
        repo = self._new_repo("t2_adm2")
        reg1 = register_adm2_district_centroids(repo)
        self.assertEqual(reg1["registered_count"], 10)
        self.assertEqual(reg1["failed"], [])

        # Re-running avoids duplicate location registrations
        reg2 = register_adm2_district_centroids(repo)
        self.assertEqual(reg2["registered_count"], 0)
        self.assertEqual(reg2["already_present_count"], 10)

        # Backfill 2 newly registered districts with mocked Open-Meteo Archive payload
        dates = [(date(2026, 11, 15) + timedelta(days=i)).isoformat() for i in range(14)]
        mock_archive = {
            "daily": {
                "time": dates,
                "temperature_2m_max": [31.5 for _ in dates],
                "temperature_2m_min": [20.5 for _ in dates],
                "temperature_2m_mean": [26.0 for _ in dates],
                "relative_humidity_2m_mean": [55.0 for _ in dates],
                "wind_speed_10m_max": [12.0 for _ in dates],
                "shortwave_radiation_sum": [18.0 for _ in dates],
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
            mock_get.return_value.json.return_value = mock_archive

            bkf = backfill_multi_district_weather(
                repo,
                lookback_days=14,
                max_locations_per_run=2,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(bkf["status"], "CONNECTED")
            self.assertEqual(bkf["targeted_locations"], 2)
            self.assertEqual(bkf["inserted"], 28)

    def test_3_heatwave_historical_evaluation_causal_and_out_of_sample(self) -> None:
        repo = self._new_repo("t3_eval")
        with repo.ops._connect() as conn:
            for loc_id, state, dist, lat, lon in (
                ("yamnampet-tg", "Telangana", "Medchal-Malkajgiri", 17.4547, 78.6611),
                ("hyderabad-tg", "Telangana", "Hyderabad", 17.3850, 78.4867),
            ):
                for i in range(14):
                    d_str = (date(2026, 11, 15) + timedelta(days=i)).isoformat()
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
                        ) VALUES (?, 'SRC-OPENMETEO-WEATHER', ?, ?, ?, ?, ?, ?, ?, 'Asia/Kolkata',
                                  ?, 19.0, 25.0, 50.0, 10.0, 18.0,
                                  '°C', '%', 'km/h', 'MJ/m²',
                                  'HISTORICAL', 'VERIFIED', 'Open-Meteo', 'https://archive-api.open-meteo.com/v1/archive',
                                  0, '2026-11-30T19:00:00+05:30', '2026-11-30T19:00:00+05:30')
                        """,
                        (f"WOBS-{loc_id}-{i}", loc_id, loc_id, state, dist, lat, lon, d_str, 30.0 + (i * 0.3)),
                    )

        ev = evaluate_heatwave_models_on_archive(repo, location_ids=["yamnampet-tg", "hyderabad-tg"])
        self.assertEqual(ev["evaluated_locations"], 2)
        self.assertEqual(ev["total_1d_samples"], 18)  # 9 per location

        yam = next(p for p in ev["per_location"] if p["location_id"] == "yamnampet-tg")
        hyd = next(p for p in ev["per_location"] if p["location_id"] == "hyderabad-tg")
        self.assertEqual(yam["mod_1d_rf"]["evaluation_regime"], "OUT_OF_SAMPLE_VALIDATED_SITE")
        self.assertEqual(hyd["mod_1d_rf"]["evaluation_regime"], "OUTSIDE_TRAINING_COVERAGE_DIAGNOSTIC")
        self.assertEqual(yam["mod_1d_rf"]["date_start"], "2026-11-20")
        self.assertEqual(yam["mod_1d_rf"]["date_end"], "2026-11-28")
        self.assertIsNotNone(yam["mod_1d_rf"]["mae"])
        self.assertIsNotNone(yam["mod_1d_rf"]["rmse"])
        self.assertEqual(yam["mod_3d_ridge"]["status"], "REQUIRES_15_PLUS_DAYS_AND_NWP_ARCHIVE")


if __name__ == "__main__":
    unittest.main(verbosity=2)
