"""Isolated Stage 2D tests for LIVE, HISTORICAL, STALE, and DEMO alert classification."""

from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_stage2d_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "stage2d_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-stage2d-2026"

from ingestion.models import AdapterResult, NormalizedHazardEvent  # noqa: E402
from operations_repository import SQLiteOperationsRepository  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


class TestStage2DAlertClassification(unittest.TestCase):
    def _new_repo(self, name: str) -> tuple[SQLiteOperationsRepository, PlatformRepository, Path]:
        db_path = Path(_TEST_TMP_DIR) / f"{name}.db"
        if db_path.exists():
            db_path.unlink()
        ops = SQLiteOperationsRepository(db_path=db_path)
        plat = PlatformRepository(ops)
        return ops, plat, db_path

    def test_1_classification_filtering_decay_and_audit_preservation(self) -> None:
        ops, plat, db_path = self._new_repo("t1_stage2d")
        admin = ops.create_user(
            full_name="Stage2D Admin",
            username="s2d_admin",
            email="s2d@kavach.test",
            password="Password123!",
            role="ADMIN",
            department="NDMA",
            allow_privileged=True,
        )

        now_dt = datetime.now(IST)
        live_iso = (now_dt - timedelta(hours=2)).isoformat(timespec="seconds")
        future_iso = (now_dt + timedelta(hours=12)).isoformat(timespec="seconds")
        past_exp_iso = (now_dt - timedelta(hours=3)).isoformat(timespec="seconds")
        old_iso = (now_dt - timedelta(days=20)).isoformat(timespec="seconds")

        # 1. Ingest a LIVE event, a STALE (expired) event, and a HISTORICAL (>14d) event
        ev_live = NormalizedHazardEvent(
            source_id="SRC-USGS-EQ",
            source_name="USGS",
            issuing_authority="USGS",
            source_event_id="EQ-LIVE-1",
            hazard_type="Earthquake",
            title="Live M4.2 Seismic Event",
            description="Recent seismic event",
            severity="Moderate",
            original_severity="M4.2",
            source_url="https://earthquake.usgs.gov",
            published_at=live_iso,
            valid_from=live_iso,
            valid_until=future_iso,
            latitude=17.38,
            longitude=78.48,
            state="Telangana",
            district="Hyderabad",
            location_description="Hyderabad",
            data_classification="LIVE",
            verification_status="OPEN_AUTHORITATIVE",
            raw_reference="https://earthquake.usgs.gov/fdsnws/event/1/query",
        )
        ev_stale = NormalizedHazardEvent(
            source_id="SRC-NDMA-SACHET",
            source_name="NDMA SACHET",
            issuing_authority="IMD",
            source_event_id="CAP-STALE-1",
            hazard_type="Severe Storm",
            title="Expired Storm Bulletin",
            description="Expired bulletin",
            severity="Moderate",
            original_severity="Moderate",
            source_url="https://sachet.ndma.gov.in",
            published_at=live_iso,
            valid_from=live_iso,
            valid_until=past_exp_iso,
            latitude=17.38,
            longitude=78.48,
            state="Telangana",
            district="Hyderabad",
            location_description="Hyderabad",
            data_classification="LIVE",
            verification_status="OFFICIAL_SOURCE",
            raw_reference="https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml",
        )
        ev_hist = NormalizedHazardEvent(
            source_id="SRC-USGS-EQ",
            source_name="USGS",
            issuing_authority="USGS",
            source_event_id="EQ-OLD-20D",
            hazard_type="Earthquake",
            title="Historical 20-Day Old Earthquake",
            description="Old archival earthquake",
            severity="Moderate",
            original_severity="M4.5",
            source_url="https://earthquake.usgs.gov",
            published_at=old_iso,
            valid_from=old_iso,
            valid_until=None,
            latitude=17.38,
            longitude=78.48,
            state="Telangana",
            district="Hyderabad",
            location_description="Hyderabad",
            data_classification="LIVE",
            verification_status="OPEN_AUTHORITATIVE",
            raw_reference="https://earthquake.usgs.gov/fdsnws/event/1/query",
        )

        res1 = plat.persist_ingestion_result(
            run_id="RUN-S2D-1",
            started_at=live_iso,
            finished_at=live_iso,
            result=AdapterResult(
                source_id="SRC-USGS-EQ",
                status="CONNECTED",
                events=[ev_live, ev_hist],
                latest_event_at=live_iso,
            ),
        )
        # Historical event must NOT create a new operational alert (only ev_live creates 1)
        self.assertEqual(res1["inserted"], 2)
        self.assertEqual(res1["alerts_created"], 1)

        plat.persist_ingestion_result(
            run_id="RUN-S2D-2",
            started_at=live_iso,
            finished_at=live_iso,
            result=AdapterResult(
                source_id="SRC-NDMA-SACHET",
                status="CONNECTED",
                events=[ev_stale],
                latest_event_at=live_iso,
            ),
        )

        # Record a review on an existing seeded DEMO alert to verify audit history preservation
        demo_alerts = ops.list_alerts(classification="DEMO")
        self.assertGreaterEqual(len(demo_alerts), 1)
        reviewed = ops.review_alert(
            demo_alerts[0]["alert_id"],
            action="start_review",
            actor_user=admin,
            reason="Checking demo audit preservation",
        )
        self.assertEqual(len(reviewed["review_history"]), 1)

        # Simulate an older alert whose linked hazard_event decayed to HISTORICAL via refresh_staleness_and_expiry
        live_alerts = ops.list_alerts(classification="LIVE")
        self.assertEqual(len(live_alerts), 1)
        self.assertEqual(live_alerts[0]["record_classification"], "LIVE")

        stale_alerts = ops.list_alerts(classification="STALE")
        self.assertEqual(len(stale_alerts), 1)
        self.assertEqual(stale_alerts[0]["record_classification"], "STALE")

        # Insert an un-synced aged alert linked to a LIVE hazard_event that is >14d old, then run refresh_staleness_and_expiry
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                """
                INSERT INTO hazard_events (
                    event_id, hazard_type, title, description, severity, issuing_authority,
                    source_id, source_name, source_event_id, published_at, updated_at, latitude, longitude,
                    location_description, data_classification, verification_status, ingested_at, dedup_key, linked_alert_id
                ) VALUES (
                    'EVT-DECAY-TEST', 'Earthquake', 'Aged EQ', 'Aged', 'Moderate', 'USGS',
                    'SRC-USGS-EQ', 'USGS', 'EQ-DECAY-SRC-1', ?, ?, 17.38, 78.48,
                    'Hyderabad', 'LIVE', 'OPEN_AUTHORITATIVE', ?, 'DECAY-KEY-1', 'ALT-DECAY-TEST'
                )
                """,
                (old_iso, old_iso, old_iso),
            )
            conn.execute(
                """
                INSERT INTO alerts (
                    alert_id, hazard_category, title, description, affected_location,
                    severity, source, is_demo, created_at, alert_status, officer_review_status,
                    operational_response_active, updated_at, event_id, data_classification
                ) VALUES (
                    'ALT-DECAY-TEST', 'Earthquake', 'Aged EQ', 'Aged', 'Hyderabad',
                    'Moderate', 'USGS', 0, ?, 'New', 'Pending Review',
                    0, ?, 'EVT-DECAY-TEST', 'LIVE'
                )
                """,
                (old_iso, old_iso),
            )

        plat.refresh_staleness_and_expiry()

        hist_alerts = ops.list_alerts(classification="HISTORICAL")
        self.assertEqual(len(hist_alerts), 1)
        self.assertEqual(hist_alerts[0]["alert_id"], "ALT-DECAY-TEST")
        self.assertEqual(hist_alerts[0]["record_classification"], "HISTORICAL")
        # Original timestamp preserved
        self.assertEqual(hist_alerts[0]["created_at"], old_iso)

        # Overview pending_alert_reviews must count only LIVE non-demo, non-historical alerts (1 here)
        overview = plat.get_hazards_overview()
        self.assertEqual(overview["summary_counts"]["pending_alert_reviews"], 1)

        # Demo audit history preserved
        demo_after = ops.get_alert(demo_alerts[0]["alert_id"])
        self.assertEqual(len(demo_after["review_history"]), 1)
        self.assertEqual(demo_after["record_classification"], "DEMO")
        self.assertEqual(demo_after["data_classification"], "DEMO DATA")


if __name__ == "__main__":
    unittest.main(verbosity=2)
