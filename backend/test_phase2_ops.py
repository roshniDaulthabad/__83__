"""End-to-end verification tests for AAROH Phase 2 operational readiness."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import api as api_module
from auth_service import LoginRateLimiter
from backup_db import backup_sqlite_database
from ingestion.engine import IngestionEngine
from ingestion.geo import parse_cap_polygon_centroid, resolve_coordinates_to_india
from ingestion.models import AdapterResult, NormalizedHazardEvent
from notification_providers import SMTPMailDeliveryProvider
from operations_repository import SQLiteOperationsRepository
from platform_repository import PlatformRepository
from scheduler import IngestionScheduler, should_start_scheduler

IST = ZoneInfo("Asia/Kolkata")


class _SeqAdapter:
    def __init__(self, source_id: str, outcomes: list[AdapterResult]) -> None:
        self.source_id = source_id
        self._outcomes = list(outcomes)
        self.calls = 0

    def fetch_events(self, _regions):
        self.calls += 1
        idx = min(self.calls - 1, len(self._outcomes) - 1)
        return self._outcomes[idx]


class TestPhase2OperationalReadiness(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="aaroh_p2ops_test_"))
        self.db_path = self.tmp_dir / "ops_test.db"
        self.ev_dir = self.tmp_dir / "evidence"
        self.ops = SQLiteOperationsRepository(self.db_path)
        self.plat = PlatformRepository(self.ops, evidence_dir=self.ev_dir)

        self.orig_ops = api_module.OPS_REPO
        self.orig_plat = api_module.PLATFORM_REPO
        self.orig_limiter = api_module.LOGIN_LIMITER
        api_module.OPS_REPO = self.ops
        api_module.PLATFORM_REPO = self.plat
        api_module.LOGIN_LIMITER = LoginRateLimiter()
        self.client = api_module.app.test_client()

        self.admin = self.ops.bootstrap_admin(
            full_name="Ops Admin",
            username="ops_admin",
            email="ops_admin@aaroh.test",
            password="OpsAdmin#2026!",
        )
        self.dmo = self.ops.create_user(
            full_name="Ops DMO",
            username="ops_dmo",
            email="ops_dmo@aaroh.test",
            password="OpsDmo#2026!!",
            role="DISASTER_MANAGEMENT_OFFICER",
            allow_privileged=True,
        )

    def tearDown(self) -> None:
        api_module.OPS_REPO = self.orig_ops
        api_module.PLATFORM_REPO = self.orig_plat
        api_module.LOGIN_LIMITER = self.orig_limiter
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _login(self, identifier: str, password: str) -> dict[str, str]:
        resp = self.client.post(
            "/api/auth/login",
            json={"identifier": identifier, "password": password},
        )
        self.assertEqual(resp.status_code, 200)
        return {"Authorization": f"Bearer {resp.get_json()['access_token']}"}

    def test_1_scheduler_execution_duplicate_lock_and_debug_reloader_guard(self) -> None:
        class _DummyApp:
            def __init__(self, debug: bool) -> None:
                self.debug = debug

        with patch.dict(os.environ, {"AAROH_ENABLE_SCHEDULER": "true"}, clear=False):
            with patch("scheduler.sys.modules", {"__main__": type("_M", (), {"__file__": "backend/api.py"})()}):
                os.environ.pop("PYTEST_CURRENT_TEST", None)
                os.environ.pop("WERKZEUG_RUN_MAIN", None)
                self.assertTrue(should_start_scheduler(_DummyApp(debug=False)))
                self.assertFalse(should_start_scheduler(_DummyApp(debug=True)))
                with patch.dict(os.environ, {"WERKZEUG_RUN_MAIN": "true"}):
                    self.assertTrue(should_start_scheduler(_DummyApp(debug=True)))

        # Two scheduler instances cannot hold the SQLite lease simultaneously
        dummy_ok = _SeqAdapter("SRC-USGS-EQ", [AdapterResult("SRC-USGS-EQ", "CONNECTED", [])])
        s1 = IngestionScheduler(
            lambda: self.plat,
            engine_factory=lambda repo: IngestionEngine(repo, adapters=[dummy_ok]),
            lease_seconds=60,
        )
        s2 = IngestionScheduler(
            lambda: self.plat,
            engine_factory=lambda repo: IngestionEngine(repo, adapters=[dummy_ok]),
            lease_seconds=60,
        )
        r1 = s1.run_due_sources_once(force_all=True)
        r2 = s2.run_due_sources_once(force_all=True)
        self.assertTrue(r1["lease_acquired"])
        self.assertFalse(r2["lease_acquired"])
        self.assertEqual(len(r1["executed_sources"]), 1)

        s1.stop()
        r2_after = s2.run_due_sources_once(force_all=True)
        self.assertTrue(r2_after["lease_acquired"])
        s2.stop()

        # Per-source enable/disable toggle respected by scheduler
        dmo_hdr = self._login("ops_dmo", "OpsDmo#2026!!")
        cfg = self.client.patch(
            "/api/sources/SRC-USGS-EQ/config",
            json={"enabled": False, "retrieval_frequency_minutes": 15},
            headers=dmo_hdr,
        )
        self.assertEqual(cfg.status_code, 200)
        self.assertEqual(cfg.get_json()["source"]["enabled"], 0)
        self.assertEqual(cfg.get_json()["source"]["retrieval_frequency_minutes"], 15)

        s3 = IngestionScheduler(
            lambda: self.plat,
            engine_factory=lambda repo: IngestionEngine(repo, adapters=[dummy_ok]),
        )
        disabled_run = s3.run_due_sources_once(force_all=True)
        self.assertEqual(disabled_run["executed_sources"], [])
        s3.stop()

    def test_2_retry_exponential_backoff_and_source_failure_isolation(self) -> None:
        sleeps: list[float] = []
        flaky = _SeqAdapter(
            "SRC-USGS-EQ",
            [
                AdapterResult("SRC-USGS-EQ", "FAILED", [], "Timeout 1"),
                AdapterResult("SRC-USGS-EQ", "FAILED", [], "Timeout 2"),
                AdapterResult("SRC-USGS-EQ", "CONNECTED", [], None),
            ],
        )
        dead = _SeqAdapter(
            "SRC-GDACS-IND",
            [AdapterResult("SRC-GDACS-IND", "FAILED", [], "HTTP 502 permanently")],
        )
        healthy = _SeqAdapter(
            "SRC-OM-FLOOD",
            [AdapterResult("SRC-OM-FLOOD", "CONNECTED", [], None)],
        )
        engine = IngestionEngine(
            self.plat,
            adapters=[flaky, dead, healthy],
            max_retries=2,
            backoff_base_seconds=0.5,
            sleep_fn=sleeps.append,
        )
        runs = engine.run(trigger_mode="SCHEDULER")
        by_src = {r["source_id"]: r for r in runs}

        self.assertEqual(by_src["SRC-USGS-EQ"]["status"], "CONNECTED")
        self.assertEqual(by_src["SRC-USGS-EQ"]["attempts"], 3)
        self.assertEqual(by_src["SRC-GDACS-IND"]["status"], "FAILED")
        self.assertEqual(by_src["SRC-GDACS-IND"]["attempts"], 3)
        self.assertEqual(by_src["SRC-OM-FLOOD"]["status"], "CONNECTED")
        self.assertEqual(sleeps[:2], [0.5, 1.0])

    def test_3_geo_boundary_accuracy_and_cross_source_correlation(self) -> None:
        # 1. Verify India ADM1/ADM2 resolution and out-of-India honesty
        tel = resolve_coordinates_to_india(17.4547, 78.6611, "Heatwave")
        self.assertTrue(tel["inside_india"])
        self.assertEqual(tel["state"], "Telangana")
        self.assertEqual(tel["geo_verification_status"], "BOUNDARY_VERIFIED")

        myanmar = resolve_coordinates_to_india(21.894, 92.765, "Forest Fire")
        self.assertFalse(myanmar["inside_india"])
        self.assertIsNone(myanmar["state"])
        self.assertIsNone(myanmar["district"])
        self.assertEqual(myanmar["geo_verification_status"], "OUTSIDE_INDIA")

        # 2. Verify CAP FetchPolygonXMLFile centroid parser
        poly_xml = "<alert><polygon>26.10,91.70 26.20,91.70 26.20,91.80 26.10,91.80</polygon></alert>"
        clat, clon = parse_cap_polygon_centroid(poly_xml)
        self.assertAlmostEqual(clat, 26.15, places=2)
        self.assertAlmostEqual(clon, 91.75, places=2)

        # 3. Cross-source correlation keeps separate events intact (~6km apart in Assam vs far event in Kerala)
        now = datetime.now(IST).isoformat(timespec="seconds")
        ev_usgs = NormalizedHazardEvent(
            source_id="SRC-USGS-EQ",
            source_name="USGS",
            issuing_authority="USGS",
            source_event_id="USGS-ASM-1",
            hazard_type="Earthquake",
            title="M 5.1 Earthquake near Guwahati",
            description="Seismic event in Assam.",
            severity="High",
            original_severity="M 5.1",
            source_url="https://earthquake.usgs.gov/",
            published_at=now,
            valid_from=now,
            valid_until=None,
            latitude=26.1445,
            longitude=91.7362,
            state="Assam",
            district="Kamrup Metropolitan",
            location_description="Guwahati, Assam",
            data_classification="LIVE",
            verification_status="OPEN_AUTHORITATIVE",
            raw_reference="usgs-asm-1",
            geo_verification_status="BOUNDARY_VERIFIED",
        )
        ev_gdacs = NormalizedHazardEvent(
            source_id="SRC-GDACS-IND",
            source_name="GDACS",
            issuing_authority="GDACS",
            source_event_id="GDACS-EQ-1",
            hazard_type="Earthquake",
            title="GDACS Orange EQ Alert Assam",
            description="Humanitarian seismic bulletin Assam.",
            severity="High",
            original_severity="Orange",
            source_url="https://www.gdacs.org/",
            published_at=now,
            valid_from=now,
            valid_until=None,
            latitude=26.1800,
            longitude=91.7600,
            state="Assam",
            district="Kamrup Metropolitan",
            location_description="Guwahati Region",
            data_classification="LIVE",
            verification_status="OPEN_AUTHORITATIVE",
            raw_reference="gdacs-eq-1",
            geo_verification_status="BOUNDARY_VERIFIED",
        )
        ev_myanmar = NormalizedHazardEvent(
            source_id="SRC-NASA-EONET",
            source_name="NASA EONET",
            issuing_authority="NASA EONET",
            source_event_id="EONET-MMR-1",
            hazard_type="Forest Fire",
            title="Wildfire in Myanmar",
            description="Cross-border thermal anomaly outside India.",
            severity="Moderate",
            original_severity="Open Natural Event",
            source_url="https://eonet.gsfc.nasa.gov/",
            published_at=now,
            valid_from=now,
            valid_until=None,
            latitude=21.894,
            longitude=92.765,
            state=None,
            district=None,
            location_description="Myanmar",
            data_classification="LIVE",
            verification_status="OPEN_AUTHORITATIVE",
            raw_reference="eonet-mmr-1",
            geo_verification_status="OUTSIDE_INDIA",
        )

        IngestionEngine(
            self.plat,
            adapters=[
                _SeqAdapter("SRC-USGS-EQ", [AdapterResult("SRC-USGS-EQ", "CONNECTED", [ev_usgs])]),
                _SeqAdapter("SRC-GDACS-IND", [AdapterResult("SRC-GDACS-IND", "CONNECTED", [ev_gdacs])]),
                _SeqAdapter("SRC-NASA-EONET", [AdapterResult("SRC-NASA-EONET", "CONNECTED", [ev_myanmar])]),
            ],
        ).run()

        all_ev = self.client.get("/api/hazard-events").get_json()["events"]
        self.assertEqual(len(all_ev), 3)
        india_only = self.client.get("/api/hazard-events?inside_india_only=true").get_json()["events"]
        self.assertEqual(len(india_only), 2)

        eq_events = self.client.get("/api/hazard-events?hazard_type=Earthquake").get_json()["events"]
        self.assertEqual(len(eq_events), 2)
        self.assertIsNotNone(eq_events[0]["correlation_group_id"])
        self.assertEqual(eq_events[0]["correlation_group_id"], eq_events[1]["correlation_group_id"])

        detail = self.client.get(f"/api/hazard-events/{eq_events[0]['event_id']}").get_json()["event"]
        self.assertEqual(len(detail["correlated_events"]), 1)

    def test_4_live_sse_stream_notification_delivery_and_security_headers(self) -> None:
        dmo_hdr = self._login("ops_dmo", "OpsDmo#2026!!")

        # SSE stream emits change_token and security headers cleanly
        with self.client.get("/api/stream/updates?once=true") as sse_resp:
            self.assertEqual(sse_resp.status_code, 200)
            self.assertIn("text/event-stream", sse_resp.mimetype)
            body = sse_resp.get_data(as_text=True)
            self.assertIn("event: dashboard_update", body)
            self.assertIn("change_token", body)
            self.assertEqual(sse_resp.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(sse_resp.headers.get("X-Frame-Options"), "DENY")

        # Notification preferences + dev-mode dispatch + unconfigured SMS honesty
        self.client.patch(
            "/api/notifications/preferences",
            json={"in_app_enabled": True, "email_enabled": True, "sms_enabled": True},
            headers=dmo_hdr,
        )
        disp = self.client.post(
            "/api/notifications/test",
            json={"channels": ["IN_APP", "EMAIL", "SMS"]},
            headers=dmo_hdr,
        )
        self.assertEqual(disp.status_code, 201)
        by_ch = {d["channel"]: d for d in disp.get_json()["deliveries"]}
        self.assertEqual(by_ch["IN_APP"]["status"], "DELIVERED")
        self.assertEqual(by_ch["EMAIL"]["status"], "SIMULATED_DEV")
        self.assertEqual(by_ch["SMS"]["status"], "NOT_CONFIGURED")

        # Verify SMTP retry/failure tracking when DEV_MODE=false and SMTP fails
        class _BrokenSMTP:
            def __init__(self, *_args, **_kwargs):
                pass

            def __enter__(self):
                raise OSError("Connection refused")

            def __exit__(self, *args):
                return False

        with patch.dict(
            os.environ,
            {
                "AAROH_NOTIFICATION_DEV_MODE": "false",
                "AAROH_SMTP_HOST": "smtp.invalid.local",
                "AAROH_SMTP_FROM": "alerts@aaroh.test",
            },
            clear=False,
        ):
            with patch("notification_providers.is_dev_test_mode", return_value=False):
                smtp_prov = SMTPMailDeliveryProvider(max_attempts=2, smtp_factory=_BrokenSMTP)
                out = smtp_prov.send({"email": "dmo@aaroh.test"}, "Test", "Message")
                self.assertEqual(out.status, "FAILED")
                self.assertEqual(out.attempts, 2)

    def test_5_concurrent_sqlite_wal_and_online_backup_integrity(self) -> None:
        errors: list[Exception] = []

        def writer(idx: int) -> None:
            try:
                now = datetime.now(IST).isoformat(timespec="seconds")
                ev = NormalizedHazardEvent(
                    source_id="SRC-USGS-EQ",
                    source_name="USGS",
                    issuing_authority="USGS",
                    source_event_id=f"CONC-{idx}",
                    hazard_type="Earthquake",
                    title=f"Concurrent Quake {idx}",
                    description="WAL concurrency test",
                    severity="Low",
                    original_severity="M 2.8",
                    source_url="https://earthquake.usgs.gov/",
                    published_at=now,
                    valid_from=now,
                    valid_until=None,
                    latitude=17.45,
                    longitude=78.66,
                    state="Telangana",
                    district="Medchal",
                    location_description="Telangana",
                    data_classification="LIVE",
                    verification_status="OPEN_AUTHORITATIVE",
                    raw_reference=f"conc-{idx}",
                    geo_verification_status="BOUNDARY_VERIFIED",
                )
                IngestionEngine(
                    self.plat,
                    adapters=[_SeqAdapter("SRC-USGS-EQ", [AdapterResult("SRC-USGS-EQ", "CONNECTED", [ev])])],
                ).run()
            except Exception as exc:
                errors.append(exc)

        def reader() -> None:
            try:
                for _ in range(5):
                    self.plat.list_hazard_events(page_size=20)
                    self.plat.get_geographic_summary()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
        threads.extend(threading.Thread(target=reader) for _ in range(4))
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])

        backup_path = backup_sqlite_database(self.db_path, self.tmp_dir / "backups")
        self.assertTrue(backup_path.is_file())
        with closing(sqlite3.connect(backup_path)) as conn:
            res = conn.execute("PRAGMA integrity_check;").fetchone()
            self.assertEqual(res[0], "ok")


if __name__ == "__main__":
    unittest.main(verbosity=2)
