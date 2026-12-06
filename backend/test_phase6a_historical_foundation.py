"""Isolated tests for Phase 6A Historical Multi-Hazard Dataset Foundation."""

from __future__ import annotations

from datetime import date, timedelta
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_p6a_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "p6a_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-phase6a-2026"

from inference_utils import EXPECTED_FEATURE_NAMES, load_temperature_model  # noqa: E402
from operations_repository import SQLiteOperationsRepository  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402


class TestPhase6AHistoricalFoundation(unittest.TestCase):
    def _new_repo(self, name: str) -> tuple[PlatformRepository, Path]:
        db_path = Path(_TEST_TMP_DIR) / f"{name}.db"
        if db_path.exists():
            db_path.unlink()
        ops = SQLiteOperationsRepository(db_path=db_path)
        return PlatformRepository(ops), db_path

    def test_1_migration_v9_and_all_9_hazards_schema_validation(self) -> None:
        repo, db_path = self._new_repo("t1_9hazards")
        with sqlite3.connect(str(db_path)) as conn:
            ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            self.assertGreaterEqual(ver, 9)

        # Seed 1 valid historical record for every one of the 9 hazards
        nine_records = [
            {
                "hazard_type": "Heatwave",
                "source_id": "SRC-OPENMETEO-WEATHER",
                "source_record_id": "hw-2026-05-10-yam",
                "location_id": "yamnampet-tg",
                "latitude": 17.4547,
                "longitude": 78.6611,
                "observed_at": "2026-05-10",
                "measurements": {
                    "temperature_2m_max": 43.2,
                    "temperature_2m_min": 28.1,
                    "temperature_2m_mean": 35.4,
                    "relative_humidity_2m_mean": 31.0,
                    "wind_speed_10m_max": 12.5,
                    "shortwave_radiation_sum": 24.1,
                },
            },
            {
                "hazard_type": "Flood",
                "source_id": "SRC-OM-FLOOD",
                "source_record_id": "fl-2026-08-12-patna",
                "location_id": "patna-br",
                "latitude": 25.5941,
                "longitude": 85.1376,
                "observed_at": "2026-08-12T06:00:00Z",
                "measurements": {"river_discharge_m3s": 18250.5, "river_stage_m": 48.2},
            },
            {
                "hazard_type": "Cyclone",
                "source_id": "SRC-GDACS-IND",
                "source_record_id": "cyc-2025-10-24-od",
                "latitude": 20.2961,
                "longitude": 85.8245,
                "observed_at": "2025-10-24T12:00:00+05:30",
                "measurements": {"max_sustained_wind_kmh": 135.0, "min_central_pressure_hpa": 972.0},
            },
            {
                "hazard_type": "Earthquake",
                "source_id": "SRC-USGS-EQ",
                "source_record_id": "eq-us7000-test",
                "latitude": 26.1445,
                "longitude": 91.7362,
                "observed_at": "2026-10-01T03:30:00Z",
                "measurements": {"magnitude": 4.8, "depth_km": 18.5},
            },
            {
                "hazard_type": "Landslide",
                "source_id": "SRC-NDMA-SACHET",
                "source_record_id": "ls-2026-07-19-uk",
                "latitude": 30.3165,
                "longitude": 78.0322,
                "observed_at": "2026-07-19",
                "measurements": {"rainfall_24h_mm": 185.0, "susceptibility_index": 0.82},
            },
            {
                "hazard_type": "Drought",
                "source_id": "SRC-GDACS-IND",
                "source_record_id": "dr-2026-06-01-mh",
                "latitude": 21.1458,
                "longitude": 79.0882,
                "observed_at": "2026-06-01",
                "measurements": {"spi_value": -1.85, "rainfall_deficit_pct": 42.0},
            },
            {
                "hazard_type": "Forest Fire",
                "source_id": "SRC-NASA-FIRMS",
                "source_record_id": "ff-2026-04-02-cg",
                "latitude": 21.2514,
                "longitude": 81.6296,
                "observed_at": "2026-04-02T08:15:00Z",
                "quality_status": "UNVERIFIED_SCREENING",
                "measurements": {"brightness_k": 334.5, "frp_mw": 19.8},
                "attributes": {"satellite": "N", "instrument": "VIIRS", "confidence": "h"},
            },
            {
                "hazard_type": "Severe Storm",
                "source_id": "SRC-NDMA-SACHET",
                "source_record_id": "ss-2026-05-18-dl",
                "latitude": 28.6139,
                "longitude": 77.2090,
                "observed_at": "2026-05-18T15:00:00+05:30",
                "measurements": {"wind_gust_kmh": 78.0, "precip_mm": 44.5},
            },
            {
                "hazard_type": "Tsunami",
                "source_id": "SRC-USGS-EQ",
                "source_record_id": "ts-2025-12-26-an",
                "latitude": 11.6234,
                "longitude": 92.7265,
                "observed_at": "2025-12-26T01:00:00Z",
                "measurements": {"max_wave_height_m": 0.4, "earthquake_magnitude": 6.4},
            },
        ]

        res = repo.register_and_archive_historical_dataset(
            dataset_name="kavach-9hazard-baseline",
            hazard_type="Multi-Hazard",
            version_tag="v1.0.0",
            collection_method="Validated archive seed test",
            geographic_coverage="Selected Indian monitoring points",
            raw_records=nine_records,
        )
        self.assertEqual(res["validation_status"], "VALIDATED")
        self.assertEqual(res["valid_count"], 9)
        self.assertEqual(res["rejected_count"], 0)
        self.assertEqual(res["inserted"], 9)

        # Duplicate prevention across a second version upload
        res_dup = repo.register_and_archive_historical_dataset(
            dataset_name="kavach-9hazard-baseline",
            hazard_type="Multi-Hazard",
            version_tag="v1.0.1",
            collection_method="Duplicate check",
            geographic_coverage="Selected Indian monitoring points",
            raw_records=nine_records,
        )
        self.assertEqual(res_dup["inserted"], 0)
        self.assertEqual(res_dup["duplicates"], 9)

        versions = repo.list_historical_dataset_versions()
        self.assertEqual(len(versions), 2)

        # Verify UTC -> IST normalization for Flood record (06:00Z -> 11:30+05:30)
        fl = repo.list_historical_hazard_records(hazard_type="Flood")
        self.assertEqual(len(fl), 1)
        self.assertEqual(fl[0]["observed_at"], "2026-08-12T11:30:00+05:30")
        self.assertEqual(fl[0]["measurements"]["river_discharge_m3s_unit"], "m3/s")

    def test_2_validation_rejects_bad_coords_missing_vals_forecast_and_future(self) -> None:
        repo, _ = self._new_repo("t2_rejects")
        future_date = (date.today() + timedelta(days=5)).isoformat()
        bad_records = [
            # Outside India (Lahore)
            {
                "hazard_type": "Earthquake",
                "source_id": "SRC-USGS-EQ",
                "source_record_id": "bad-outside",
                "latitude": 31.52,
                "longitude": 74.35,
                "observed_at": "2026-10-01",
                "measurements": {"magnitude": 4.5},
            },
            # Invalid coordinate (0, 0)
            {
                "hazard_type": "Earthquake",
                "source_id": "SRC-USGS-EQ",
                "source_record_id": "bad-zero",
                "latitude": 0.0,
                "longitude": 0.0,
                "observed_at": "2026-10-01",
                "measurements": {"magnitude": 4.5},
            },
            # Missing required measurement
            {
                "hazard_type": "Earthquake",
                "source_id": "SRC-USGS-EQ",
                "source_record_id": "bad-missing-mag",
                "latitude": 26.14,
                "longitude": 91.73,
                "observed_at": "2026-10-01",
                "measurements": {"depth_km": 10.0},
            },
            # Forecast flag = 1 rejected
            {
                "hazard_type": "Flood",
                "source_id": "SRC-OM-FLOOD",
                "source_record_id": "bad-forecast",
                "latitude": 25.59,
                "longitude": 85.13,
                "observed_at": "2026-10-01",
                "is_forecast": 1,
                "measurements": {"river_discharge_m3s": 1200.0},
            },
            # Future date rejected
            {
                "hazard_type": "Flood",
                "source_id": "SRC-OM-FLOOD",
                "source_record_id": "bad-future",
                "latitude": 25.59,
                "longitude": 85.13,
                "observed_at": future_date,
                "measurements": {"river_discharge_m3s": 1200.0},
            },
        ]
        res = repo.register_and_archive_historical_dataset(
            dataset_name="kavach-invalid-test",
            hazard_type="Multi-Hazard",
            version_tag="v0.1",
            collection_method="Negative test",
            geographic_coverage="India",
            raw_records=bad_records,
        )
        self.assertEqual(res["validation_status"], "FAILED")
        self.assertEqual(res["valid_count"], 0)
        self.assertEqual(res["rejected_count"], 5)
        self.assertEqual(len(repo.list_historical_hazard_records()), 0)

    def test_3_heatwave_pilot_30_feature_export_and_existing_data_preservation(self) -> None:
        repo, _ = self._new_repo("t3_hw_pilot")
        # Seed 14 contiguous daily rows into historical_weather_observations + 1 GloFAS row
        with repo.ops._connect() as conn:
            conn.execute(
                """
                INSERT INTO hazard_observations (
                    observation_id, source_id, hazard_type, observation_type,
                    canonical_location_id, source_location_name, state, district,
                    latitude, longitude, geographic_precision, metric_name, metric_value,
                    unit, observed_at, retrieved_at, data_classification, quality_status, created_at
                ) VALUES (
                    'OBS-GLOFAS-KEEP-P6A', 'SRC-OM-FLOOD', 'Flood', 'RIVER_DISCHARGE',
                    'musi-hyderabad-tg', 'Musi River', 'Telangana', 'Hyderabad',
                    17.3753, 78.4744, 'BASIN_NODE', 'river_discharge', 95.0,
                    'm3/s', '2026-11-28', '2026-11-28T10:00:00+05:30', 'LIVE', 'MODEL_SCREENING', '2026-11-28T10:00:00+05:30'
                )
                """
            )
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
                    ) VALUES (?, 'SRC-OPENMETEO-WEATHER', 'yamnampet-tg', 'Yamnampet',
                              'Telangana', 'Medchal-Malkajgiri', 17.4547, 78.6611, ?, 'Asia/Kolkata',
                              ?, 20.0, 26.0, 48.0, 11.0, 19.5,
                              '°C', '%', 'km/h', 'MJ/m²',
                              'HISTORICAL', 'VERIFIED', 'Open-Meteo', 'https://archive-api.open-meteo.com/v1/archive',
                              0, '2026-11-30T19:00:00+05:30', '2026-11-30T19:00:00+05:30')
                    """,
                    (f"WOBS-TEST-{i}", d_str, 32.0 + (i * 0.2)),
                )

        pilot = repo.build_heatwave_pilot_dataset_from_archive("yamnampet-tg")
        self.assertEqual(pilot["source_rows"], 14)
        self.assertEqual(pilot["feature_rows"], 9)  # 14 - 5 = 9 5-day windows
        self.assertEqual(pilot["feature_columns"], EXPECTED_FEATURE_NAMES)

        # Verify compatibility with existing 1-day RF model without modifying it
        model, _ = load_temperature_model()
        preds = model.predict(pilot["X"])
        self.assertEqual(len(preds), 9)

        # Verify GloFAS observation preserved
        self.assertEqual(len(repo.list_hazard_observations(hazard_type="Flood")), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
