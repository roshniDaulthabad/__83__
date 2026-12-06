"""Isolated tests for NASA FIRMS satellite active-fire intelligence integration."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_nasa_firms_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "nasa_firms_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-nasa-firms-2026"

from ingestion.engine import IngestionEngine  # noqa: E402
from ingestion.nasa_firms import NASAFirmsAdapter  # noqa: E402
from operations_repository import SQLiteOperationsRepository  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402
from scheduler import IngestionScheduler  # noqa: E402

SAMPLE_FIRMS_CSV = (
    "latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,bright_ti5,frp,daynight\n"
    # 1. Valid Hyderabad/Telangana detection (high confidence, 3-digit time 815 -> 08:15 UTC = 13:45 IST)
    "17.3850,78.4867,334.2,0.4,0.4,2026-11-30,815,N,VIIRS,h,2.0NRT,295.1,18.4,D\n"
    # 2. Second detection in same Hyderabad district & day (nominal confidence) -> should NOT create 2nd alert
    "17.3920,78.4910,322.8,0.4,0.4,2026-11-30,0930,N,VIIRS,n,2.0NRT,291.0,9.2,D\n"
    # 3. Valid Nagpur/Maharashtra detection (low confidence)
    "21.1458,79.0882,312.5,0.5,0.5,2026-11-30,1015,N,VIIRS,l,2.0NRT,288.4,4.1,N\n"
    # 4. Foreign coordinate inside bbox but outside India (Lahore, Pakistan) -> must be filtered out
    "31.5204,74.3587,340.0,0.4,0.4,2026-11-30,0820,N,VIIRS,h,2.0NRT,296.0,22.0,D\n"
    # 5. Invalid coordinates (0,0 and NaN) -> must be rejected
    "0.0,0.0,330.0,0.4,0.4,2026-11-30,0825,N,VIIRS,h,2.0NRT,295.0,10.0,D\n"
    "NaN,78.5,330.0,0.4,0.4,2026-11-30,0830,N,VIIRS,h,2.0NRT,295.0,10.0,D\n"
)


class TestNASAFirmsIntegration(unittest.TestCase):
    def _new_repo(self, name: str) -> tuple[PlatformRepository, Path]:
        db_path = Path(_TEST_TMP_DIR) / f"{name}.db"
        if db_path.exists():
            db_path.unlink()
        ops = SQLiteOperationsRepository(db_path=db_path)
        return PlatformRepository(ops), db_path

    def test_1_missing_api_key_reports_not_configured_without_fabricating(self) -> None:
        with patch.dict(os.environ, {"AAROH_NASA_FIRMS_MAP_KEY": ""}):
            adapter = NASAFirmsAdapter(map_key="")
            with patch("ingestion.nasa_firms.requests.get") as mock_get:
                res = adapter.fetch_events([])
                self.assertEqual(mock_get.call_count, 0)
                self.assertEqual(res.status, "NOT_CONFIGURED")
                self.assertEqual(res.events, [])
                self.assertIn("AAROH_NASA_FIRMS_MAP_KEY", res.error_message or "")

    def test_2_retrieval_india_filter_confidence_timestamp_dedup_and_alert_suppression(self) -> None:
        repo, db_path = self._new_repo("t2_firms_core")
        # Seed existing weather & GloFAS records to verify preservation
        with repo.ops._connect() as conn:
            conn.execute(
                """
                INSERT INTO hazard_observations (
                    observation_id, source_id, hazard_type, observation_type,
                    canonical_location_id, source_location_name, state, district,
                    latitude, longitude, geographic_precision, metric_name, metric_value,
                    unit, observed_at, retrieved_at, data_classification, quality_status, created_at
                ) VALUES (
                    'OBS-GLOFAS-KEEP', 'SRC-OM-FLOOD', 'Flood', 'RIVER_DISCHARGE',
                    'musi-hyderabad-tg', 'Musi River', 'Telangana', 'Hyderabad',
                    17.3753, 78.4744, 'BASIN_NODE', 'river_discharge', 90.0,
                    'm3/s', '2026-11-30', '2026-11-30T10:00:00+05:30', 'LIVE', 'MODEL_SCREENING', '2026-11-30T10:00:00+05:30'
                )
                """
            )

        secret_dummy_key = "DUMMY_TEST_MAP_KEY_123456"
        adapter = NASAFirmsAdapter(map_key=secret_dummy_key, sleep_fn=lambda _: None)
        engine = IngestionEngine(repo, adapters=[adapter], max_retries=0)

        with patch("ingestion.nasa_firms.requests.get") as mock_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.raise_for_status.return_value = None
            mock_get.return_value.text = SAMPLE_FIRMS_CSV

            runs_1 = engine.run(source_id="SRC-NASA-FIRMS", trigger_mode="MANUAL")
            self.assertEqual(runs_1[0]["status"], "CONNECTED")
            # 3 valid India rows (2 Hyderabad + 1 Nagpur); Lahore + (0,0) + NaN excluded
            self.assertEqual(runs_1[0]["fetched"], 3)
            self.assertEqual(runs_1[0]["inserted"], 3)
            # Only 1 alert per district/day -> 2 alerts (1 Hyderabad, 1 Nagpur), NOT 3!
            self.assertEqual(runs_1[0]["alerts_created"], 2)

            # Second run with identical CSV -> 3 duplicates, 0 inserted, 0 alerts
            runs_2 = engine.run(source_id="SRC-NASA-FIRMS", trigger_mode="SCHEDULER")
            self.assertEqual(runs_2[0]["inserted"], 0)
            self.assertEqual(runs_2[0]["duplicates"], 3)
            self.assertEqual(runs_2[0]["alerts_created"], 0)

        # Verify persisted events, unverified status, confidence, IST timestamp, and no key leak
        with sqlite3.connect(str(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            evs = conn.execute(
                "SELECT * FROM hazard_events WHERE source_id = 'SRC-NASA-FIRMS' ORDER BY published_at ASC"
            ).fetchall()
            self.assertEqual(len(evs), 3)
            for ev in evs:
                self.assertEqual(ev["hazard_type"], "Forest Fire")
                self.assertEqual(ev["verification_status"], "UNVERIFIED")
                self.assertNotIn(secret_dummy_key, ev["raw_reference"] or "")
                self.assertNotIn(secret_dummy_key, ev["source_url"] or "")
                self.assertTrue(ev["published_at"].endswith("+05:30"))

            # First event: 08:15 UTC -> 13:45 IST, confidence 'h' -> HIGH
            self.assertEqual(evs[0]["published_at"], "2026-11-30T13:45:00+05:30")
            self.assertEqual(evs[0]["source_confidence"], "HIGH")
            excerpt0 = json.loads(evs[0]["raw_payload_excerpt"])
            self.assertEqual(excerpt0["confidence"], "h")
            self.assertEqual(excerpt0["satellite"], "N")
            self.assertEqual(excerpt0["instrument"], "VIIRS")

            # Third event: Nagpur, confidence 'l' -> LOW
            self.assertEqual(evs[2]["source_confidence"], "LOW")
            self.assertEqual(evs[2]["state"], "Maharashtra")

            # GloFAS record untouched
            glofas_cnt = conn.execute(
                "SELECT COUNT(*) FROM hazard_observations WHERE observation_id = 'OBS-GLOFAS-KEEP'"
            ).fetchone()[0]
            self.assertEqual(glofas_cnt, 1)

    def test_3_timeout_retry_partial_dataset_failure_and_scheduler(self) -> None:
        repo, _ = self._new_repo("t3_firms_retry_sched")
        sleep_calls: list[float] = []
        secret_dummy_key = "DUMMY_TEST_MAP_KEY_999"
        adapter = NASAFirmsAdapter(
            datasets=("VIIRS_SNPP_NRT", "MODIS_NRT"),
            map_key=secret_dummy_key,
            max_retries=1,
            backoff_base_seconds=0.5,
            sleep_fn=sleep_calls.append,
        )

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.raise_for_status.return_value = None
        ok_resp.text = (
            "latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,bright_ti5,frp,daynight\n"
            "21.1458,79.0882,325.0,0.4,0.4,2026-11-30,0815,N,VIIRS,n,2.0NRT,290.0,11.0,D\n"
        )
        timeout_exc = requests.Timeout("Simulated FIRMS timeout")

        # Dataset 1: timeout then success; Dataset 2: fails both attempts -> DEGRADED with 1 event
        with patch(
            "ingestion.nasa_firms.requests.get",
            side_effect=[timeout_exc, ok_resp, timeout_exc, timeout_exc],
        ):
            engine = IngestionEngine(repo, adapters=[adapter], max_retries=0)
            scheduler = IngestionScheduler(lambda: repo, engine_factory=lambda r: engine)
            with repo.ops._connect() as conn:
                conn.execute("UPDATE source_registry SET next_run_at = NULL")
            sched_res = scheduler.run_due_sources_once(force_all=False)
            self.assertTrue(sched_res["lease_acquired"])
            firms_run = next(r for r in sched_res["executed_sources"] if r["source_id"] == "SRC-NASA-FIRMS")
            self.assertEqual(firms_run["status"], "DEGRADED")
            self.assertEqual(firms_run["inserted"], 1)
            self.assertGreaterEqual(len(sleep_calls), 2)
            # Ensure MAP_KEY is never leaked in error message
            self.assertNotIn(secret_dummy_key, firms_run.get("error_message") or "")

        src = next(s for s in repo.list_sources() if s["source_id"] == "SRC-NASA-FIRMS")
        self.assertEqual(src["config_status"], "DEGRADED")
        self.assertEqual(src["records_ingested"], 1)
        self.assertNotIn(secret_dummy_key, src.get("last_error") or "")

    def test_4_invalid_key_and_malformed_csv_rejected(self) -> None:
        bad_key = "INVALID_KEY_SHOULD_NOT_LEAK_777"
        adapter = NASAFirmsAdapter(map_key=bad_key, max_retries=2, sleep_fn=lambda _: None)

        bad_key_resp = MagicMock()
        bad_key_resp.status_code = 200
        bad_key_resp.raise_for_status.return_value = None
        bad_key_resp.text = "Invalid MAP_KEY."

        with patch("ingestion.nasa_firms.requests.get", return_value=bad_key_resp) as mock_get:
            res = adapter.fetch_events([])
            self.assertEqual(mock_get.call_count, 1)  # No pointless retries on invalid MAP_KEY
            self.assertEqual(res.status, "FAILED")
            self.assertEqual(res.events, [])
            self.assertIn("AAROH_NASA_FIRMS_MAP_KEY", res.error_message or "")
            self.assertNotIn(bad_key, res.error_message or "")

        malformed_resp = MagicMock()
        malformed_resp.status_code = 200
        malformed_resp.raise_for_status.return_value = None
        malformed_resp.text = "<html><body>Unexpected proxy response</body></html>"

        with patch("ingestion.nasa_firms.requests.get", return_value=malformed_resp):
            res2 = adapter.fetch_events([])
            self.assertEqual(res2.status, "FAILED")
            self.assertEqual(res2.events, [])
            self.assertIn("Malformed CSV response", res2.error_message or "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
