"""Comprehensive Phase 3B authentication, CSRF, token rotation, RBAC & migration tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import jwt

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import api  # noqa: E402
from auth_service import AuthConfig, LoginRateLimiter  # noqa: E402
from operations_repository import ConflictError, SQLiteOperationsRepository  # noqa: E402

EXPECTED_PHASE1_SHA256 = "0EC4DD614E821E22DFA5AC52ED3D0400AEAD1211565402D2783C269480E5878D"
EXPECTED_PHASE2_SHA256 = "A97420DE0DBE8A8C20494A6474865A66441B1A588438344270054FD2FFB45B74"


class TestPhase3BAuthAndRBAC(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "phase3b_test.db"
        self.repo = SQLiteOperationsRepository(db_path=self.db_path)
        self.limiter = LoginRateLimiter(max_attempts=5, window_seconds=300)
        self.repo_patch = patch.object(api, "OPS_REPO", self.repo)
        self.limiter_patch = patch.object(api, "LOGIN_LIMITER", self.limiter)
        self.repo_patch.start()
        self.limiter_patch.start()
        self.client = api.app.test_client()

        self.admin = self.repo.bootstrap_admin(
            full_name="System Admin",
            username="admin_one",
            email="admin@aaroh.local",
            password="AdminStrongPassword1!",
        )

    def tearDown(self):
        self.limiter_patch.stop()
        self.repo_patch.stop()
        self.tmpdir.cleanup()

    def _login(self, identifier: str, password: str):
        resp = self.client.post(
            "/api/auth/login",
            json={"identifier": identifier, "password": password},
        )
        return resp

    def test_1_non_destructive_migration_preserves_phase3a_records(self):
        bak_path = BACKEND_DIR / "backups" / "aaroh_ops.db.phase3b.bak"
        self.assertTrue(bak_path.is_file())
        migrated_db = Path(self.tmpdir.name) / "migrated.db"
        shutil.copyfile(bak_path, migrated_db)

        migrated_repo = SQLiteOperationsRepository(db_path=migrated_db)
        alerts = migrated_repo.list_alerts()
        self.assertEqual(len(alerts), 8)
        alt2 = migrated_repo.get_alert("ALT-2026-002")
        self.assertEqual(alt2["reviewed_by"], "Duty Officer (Demo)")
        self.assertFalse(alt2["identity_verified"])
        self.assertEqual(alt2["review_provenance"], "Unverified Pre-Auth Record")
        self.assertEqual(len(alt2["review_history"]), 1)
        self.assertFalse(alt2["review_history"][0]["identity_verified"])

    def test_2_bootstrap_admin_refuses_second_admin_and_public_register_restricted(self):
        with self.assertRaises(ConflictError):
            self.repo.bootstrap_admin(
                full_name="Second Admin",
                username="admin_two",
                email="admin2@aaroh.local",
                password="AnotherPassword1!",
            )

        # Public registration cannot select privileged role or department
        r_priv = self.client.post(
            "/api/auth/register",
            json={
                "full_name": "Evil User",
                "username": "eviluser",
                "email": "evil@aaroh.local",
                "password": "Password123!",
                "role": "ADMIN",
            },
        )
        self.assertEqual(r_priv.status_code, 403)

        r_dept = self.client.post(
            "/api/auth/register",
            json={
                "full_name": "Dept Escalator",
                "username": "deptesc",
                "email": "deptesc@aaroh.local",
                "password": "Password123!",
                "department": "Health",
            },
        )
        self.assertEqual(r_dept.status_code, 403)

        # Normal public registration creates FIELD_RESPONDER only
        r_ok = self.client.post(
            "/api/auth/register",
            json={
                "full_name": "Field Volunteer",
                "username": "responder1",
                "email": "responder1@aaroh.local",
                "password": "Password123!",
            },
        )
        self.assertEqual(r_ok.status_code, 201)
        user_obj = r_ok.get_json()["user"]
        self.assertEqual(user_obj["role"], "FIELD_RESPONDER")
        self.assertNotIn("password_hash", user_obj)

    def test_3_login_errors_rate_limiting_and_jwt_tampering_expiration(self):
        # Generic login errors (wrong password vs nonexistent user return identical message)
        r_missing = self._login("nobody", "WrongPass123!")
        r_badpw = self._login("admin_one", "WrongPass123!")
        self.assertEqual(r_missing.status_code, 401)
        self.assertEqual(r_badpw.status_code, 401)
        self.assertEqual(r_missing.get_json()["error"], r_badpw.get_json()["error"])

        # Rate limiter triggers 429 on 6th attempt
        for _ in range(3):
            self._login("nobody_limit", "BadPass123!")
        # Already had 2 IP failures above -> 5 total failures reached
        r_limited = self._login("nobody_limit", "BadPass123!")
        self.assertEqual(r_limited.status_code, 429)

        # Fresh limiter for valid login & JWT checks
        self.limiter._attempts.clear()
        r_ok = self._login("admin_one", "AdminStrongPassword1!")
        self.assertEqual(r_ok.status_code, 200)
        body = r_ok.get_json()
        access_token = body["access_token"]

        # Tampered JWT rejected
        tampered = access_token[:-4] + "ABCD"
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {tampered}"}).status_code,
            401,
        )

        # Expired JWT rejected
        expired_tok = jwt.encode(
            {
                "sub": self.admin["user_id"],
                "username": "admin_one",
                "role": "ADMIN",
                "token_type": "access",
                "jti": "expired-jti",
                "iat": int((datetime.now(timezone.utc) - timedelta(hours=2)).timestamp()),
                "exp": int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp()),
            },
            api.AUTH_CONFIG.jwt_secret,
            algorithm="HS256",
        )
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired_tok}"}).status_code,
            401,
        )

        # Valid /api/auth/me returns profile without password_hash
        r_me = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {access_token}"})
        self.assertEqual(r_me.status_code, 200)
        self.assertEqual(r_me.get_json()["user"]["username"], "admin_one")
        self.assertNotIn("password_hash", r_me.get_json()["user"])

    def test_4_csrf_protection_refresh_rotation_reuse_detection_and_logout(self):
        r_login = self._login("admin_one", "AdminStrongPassword1!")
        self.assertEqual(r_login.status_code, 200)
        csrf1 = r_login.get_json()["csrf_token"]

        # Verify HttpOnly refresh cookie flags
        set_cookies = r_login.headers.getlist("Set-Cookie")
        refresh_header = next(c for c in set_cookies if c.startswith("aaroh_refresh_token="))
        self.assertIn("HttpOnly", refresh_header)
        self.assertIn("Path=/api/auth", refresh_header)

        # Capture initial refresh cookie value before rotating
        old_refresh_cookie_value = refresh_header.split(";", 1)[0].split("=", 1)[1]

        # Refresh without CSRF header fails with 403
        self.assertEqual(self.client.post("/api/auth/refresh").status_code, 403)
        self.assertEqual(
            self.client.post("/api/auth/refresh", headers={"X-CSRF-Token": "wrong"}).status_code,
            403,
        )

        # Disallowed Origin fails with 403
        self.assertEqual(
            self.client.post(
                "/api/auth/refresh",
                headers={"X-CSRF-Token": csrf1, "Origin": "https://evil.example.com"},
            ).status_code,
            403,
        )

        # Valid refresh rotates token & updates CSRF
        r_ref = self.client.post("/api/auth/refresh", headers={"X-CSRF-Token": csrf1})
        self.assertEqual(r_ref.status_code, 200)
        csrf2 = r_ref.get_json()["csrf_token"]
        self.assertNotEqual(csrf1, csrf2)

        # Reuse detection: replay old refresh cookie -> 401 AND revokes new session too
        self.client.set_cookie("aaroh_refresh_token", old_refresh_cookie_value, path="/api/auth")
        r_reuse = self.client.post("/api/auth/refresh", headers={"X-CSRF-Token": csrf2})
        self.assertEqual(r_reuse.status_code, 401)
        self.assertIn("reuse", r_reuse.get_json()["error"].lower())

        # Re-login and test logout revocation (both cookie clearing and DB revocation)
        r_login2 = self._login("admin_one", "AdminStrongPassword1!")
        csrf3 = r_login2.get_json()["csrf_token"]
        logout_refresh_hdr = next(
            c for c in r_login2.headers.getlist("Set-Cookie") if c.startswith("aaroh_refresh_token=")
        )
        revoked_refresh_val = logout_refresh_hdr.split(";", 1)[0].split("=", 1)[1]

        r_logout = self.client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf3})
        self.assertEqual(r_logout.status_code, 200)
        # Cookies were cleared -> CSRF check fails with 403
        self.assertEqual(
            self.client.post("/api/auth/refresh", headers={"X-CSRF-Token": csrf3}).status_code,
            403,
        )
        # Replaying the revoked refresh cookie with a valid CSRF pair fails with 401
        self.client.set_cookie("aaroh_refresh_token", revoked_refresh_val, path="/api/auth")
        self.client.set_cookie("aaroh_csrf_token", csrf3, path="/")
        self.assertEqual(
            self.client.post("/api/auth/refresh", headers={"X-CSRF-Token": csrf3}).status_code,
            401,
        )

    def test_5_rbac_alert_incident_scoping_and_server_identity(self):
        admin_tok = self._login("admin_one", "AdminStrongPassword1!").get_json()["access_token"]
        admin_hdr = {"Authorization": f"Bearer {admin_tok}"}

        # Admin creates DMO, Department Officer (Health), and two Field Responders
        dmo = self.client.post(
            "/api/admin/users",
            headers=admin_hdr,
            json={
                "full_name": "DMO Priya",
                "username": "dmo_priya",
                "email": "dmo@aaroh.local",
                "password": "Password123!",
                "role": "DISASTER_MANAGEMENT_OFFICER",
            },
        ).get_json()["user"]
        dept = self.client.post(
            "/api/admin/users",
            headers=admin_hdr,
            json={
                "full_name": "Health Officer Kumar",
                "username": "dept_health",
                "email": "health@aaroh.local",
                "password": "Password123!",
                "role": "DEPARTMENT_OFFICER",
                "department": "Health",
            },
        ).get_json()["user"]
        resp1 = self.client.post(
            "/api/admin/users",
            headers=admin_hdr,
            json={
                "full_name": "Responder Asha",
                "username": "resp_asha",
                "email": "asha@aaroh.local",
                "password": "Password123!",
                "role": "FIELD_RESPONDER",
            },
        ).get_json()["user"]
        self.client.post(
            "/api/admin/users",
            headers=admin_hdr,
            json={
                "full_name": "Responder Ravi",
                "username": "resp_ravi",
                "email": "ravi@aaroh.local",
                "password": "Password123!",
                "role": "FIELD_RESPONDER",
            },
        )

        dmo_hdr = {"Authorization": f"Bearer {self._login('dmo_priya', 'Password123!').get_json()['access_token']}"}
        dept_hdr = {"Authorization": f"Bearer {self._login('dept_health', 'Password123!').get_json()['access_token']}"}
        r1_hdr = {"Authorization": f"Bearer {self._login('resp_asha', 'Password123!').get_json()['access_token']}"}
        r2_hdr = {"Authorization": f"Bearer {self._login('resp_ravi', 'Password123!').get_json()['access_token']}"}

        # Unauthenticated requests rejected
        self.assertEqual(self.client.get("/api/alerts").status_code, 401)
        self.assertEqual(self.client.get("/api/incidents").status_code, 401)

        # Dept officer and responder cannot view or review alerts
        self.assertEqual(self.client.get("/api/alerts", headers=dept_hdr).status_code, 403)
        self.assertEqual(self.client.get("/api/alerts", headers=r1_hdr).status_code, 403)
        self.assertEqual(
            self.client.post(
                "/api/alerts/ALT-2026-001/review",
                headers=r1_hdr,
                json={"action": "approve", "reason": "Unauthorized attempt"},
            ).status_code,
            403,
        )

        # DMO reviews alert; client-supplied 'reviewer' spoofing is ignored
        r_rev = self.client.post(
            "/api/alerts/ALT-2026-001/review",
            headers=dmo_hdr,
            json={
                "action": "approve",
                "reviewer": "Spoofed Name",
                "reason": "DMO verified simulated heat alert.",
            },
        )
        self.assertEqual(r_rev.status_code, 200)
        alert_obj = r_rev.get_json()["alert"]
        self.assertEqual(alert_obj["reviewed_by"], "DMO Priya (dmo_priya)")
        self.assertEqual(alert_obj["reviewed_by_user_id"], dmo["user_id"])
        self.assertTrue(alert_obj["identity_verified"])

        # Responder 1 reports incident (spoofed reported_by ignored)
        inc_r1 = self.client.post(
            "/api/incidents",
            headers=r1_hdr,
            json={
                "hazard_category": "Heatwave",
                "title": "Outdoor worker heat exhaustion report",
                "location": "Yamnampet Bus Stand",
                "description": "Two field workers experiencing dizziness in shade deficit.",
                "severity": "High",
                "reported_by": "Fake Reporter",
            },
        )
        self.assertEqual(inc_r1.status_code, 201)
        inc1 = inc_r1.get_json()["incident"]
        self.assertEqual(inc1["reported_by"], "Responder Asha (resp_asha)")
        self.assertEqual(inc1["reported_by_user_id"], resp1["user_id"])

        # DMO creates a Power-department incident (not visible to Health Dept Officer or Responder 1)
        inc_power = self.client.post(
            "/api/incidents",
            headers=dmo_hdr,
            json={
                "hazard_category": "Severe Storm",
                "title": "Feeder trip near substation",
                "location": "Ghatkesar Substation",
                "description": "Feeder fault reported during gust.",
                "severity": "Moderate",
                "assigned_department": "Power",
            },
        ).get_json()["incident"]

        # DMO assigns inc1 to Health department & Responder 1
        r_assign = self.client.patch(
            f"/api/incidents/{inc1['incident_id']}/assign",
            headers=dmo_hdr,
            json={
                "assigned_department": "Health",
                "assigned_user_id": resp1["user_id"],
                "note": "Assigning medical unit and field responder.",
            },
        )
        self.assertEqual(r_assign.status_code, 200)

        # Visibility check:
        # - Responder 1 sees inc1, NOT inc_power
        r1_list = self.client.get("/api/incidents", headers=r1_hdr).get_json()["incidents"]
        self.assertEqual([i["incident_id"] for i in r1_list], [inc1["incident_id"]])
        # - Responder 2 sees neither (403 on direct get)
        self.assertEqual(self.client.get("/api/incidents", headers=r2_hdr).get_json()["incidents"], [])
        self.assertEqual(
            self.client.get(f"/api/incidents/{inc1['incident_id']}", headers=r2_hdr).status_code,
            403,
        )
        # - Health Dept Officer sees inc1, NOT inc_power (403 on inc_power)
        dept_list = self.client.get("/api/incidents", headers=dept_hdr).get_json()["incidents"]
        self.assertEqual([i["incident_id"] for i in dept_list], [inc1["incident_id"]])
        self.assertEqual(
            self.client.get(f"/api/incidents/{inc_power['incident_id']}", headers=dept_hdr).status_code,
            403,
        )

        # Dept officer & responder cannot change lifecycle status (403), but can submit permitted updates
        self.assertEqual(
            self.client.patch(
                f"/api/incidents/{inc1['incident_id']}/status",
                headers=dept_hdr,
                json={"status": "Verified", "note": "Unauthorized lifecycle change"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/incidents/{inc1['incident_id']}/status",
                headers=r1_hdr,
                json={"status": "Verified", "note": "Unauthorized lifecycle change"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f"/api/incidents/{inc1['incident_id']}/updates",
                headers=dept_hdr,
                json={"update_type": "DEPARTMENT_UPDATE", "note": "ORS kits dispatched from PHC."},
            ).status_code,
            201,
        )
        self.assertEqual(
            self.client.post(
                f"/api/incidents/{inc1['incident_id']}/updates",
                headers=r1_hdr,
                json={"update_type": "FIELD_REPORT", "note": "Patients moved to shaded cooling tent."},
            ).status_code,
            201,
        )
        # Responder cannot submit DEPARTMENT_UPDATE
        self.assertEqual(
            self.client.post(
                f"/api/incidents/{inc1['incident_id']}/updates",
                headers=r1_hdr,
                json={"update_type": "DEPARTMENT_UPDATE", "note": "Wrong update type"},
            ).status_code,
            403,
        )

    def test_6_admin_user_management_disabled_users_and_last_admin_protection(self):
        admin_tok = self._login("admin_one", "AdminStrongPassword1!").get_json()["access_token"]
        admin_hdr = {"Authorization": f"Bearer {admin_tok}"}

        # Cannot disable or demote self / last active admin
        self.assertEqual(
            self.client.post(
                f"/api/admin/users/{self.admin['user_id']}/disable",
                headers=admin_hdr,
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/admin/users/{self.admin['user_id']}/role",
                headers=admin_hdr,
                json={"role": "FIELD_RESPONDER"},
            ).status_code,
            403,
        )

        # Create second user (DMO), ensure non-admin gets 403 on admin endpoints
        dmo = self.client.post(
            "/api/admin/users",
            headers=admin_hdr,
            json={
                "full_name": "DMO Test",
                "username": "dmo_user",
                "email": "dmo_user@aaroh.local",
                "password": "Password123!",
                "role": "DISASTER_MANAGEMENT_OFFICER",
            },
        ).get_json()["user"]

        dmo_login = self._login("dmo_user", "Password123!")
        dmo_tok = dmo_login.get_json()["access_token"]
        dmo_csrf = dmo_login.get_json()["csrf_token"]
        self.assertEqual(
            self.client.get("/api/admin/users", headers={"Authorization": f"Bearer {dmo_tok}"}).status_code,
            403,
        )

        # Disable DMO -> active access token & refresh cookie immediately blocked
        r_dis = self.client.post(
            f"/api/admin/users/{dmo['user_id']}/disable",
            headers=admin_hdr,
        )
        self.assertEqual(r_dis.status_code, 200)
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {dmo_tok}"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post("/api/auth/refresh", headers={"X-CSRF-Token": dmo_csrf}).status_code,
            401,
        )
        self.assertEqual(self._login("dmo_user", "Password123!").status_code, 401)

        # Re-enable DMO -> login works again
        self.assertEqual(
            self.client.post(
                f"/api/admin/users/{dmo['user_id']}/enable",
                headers=admin_hdr,
            ).status_code,
            200,
        )
        self.assertEqual(self._login("dmo_user", "Password123!").status_code, 200)

        # Promote second user to ADMIN, verify second admin cannot disable/demote last remaining admin
        self.assertEqual(
            self.client.patch(
                f"/api/admin/users/{dmo['user_id']}/role",
                headers=admin_hdr,
                json={"role": "ADMIN"},
            ).status_code,
            200,
        )
        second_admin_tok = self._login("dmo_user", "Password123!").get_json()["access_token"]
        second_hdr = {"Authorization": f"Bearer {second_admin_tok}"}
        # Disable admin_one succeeds while dmo_user is active ADMIN
        self.assertEqual(
            self.client.post(
                f"/api/admin/users/{self.admin['user_id']}/disable",
                headers=second_hdr,
            ).status_code,
            200,
        )
        # Re-enable admin_one, then check last-admin protection via repository
        self.repo.set_user_status(self.admin["user_id"], "ACTIVE", dmo["user_id"])
        self.repo.set_user_status(dmo["user_id"], "DISABLED", self.admin["user_id"])
        with self.assertRaises(ConflictError):
            self.repo.set_user_status(self.admin["user_id"], "DISABLED", "USR-OTHER-SYSTEM")
        with self.assertRaises(ConflictError):
            self.repo.update_user_role(self.admin["user_id"], "FIELD_RESPONDER", "USR-OTHER-SYSTEM")

    def test_7_production_config_fails_closed_without_secret_and_models_intact(self):
        with patch.dict(os.environ, {"AAROH_ENV": "production", "AAROH_JWT_SECRET": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                AuthConfig()

        sha1 = hashlib.sha256((BACKEND_DIR / "temperature_model.pkl").read_bytes()).hexdigest().upper()
        sha2 = hashlib.sha256((BACKEND_DIR / "temperature_3day_model.pkl").read_bytes()).hexdigest().upper()
        self.assertEqual(sha1, EXPECTED_PHASE1_SHA256)
        self.assertEqual(sha2, EXPECTED_PHASE2_SHA256)

    def test_8_user_search_filtering_assignees_and_json_error_handlers(self):
        admin_tok = self._login("admin_one", "AdminStrongPassword1!").get_json()["access_token"]
        admin_hdr = {"Authorization": f"Bearer {admin_tok}"}

        # Register duplicate / invalid validation cases
        self.assertEqual(
            self.client.post(
                "/api/auth/register",
                json={
                    "full_name": "Duplicate Admin",
                    "username": "admin_one",
                    "email": "dup@aaroh.local",
                    "password": "Password123!",
                },
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(
                "/api/auth/register",
                json={
                    "full_name": "Weak User",
                    "username": "weakuser",
                    "email": "not-an-email",
                    "password": "short",
                },
            ).status_code,
            400,
        )

        # Create filtered test users
        self.client.post(
            "/api/admin/users",
            headers=admin_hdr,
            json={
                "full_name": "Meera Health",
                "username": "dept_meera",
                "email": "meera@aaroh.local",
                "password": "Password123!",
                "role": "DEPARTMENT_OFFICER",
                "department": "Health",
            },
        )
        self.client.post(
            "/api/admin/users",
            headers=admin_hdr,
            json={
                "full_name": "Arjun Field",
                "username": "resp_arjun",
                "email": "arjun@aaroh.local",
                "password": "Password123!",
                "role": "FIELD_RESPONDER",
            },
        )

        # Admin search & filter
        r_search = self.client.get(
            "/api/admin/users?role=DEPARTMENT_OFFICER&q=meera",
            headers=admin_hdr,
        )
        self.assertEqual(r_search.status_code, 200)
        self.assertEqual(r_search.get_json()["count"], 1)
        self.assertEqual(r_search.get_json()["users"][0]["username"], "dept_meera")

        # Assignee lookup: allowed for ADMIN/DMO, forbidden for FIELD_RESPONDER, no email/hash exposed
        r_assignees = self.client.get("/api/users/assignees", headers=admin_hdr)
        self.assertEqual(r_assignees.status_code, 200)
        for entry in r_assignees.get_json()["assignees"]:
            self.assertNotIn("email", entry)
            self.assertNotIn("password_hash", entry)

        resp_tok = self._login("resp_arjun", "Password123!").get_json()["access_token"]
        self.assertEqual(
            self.client.get(
                "/api/users/assignees",
                headers={"Authorization": f"Bearer {resp_tok}"},
            ).status_code,
            403,
        )

        # Unknown route returns JSON 404 without HTML stack trace
        r_404 = self.client.get("/api/nonexistent-endpoint")
        self.assertEqual(r_404.status_code, 404)
        self.assertFalse(r_404.get_json()["success"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
