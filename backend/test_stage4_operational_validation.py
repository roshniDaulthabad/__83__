"""Isolated Stage 4 Operational Validation: all 4 RBAC roles, E2E workflows, notifications, and backup recovery."""

from __future__ import annotations

import io
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_stage4_ops_")
_STAGE4_DB = Path(_TEST_TMP_DIR) / "stage4_ops.db"
os.environ["AAROH_DB_PATH"] = str(_STAGE4_DB)
os.environ["AAROH_EVIDENCE_DIR"] = str(Path(_TEST_TMP_DIR) / "evidence")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-stage4-operational-2026"
os.environ["AAROH_NOTIFICATION_DEV_MODE"] = "true"

if __package__ == "backend" or "backend.api" in sys.modules:
    from backend import api as api_mod  # noqa: E402
    from backend.backup_db import backup_sqlite_database  # noqa: E402
    from backend.operations_repository import SQLiteOperationsRepository  # noqa: E402
    from backend.platform_repository import PlatformRepository  # noqa: E402
else:
    import api as api_mod  # noqa: E402
    from backup_db import backup_sqlite_database  # noqa: E402
    from operations_repository import SQLiteOperationsRepository  # noqa: E402
    from platform_repository import PlatformRepository  # noqa: E402


class TestStage4OperationalValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._prev_ops = api_mod.OPS_REPO
        cls._prev_plat = api_mod.PLATFORM_REPO
        if _STAGE4_DB.exists():
            _STAGE4_DB.unlink()
        api_mod.OPS_REPO = SQLiteOperationsRepository(db_path=_STAGE4_DB)
        api_mod.PLATFORM_REPO = PlatformRepository(
            api_mod.OPS_REPO,
            evidence_dir=Path(_TEST_TMP_DIR) / "evidence",
        )
        cls.client = api_mod.app.test_client()

        # Provision all 4 KAVACH roles
        api_mod.OPS_REPO.create_user(
            full_name="Stage4 Admin",
            username="s4_admin",
            email="s4_admin@kavach.test",
            password="Password123!",
            role="ADMIN",
            department="NDMA",
            allow_privileged=True,
        )
        api_mod.OPS_REPO.create_user(
            full_name="Stage4 DMO",
            username="s4_dmo",
            email="s4_dmo@kavach.test",
            password="Password123!",
            role="DISASTER_MANAGEMENT_OFFICER",
            department="SDMA",
            allow_privileged=True,
        )
        cls.dept_officer = api_mod.OPS_REPO.create_user(
            full_name="Stage4 Health Officer",
            username="s4_health",
            email="s4_health@kavach.test",
            password="Password123!",
            role="DEPARTMENT_OFFICER",
            department="Health",
            allow_privileged=True,
        )
        # Register FIELD_RESPONDER through the public endpoint
        reg = cls.client.post(
            "/api/auth/register",
            json={
                "full_name": "Stage4 Responder",
                "username": "s4_resp",
                "email": "s4_resp@kavach.test",
                "password": "Password123!",
            },
        )
        assert reg.status_code == 201, reg.get_json()

    @classmethod
    def tearDownClass(cls) -> None:
        api_mod.OPS_REPO = cls._prev_ops
        api_mod.PLATFORM_REPO = cls._prev_plat

    def _login(self, identifier: str) -> dict[str, str]:
        resp = self.client.post(
            "/api/auth/login",
            json={"identifier": identifier, "password": "Password123!"},
        )
        self.assertEqual(resp.status_code, 200, resp.get_json())
        token = resp.get_json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def test_1_four_roles_rbac_workflows_notifications_and_backup_recovery(self) -> None:
        admin_hdr = self._login("s4_admin")
        dmo_hdr = self._login("s4_dmo")
        dept_hdr = self._login("s4_health")
        resp_hdr = self._login("s4_resp")

        # 1. RBAC matrix checks across all 4 roles
        self.assertEqual(self.client.get("/api/admin/users", headers=admin_hdr).status_code, 200)
        self.assertEqual(self.client.get("/api/admin/users", headers=dmo_hdr).status_code, 403)
        self.assertEqual(self.client.get("/api/admin/system-health", headers=dmo_hdr).status_code, 200)
        self.assertEqual(self.client.get("/api/admin/system-health", headers=dept_hdr).status_code, 403)
        self.assertEqual(self.client.get("/api/alerts", headers=resp_hdr).status_code, 403)

        # 2. Alert review lifecycle -> Convert to Incident -> Assign -> Status progression
        alerts = self.client.get("/api/alerts", headers=dmo_hdr).get_json()["alerts"]
        target_alert = alerts[0]["alert_id"]
        self.assertEqual(
            self.client.post(
                f"/api/alerts/{target_alert}/review",
                headers=dmo_hdr,
                json={"action": "approve", "reason": "Stage 4 validation approval"},
            ).status_code,
            200,
        )
        conv = self.client.post(
            f"/api/alerts/{target_alert}/convert-to-incident",
            headers=dmo_hdr,
            json={"assigned_department": "Health"},
        )
        self.assertEqual(conv.status_code, 201, conv.get_json())
        inc_id = conv.get_json()["incident"]["incident_id"]

        self.assertEqual(
            self.client.patch(
                f"/api/incidents/{inc_id}/assign",
                headers=dmo_hdr,
                json={
                    "assigned_department": "Health",
                    "assigned_user_id": self.dept_officer["user_id"],
                    "note": "Stage 4 assignment to Health",
                },
            ).status_code,
            200,
        )
        # Role-scoped visibility: Health officer sees incident
        dept_incs = self.client.get("/api/incidents", headers=dept_hdr).get_json()["incidents"]
        self.assertTrue(any(i["incident_id"] == inc_id for i in dept_incs))

        # 3. Resource deployment & Department Task lifecycle
        res_list = self.client.get("/api/resources", headers=dmo_hdr).get_json()["resources"]
        res_id = next(r["resource_id"] for r in res_list if r["availability_status"] == "AVAILABLE")
        deploy_resp = self.client.post(
            f"/api/resources/{res_id}/deploy",
            headers=dmo_hdr,
            json={"action": "deploy", "incident_id": inc_id, "quantity_allocated": 1, "note": "Stage 4 deploy"},
        )
        self.assertEqual(deploy_resp.status_code, 200, deploy_resp.get_json())
        task_resp = self.client.post(
            "/api/tasks",
            headers=dmo_hdr,
            json={
                "incident_id": inc_id,
                "department": "Health",
                "title": "Deploy medical team",
                "description": "Stage 4 medical response task",
                "priority": "High",
            },
        )
        self.assertEqual(task_resp.status_code, 201, task_resp.get_json())
        task_id = task_resp.get_json()["task"]["task_id"]
        self.assertEqual(
            self.client.patch(
                f"/api/tasks/{task_id}/status",
                headers=dept_hdr,
                json={"status": "ACCEPTED", "note": "Accepted by Health"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/tasks/{task_id}/status",
                headers=dept_hdr,
                json={"status": "IN_PROGRESS", "note": "Team en route"},
            ).status_code,
            200,
        )

        # 4. Field Report + Magic-Byte Evidence Upload + Officer Verification + Download
        # Unassigned responder is blocked (403) from submitting on another officer's incident
        blocked_fr = self.client.post(
            "/api/field-reports",
            headers=resp_hdr,
            json={
                "incident_id": inc_id,
                "report_type": "FIELD_OBSERVATION",
                "summary": "Unauthorized check",
                "observations": "Should be denied",
                "location_text": "Hyderabad",
            },
        )
        self.assertEqual(blocked_fr.status_code, 403)

        # Responder registers their own field incident, submits report + evidence, DMO verifies
        resp_inc = self.client.post(
            "/api/incidents",
            headers=resp_hdr,
            json={
                "hazard_category": "Flood",
                "title": "Stage 4 Responder Field Incident",
                "description": "Local waterlogging reported by field responder",
                "location": "Hyderabad, Telangana",
                "severity": "Moderate",
            },
        )
        self.assertEqual(resp_inc.status_code, 201, resp_inc.get_json())
        resp_inc_id = resp_inc.get_json()["incident"]["incident_id"]

        fr_resp = self.client.post(
            "/api/field-reports",
            headers=resp_hdr,
            json={
                "incident_id": resp_inc_id,
                "report_type": "FIELD_OBSERVATION",
                "summary": "Stage 4 ground check",
                "observations": "Road clear and medical camp active",
                "location_text": "Hyderabad",
                "latitude": 17.385,
                "longitude": 78.4867,
            },
        )
        self.assertEqual(fr_resp.status_code, 201, fr_resp.get_json())
        rep_id = fr_resp.get_json()["report"]["report_id"]

        # Spoofed .png rejected by magic-byte check
        bad_ev = self.client.post(
            f"/api/field-reports/{rep_id}/evidence",
            headers=resp_hdr,
            data={"file": (io.BytesIO(b"<html>fake</html>"), "fake.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_ev.status_code, 400)

        # Valid PNG accepted & downloadable by authorized DMO
        good_ev = self.client.post(
            f"/api/field-reports/{rep_id}/evidence",
            headers=resp_hdr,
            data={"file": (io.BytesIO(b"\x89PNG\r\n\x1a\nvalid-png-bytes"), "scene.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(good_ev.status_code, 201, good_ev.get_json())
        ev_id = good_ev.get_json()["evidence"]["evidence_id"]
        dl = self.client.get(f"/api/evidence/{ev_id}", headers=dmo_hdr)
        self.assertEqual(dl.status_code, 200)
        dl.close()

        self.assertEqual(
            self.client.post(
                f"/api/field-reports/{rep_id}/verify",
                headers=dmo_hdr,
                json={"status": "VERIFIED", "note": "Verified in Stage 4"},
            ).status_code,
            200,
        )

        # 5. Notification preferences & simulated delivery log
        pref_upd = self.client.patch(
            "/api/notifications/preferences",
            headers=dmo_hdr,
            json={"in_app_enabled": True, "email_enabled": True},
        )
        self.assertEqual(pref_upd.status_code, 200)
        notif_test = self.client.post("/api/notifications/test", headers=dmo_hdr, json={})
        self.assertEqual(notif_test.status_code, 201, notif_test.get_json())
        dlvs = self.client.get("/api/notifications/deliveries?limit=10", headers=dmo_hdr)
        self.assertEqual(dlvs.status_code, 200)
        self.assertGreaterEqual(len(dlvs.get_json()["deliveries"]), 1)

        # 6. Online SQLite Backup & Restore Recovery Verification
        backup_dir = Path(_TEST_TMP_DIR) / "backups"
        backup_path = backup_sqlite_database(_STAGE4_DB, backup_dir)
        self.assertTrue(backup_path.is_file())
        with sqlite3.connect(str(backup_path)) as bconn:
            chk = bconn.execute("PRAGMA integrity_check;").fetchone()
            self.assertEqual(chk[0], "ok")
            ev_cnt = bconn.execute("SELECT COUNT(*) FROM evidence_metadata").fetchone()[0]
            self.assertEqual(ev_cnt, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
