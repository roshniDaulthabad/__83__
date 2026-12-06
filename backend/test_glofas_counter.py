"""Isolated regression tests for Open-Meteo GloFAS (SRC-OM-FLOOD) counter & source-health reporting."""

from __future__ import annotations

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

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_glofas_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "glofas_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-glofas-2026"

from ingestion.adapters import OpenMeteoFloodAdapter  # noqa: E402
from ingestion.engine import IngestionEngine  # noqa: E402
from operations_repository import SQLiteOperationsRepository  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402


class TestGloFASCounterAndHealth(unittest.TestCase):
    def _new_repo(self, name: str) -> tuple[PlatformRepository, Path]:
        db_path = Path(_TEST_TMP_DIR) / f"{name}.db"
        if db_path.exists():
            db_path.unlink()
        ops = SQLiteOperationsRepository(db_path=db_path)
        return PlatformRepository(ops), db_path

    def test_1_successful_duplicate_empty_malformed_and_failed_glofas(self) -> None:
        repo, db_path = self._new_repo("t1_glofas_all")
        # Seed unrelated source counter to confirm it remains untouched
        with repo.ops._connect() as conn:
            conn.execute(
                "UPDATE source_registry SET records_ingested = 42 WHERE source_id = 'SRC-USGS-EQ'"
            )

        adapter = OpenMeteoFloodAdapter(timeout=5)
        engine = IngestionEngine(repo, adapters=[adapter], max_retries=0)

        ok_payload = {
            "daily": {
                "time": ["2026-12-02", "2026-12-03", "2026-12-04"],
                "river_discharge": [120.5, 130.0, 125.0],
            }
        }
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.raise_for_status.return_value = None
        ok_resp.json.return_value = ok_payload

        # 1. Successful ingestion of 6 basin nodes (all below flood threshold -> 0 events, 6 observations)
        with patch("ingestion.adapters.requests.get", return_value=ok_resp):
            run1 = engine.run(source_id="SRC-OM-FLOOD", trigger_mode="MANUAL")[0]
        self.assertEqual(run1["status"], "CONNECTED")
        self.assertEqual(run1["fetched"], 6)
        self.assertEqual(run1["inserted"], 6)
        self.assertEqual(run1["duplicates"], 0)

        src = next(s for s in repo.list_sources() if s["source_id"] == "SRC-OM-FLOOD")
        self.assertEqual(src["config_status"], "CONNECTED")
        self.assertEqual(src["records_ingested"], 6)

        with sqlite3.connect(str(db_path)) as conn:
            created_before = conn.execute(
                "SELECT created_at FROM hazard_observations WHERE source_id = 'SRC-OM-FLOOD' ORDER BY observation_id LIMIT 1"
            ).fetchone()[0]

        # 2. Duplicate observations on second run -> 0 inserted, 6 duplicates, counter stays 6
        with patch("ingestion.adapters.requests.get", return_value=ok_resp):
            run2 = engine.run(source_id="SRC-OM-FLOOD", trigger_mode="SCHEDULER")[0]
        self.assertEqual(run2["status"], "CONNECTED")
        self.assertEqual(run2["fetched"], 6)
        self.assertEqual(run2["inserted"], 0)
        self.assertEqual(run2["duplicates"], 6)

        src_after_dup = next(s for s in repo.list_sources() if s["source_id"] == "SRC-OM-FLOOD")
        self.assertEqual(src_after_dup["records_ingested"], 6)
        with sqlite3.connect(str(db_path)) as conn:
            created_after = conn.execute(
                "SELECT created_at FROM hazard_observations WHERE source_id = 'SRC-OM-FLOOD' ORDER BY observation_id LIMIT 1"
            ).fetchone()[0]
        self.assertEqual(created_before, created_after)

        # 3. Empty response -> 0 fetched, 0 inserted, existing 6 preserved
        empty_resp = MagicMock()
        empty_resp.status_code = 200
        empty_resp.raise_for_status.return_value = None
        empty_resp.json.return_value = {"daily": {"time": [], "river_discharge": []}}
        with patch("ingestion.adapters.requests.get", return_value=empty_resp):
            run3 = engine.run(source_id="SRC-OM-FLOOD", trigger_mode="MANUAL")[0]
        self.assertEqual(run3["status"], "CONNECTED")
        self.assertEqual(run3["fetched"], 0)
        self.assertEqual(run3["inserted"], 0)
        self.assertEqual(
            next(s for s in repo.list_sources() if s["source_id"] == "SRC-OM-FLOOD")["records_ingested"],
            6,
        )

        # 4. Malformed response -> FAILED, counter not inflated
        bad_resp = MagicMock()
        bad_resp.status_code = 200
        bad_resp.raise_for_status.return_value = None
        bad_resp.json.return_value = ["unexpected-list"]
        with patch("ingestion.adapters.requests.get", return_value=bad_resp):
            run4 = engine.run(source_id="SRC-OM-FLOOD", trigger_mode="MANUAL")[0]
        self.assertEqual(run4["status"], "FAILED")
        self.assertEqual(run4["inserted"], 0)
        self.assertEqual(
            next(s for s in repo.list_sources() if s["source_id"] == "SRC-OM-FLOOD")["records_ingested"],
            6,
        )

        # 5. Failed ingestion (network timeout) -> FAILED, counter not inflated
        with patch("ingestion.adapters.requests.get", side_effect=requests.Timeout("Simulated timeout")):
            run5 = engine.run(source_id="SRC-OM-FLOOD", trigger_mode="MANUAL")[0]
        self.assertEqual(run5["status"], "FAILED")
        self.assertEqual(run5["inserted"], 0)
        self.assertEqual(
            next(s for s in repo.list_sources() if s["source_id"] == "SRC-OM-FLOOD")["records_ingested"],
            6,
        )

        # 6. Confirm unrelated source counter untouched
        usgs = next(s for s in repo.list_sources() if s["source_id"] == "SRC-USGS-EQ")
        self.assertEqual(usgs["records_ingested"], 42)


if __name__ == "__main__":
    unittest.main(verbosity=2)
