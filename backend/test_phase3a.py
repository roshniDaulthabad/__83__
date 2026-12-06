"""Automated tests for Phase 3A Unified Alert Centre & Incident Management (SQLite)."""

from __future__ import annotations

from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import api  # noqa: E402
from operations_repository import HAZARD_CATEGORIES, SQLiteOperationsRepository  # noqa: E402

EXPECTED_PHASE1_SHA256 = "0EC4DD614E821E22DFA5AC52ED3D0400AEAD1211565402D2783C269480E5878D"
EXPECTED_PHASE2_SHA256 = "A97420DE0DBE8A8C20494A6474865A66441B1A588438344270054FD2FFB45B74"


class TestPhase3AOperations(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_aaroh_ops.db"
        self.repo = SQLiteOperationsRepository(db_path=self.db_path)
        self.repo_patch = patch.object(api, "OPS_REPO", self.repo)
        self.repo_patch.start()
        self.client = api.app.test_client()
        self.admin = self.repo.bootstrap_admin(
            full_name="Phase3A Test Officer",
            username="phase3a_admin",
            email="phase3a_admin@aaroh.local",
            password="TestPassword123!",
        )
        login_resp = self.client.post(
            "/api/auth/login",
            json={"identifier": "phase3a_admin", "password": "TestPassword123!"},
        )
        self.auth_headers = {
            "Authorization": f"Bearer {login_resp.get_json()['access_token']}"
        }

    def tearDown(self):
        self.repo_patch.stop()
        self.tmpdir.cleanup()

    def test_1_default_db_initialized_and_schema_constraints(self):
        default_db = BACKEND_DIR / "data" / "aaroh_ops.db"
        self.assertTrue(default_db.is_file())

        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                conn.execute("PRAGMA foreign_keys = ON;")
                tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertTrue(
                    {"alerts", "alert_review_history", "incidents", "incident_history"}.issubset(tables)
                )
                # Foreign key must reject orphan history insert
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        """
                        INSERT INTO incident_history (
                            incident_id, action, previous_status, new_status, actor, note, changed_at
                        ) VALUES ('INC-MISSING', 'created', NULL, 'Reported', 'Tester', 'Orphan test', '2026-11-25T10:00:00+05:30')
                        """
                    )

    def test_2_seeded_demo_alerts_cover_all_8_hazards_and_filters_work(self):
        resp = self.client.get("/api/alerts", headers=self.auth_headers)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(body["count"], 8)

        hazards_present = {a["hazard_category"] for a in body["alerts"]}
        self.assertEqual(hazards_present, set(HAZARD_CATEGORIES))
        for alert in body["alerts"]:
            self.assertTrue(alert["is_demo"])
            self.assertEqual(alert["data_classification"], "DEMO DATA")
            self.assertIn("DEMO DATA", alert["source"])
            self.assertFalse(alert["operational_response_active"])

        # Filters + SQL injection safety check via parameterized query
        r_heat = self.client.get("/api/alerts?hazard=Heatwave&severity=High", headers=self.auth_headers)
        self.assertEqual(r_heat.status_code, 200)
        self.assertEqual(r_heat.get_json()["count"], 1)

        r_sqli = self.client.get("/api/alerts?location=' OR 1=1 --", headers=self.auth_headers)
        self.assertEqual(r_sqli.status_code, 200)
        self.assertEqual(r_sqli.get_json()["count"], 0)

        r_bad_enum = self.client.get("/api/alerts?hazard=Volcano", headers=self.auth_headers)
        self.assertEqual(r_bad_enum.status_code, 400)

    def test_3_officer_review_workflow_and_append_only_history(self):
        # Cannot activate response prior to approval
        r_premature = self.client.post(
            "/api/alerts/ALT-2026-001/review",
            headers=self.auth_headers,
            json={
                "action": "activate_response",
                "reason": "Trying to bypass approval",
            },
        )
        self.assertEqual(r_premature.status_code, 409)

        # Missing reason rejected
        r_bad = self.client.post(
            "/api/alerts/ALT-2026-001/review",
            headers=self.auth_headers,
            json={"action": "start_review", "reason": "x"},
        )
        self.assertEqual(r_bad.status_code, 400)

        # Start review -> Approve -> Activate internal response -> Resolve
        r1 = self.client.post(
            "/api/alerts/ALT-2026-001/review",
            headers=self.auth_headers,
            json={
                "action": "start_review",
                "reason": "Inspecting simulated heat alert.",
            },
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get_json()["alert"]["alert_status"], "Under Review")
        self.assertTrue(r1.get_json()["alert"]["identity_verified"])

        r2 = self.client.post(
            "/api/alerts/ALT-2026-001/review",
            headers=self.auth_headers,
            json={
                "action": "approve",
                "reason": "Confirmed internal operational readiness needed.",
            },
        )
        self.assertEqual(r2.status_code, 200)
        a2 = r2.get_json()["alert"]
        self.assertEqual(a2["alert_status"], "Approved")
        self.assertEqual(a2["officer_review_status"], "Approved")
        self.assertFalse(a2["operational_response_active"])

        r3 = self.client.post(
            "/api/alerts/ALT-2026-001/review",
            headers=self.auth_headers,
            json={
                "action": "activate_response",
                "reason": "Activating internal AAROH cooling shelter checklist.",
            },
        )
        self.assertEqual(r3.status_code, 200)
        a3 = r3.get_json()["alert"]
        self.assertEqual(a3["alert_status"], "Active")
        self.assertTrue(a3["operational_response_active"])

        # Rejection path preserves separate Rejected review status
        r_rej = self.client.post(
            "/api/alerts/ALT-2026-005/review",
            headers=self.auth_headers,
            json={
                "action": "reject",
                "reason": "False positive in drill verification.",
            },
        )
        self.assertEqual(r_rej.status_code, 200)
        self.assertEqual(r_rej.get_json()["alert"]["alert_status"], "Resolved")
        self.assertEqual(r_rej.get_json()["alert"]["officer_review_status"], "Rejected")
        self.assertFalse(r_rej.get_json()["alert"]["operational_response_active"])

        # Append-only review history must retain all 3 steps on ALT-2026-001
        r_detail = self.client.get("/api/alerts/ALT-2026-001", headers=self.auth_headers)
        self.assertEqual(r_detail.status_code, 200)
        history = r_detail.get_json()["alert"]["review_history"]
        self.assertEqual([h["action"] for h in history], ["start_review", "approve", "activate_response"])

    def test_4_incident_creation_status_workflow_and_history(self):
        # Create incident linked to an alert
        r_create = self.client.post(
            "/api/incidents",
            headers=self.auth_headers,
            json={
                "hazard_category": "Flood",
                "title": "Culvert blockage near sector road",
                "location": "Ghatkesar Ward 4",
                "description": "Water pooling reported along low-lying culvert approach.",
                "severity": "High",
                "linked_alert_id": "ALT-2026-002",
            },
        )
        self.assertEqual(r_create.status_code, 201)
        inc = r_create.get_json()["incident"]
        inc_id = inc["incident_id"]
        self.assertEqual(inc["status"], "Reported")
        self.assertEqual(len(inc["history"]), 1)

        # Transition: Reported -> Verified -> Response Initiated -> In Progress -> Resolved -> Closed
        transitions = [
            ("Verified", "Verified by field supervisor."),
            ("Response Initiated", "Pump crew assigned."),
            ("In Progress", "Drainage clearing underway."),
            ("Resolved", "Water level subsided and road cleared."),
            ("Closed", "Post-incident log finalized."),
        ]
        for target_status, note in transitions:
            r_up = self.client.patch(
                f"/api/incidents/{inc_id}/status",
                headers=self.auth_headers,
                json={"status": target_status, "note": note},
            )
            self.assertEqual(r_up.status_code, 200)
            self.assertEqual(r_up.get_json()["incident"]["status"], target_status)

        # Cannot transition out of Closed
        r_closed = self.client.patch(
            f"/api/incidents/{inc_id}/status",
            headers=self.auth_headers,
            json={"status": "In Progress", "note": "Reopen attempt"},
        )
        self.assertEqual(r_closed.status_code, 409)

        # History endpoint preserves all 6 chronological entries (1 creation + 5 updates)
        r_hist = self.client.get(f"/api/incidents/{inc_id}/history", headers=self.auth_headers)
        self.assertEqual(r_hist.status_code, 200)
        hist = r_hist.get_json()["history"]
        self.assertEqual(len(hist), 6)
        self.assertEqual(
            [h["new_status"] for h in hist],
            ["Reported", "Verified", "Response Initiated", "In Progress", "Resolved", "Closed"],
        )

    def test_5_invalid_inputs_and_missing_resources(self):
        self.assertEqual(self.client.get("/api/alerts/ALT-DOES-NOT-EXIST", headers=self.auth_headers).status_code, 404)
        self.assertEqual(self.client.get("/api/incidents/INC-DOES-NOT-EXIST", headers=self.auth_headers).status_code, 404)
        self.assertEqual(self.client.get("/api/incidents/INC-DOES-NOT-EXIST/history", headers=self.auth_headers).status_code, 404)
        self.assertEqual(
            self.client.post("/api/incidents", headers=self.auth_headers, json={"hazard_category": "Invalid"}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/incidents",
                headers=self.auth_headers,
                json={
                    "hazard_category": "Heatwave",
                    "title": "Bad linked alert test",
                    "location": "Yamnampet",
                    "description": "Testing nonexistent linked alert foreign key check.",
                    "severity": "Low",
                    "linked_alert_id": "ALT-9999-999",
                },
            ).status_code,
            404,
        )

    def test_6_both_existing_ml_models_unchanged(self):
        sha1 = hashlib.sha256((BACKEND_DIR / "temperature_model.pkl").read_bytes()).hexdigest().upper()
        sha2 = hashlib.sha256((BACKEND_DIR / "temperature_3day_model.pkl").read_bytes()).hexdigest().upper()
        self.assertEqual(sha1, EXPECTED_PHASE1_SHA256)
        self.assertEqual(sha2, EXPECTED_PHASE2_SHA256)


if __name__ == "__main__":
    unittest.main(verbosity=2)
