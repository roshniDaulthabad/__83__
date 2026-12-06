"""Isolated tests for Phase 7A Indian District Historical Weather Expansion."""

from __future__ import annotations

from datetime import date, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_p7a_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "p7a_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-phase7a-2026"

from historical_backfill import (  # noqa: E402
    backfill_adm2_districts_batch,
    extract_verified_adm2_district_catalog,
    register_adm2_district_centroids,
    register_all_adm2_district_centroids,
)
from operations_repository import SQLiteOperationsRepository  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402


def _mock_openmeteo_archive(days: int = 14) -> dict:
    today_ist = date.today()
    end_d = today_ist - timedelta(days=2)
    dates = [(end_d - timedelta(days=days - 1 - i)).isoformat() for i in range(days)]
    return {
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


class TestPhase7ADistrictExpansion(unittest.TestCase):
    def _new_repo(self, name: str) -> PlatformRepository:
        db_path = Path(_TEST_TMP_DIR) / f"{name}.db"
        if db_path.exists():
            db_path.unlink()
        return PlatformRepository(SQLiteOperationsRepository(db_path=db_path))

    def test_1_adm2_catalog_validation_and_duplicate_registration_prevention(self) -> None:
        cat = extract_verified_adm2_district_catalog()
        self.assertEqual(cat["adm2_id"], "IND-ADM2-76128533")
        self.assertEqual(cat["raw_adm2_count"], 735)
        self.assertEqual(cat["validated_count"], 731)
        self.assertTrue(all(item["latitude"] is not None and item["longitude"] is not None for item in cat["catalog"]))

        repo = self._new_repo("t1_adm2_reg")
        # Register initial 10 districts first (total 20 weather locations)
        register_adm2_district_centroids(repo)
        before_20 = {l["location_id"] for l in repo.list_weather_archival_locations()}
        self.assertEqual(len(before_20), 20)

        # Register all remaining ADM2 centroids
        res1 = register_all_adm2_district_centroids(repo)
        self.assertGreater(res1["newly_registered_count"], 700)
        after_all = {l["location_id"] for l in repo.list_weather_archival_locations()}
        # All 20 original locations preserved intact
        self.assertTrue(before_20.issubset(after_all))

        # Re-running prevents duplicate registrations
        res2 = register_all_adm2_district_centroids(repo)
        self.assertEqual(res2["newly_registered_count"], 0)
        self.assertEqual(res2["total_weather_locations"], res1["total_weather_locations"])

    def test_2_bounded_batch_resume_idempotency_and_partial_failure(self) -> None:
        repo = self._new_repo("t2_batch")
        register_all_adm2_district_centroids(repo, max_new=5)
        total_locs = len(repo.list_weather_archival_locations())
        self.assertEqual(total_locs, 15)  # 10 seeded + 5 ADM2

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.raise_for_status.return_value = None
        ok_resp.json.return_value = _mock_openmeteo_archive(14)

        # Batch 1: 3 locations, all succeed -> 42 rows inserted, 12 pending
        with patch("ingestion.weather_archival.requests.get", return_value=ok_resp):
            b1 = backfill_adm2_districts_batch(
                repo,
                lookback_days=14,
                max_locations_per_run=3,
                inter_location_sleep_seconds=0.0,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(b1["status"], "CONNECTED")
            self.assertEqual(b1["succeeded_count"], 3)
            self.assertEqual(b1["failed_count"], 0)
            self.assertEqual(b1["pending_count"], 12)
            self.assertEqual(b1["inserted"], 42)

        # Batch 2: next 2 locations -> first succeeds, second fails all retries -> DEGRADED, failed_locations recorded
        timeout_exc = requests.Timeout("Simulated Open-Meteo timeout")
        with patch(
            "ingestion.weather_archival.requests.get",
            side_effect=[ok_resp, timeout_exc, timeout_exc, timeout_exc],
        ):
            b2 = backfill_adm2_districts_batch(
                repo,
                lookback_days=14,
                max_locations_per_run=2,
                inter_location_sleep_seconds=0.0,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(b2["status"], "DEGRADED")
            self.assertEqual(b2["already_up_to_date_count"], 3)
            self.assertEqual(b2["succeeded_count"], 1)
            self.assertEqual(b2["failed_count"], 1)
            self.assertEqual(b2["inserted"], 14)

        # Verify total archived rows = 42 + 14 = 56 across 4 locations
        self.assertEqual(len(repo.list_historical_weather_observations(limit=500)), 56)


if __name__ == "__main__":
    unittest.main(verbosity=2)
