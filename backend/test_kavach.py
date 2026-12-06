"""Verification tests for KAVACH national hazard overview & Authority Action Tracker."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import api as api_module
from auth_service import LoginRateLimiter
from operations_repository import SQLiteOperationsRepository
from platform_repository import PlatformRepository


EXPECTED_1DAY_SHA256 = "0EC4DD614E821E22DFA5AC52ED3D0400AEAD1211565402D2783C269480E5878D"
EXPECTED_3DAY_SHA256 = "A97420DE0DBE8A8C20494A6474865A66441B1A588438344270054FD2FFB45B74"
BACKEND_DIR = Path(__file__).resolve().parent


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


class TestKavachOverviewAndTracker(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="kavach_test_"))
        self.db_path = self.tmp_dir / "kavach_test.db"
        self.evidence_dir = self.tmp_dir / "evidence"
        self.ops = SQLiteOperationsRepository(self.db_path)
        self.plat = PlatformRepository(self.ops, evidence_dir=self.evidence_dir)

        self.orig_ops = api_module.OPS_REPO
        self.orig_plat = api_module.PLATFORM_REPO
        self.orig_limiter = api_module.LOGIN_LIMITER
        api_module.OPS_REPO = self.ops
        api_module.PLATFORM_REPO = self.plat
        api_module.LOGIN_LIMITER = LoginRateLimiter()

        self.client = api_module.app.test_client()

        self.admin = self.ops.bootstrap_admin(
            full_name="KAVACH Admin",
            username="kavach_admin",
            email="admin@kavach.test",
            password="AdminPass#2026!",
        )
        self.dmo = self.ops.create_user(
            full_name="National DMO",
            username="kavach_dmo",
            email="dmo@kavach.test",
            password="DmoPass#2026!!",
            role="DISASTER_MANAGEMENT_OFFICER",
            allow_privileged=True,
        )
        self.health_officer = self.ops.create_user(
            full_name="Health Officer",
            username="health_officer",
            email="health@kavach.test",
            password="HealthPass#2026!",
            role="DEPARTMENT_OFFICER",
            department="Health & Medical Services",
            allow_privileged=True,
        )
        self.pwd_officer = self.ops.create_user(
            full_name="PWD Officer",
            username="pwd_officer",
            email="pwd@kavach.test",
            password="PwdPass#2026!!",
            role="DEPARTMENT_OFFICER",
            department="Public Works Department (PWD)",
            allow_privileged=True,
        )
        self.responder = self.ops.create_user(
            full_name="Field Responder",
            username="field_resp",
            email="resp@kavach.test",
            password="RespPass#2026!",
            role="FIELD_RESPONDER",
        )

    def tearDown(self) -> None:
        api_module.OPS_REPO = self.orig_ops
        api_module.PLATFORM_REPO = self.orig_plat
        api_module.LOGIN_LIMITER = self.orig_limiter
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _login(self, identifier: str, password: str) -> str:
        res = self.client.post(
            "/api/auth/login",
            json={"identifier": identifier, "password": password},
        )
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()["access_token"]

    def test_1_models_intact_and_v5_schema_present(self) -> None:
        self.assertEqual(_sha256_file(BACKEND_DIR / "temperature_model.pkl"), EXPECTED_1DAY_SHA256)
        self.assertEqual(_sha256_file(BACKEND_DIR / "temperature_3day_model.pkl"), EXPECTED_3DAY_SHA256)

        with self.ops._connect() as conn:
            versions = {
                r["version"]
                for r in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            self.assertIn(5, versions)
            self.assertIn(6, versions)
            tables = {
                r["name"]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            self.assertIn("authority_actions", tables)
            self.assertIn("authority_action_history", tables)
            inc_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(incidents)").fetchall()
            }
            self.assertIn("state", inc_cols)
            self.assertIn("district", inc_cols)

    def test_2_hazards_overview_and_honest_states(self) -> None:
        res = self.client.get("/api/hazards/overview")
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(body["summary_counts"]["hazards_total"], 9)

        hazards = body["hazards"]
        slugs = [h["slug"] for h in hazards]
        self.assertEqual(
            slugs,
            [
                "heatwave",
                "flood",
                "cyclone",
                "earthquake",
                "landslide",
                "drought",
                "forest-fire",
                "severe-storm",
                "tsunami",
            ],
        )

        # In fresh isolated DB, Tsunami/Drought should NOT fabricate Low/Safe severity
        drought = next(h for h in hazards if h["slug"] == "drought")
        self.assertIn(drought["data_state"], ("SOURCE NOT CONFIGURED", "NOT CURRENTLY MONITORED"))
        self.assertIsNone(drought["highest_severity"])

    def test_3_hazard_detail_endpoints_and_404(self) -> None:
        for slug in ("heatwave", "earthquake", "forest-fire", "tsunami"):
            res = self.client.get(f"/api/hazards/{slug}")
            self.assertEqual(res.status_code, 200, f"Failed for {slug}")
            data = res.get_json()
            self.assertEqual(data["hazard"]["slug"], slug)
            self.assertIn("events", data)
            self.assertIn("alerts", data)
            self.assertIn("freshness", data)

        bad = self.client.get("/api/hazards/nonexistent-hazard")
        self.assertEqual(bad.status_code, 404)

    def test_4_authority_actions_rbac_truthfulness_and_audit_history(self) -> None:
        # Unauthenticated rejected
        self.assertEqual(self.client.get("/api/authority-actions").status_code, 401)

        admin_tok = self._login("kavach_admin", "AdminPass#2026!")
        dmo_tok = self._login("kavach_dmo", "DmoPass#2026!!")
        health_tok = self._login("health_officer", "HealthPass#2026!")
        pwd_tok = self._login("pwd_officer", "PwdPass#2026!!")
        resp_tok = self._login("field_resp", "RespPass#2026!")

        # Non-ADMIN/DMO cannot create
        for tok in (health_tok, resp_tok):
            r = self.client.post(
                "/api/authority-actions",
                headers={"Authorization": f"Bearer {tok}"},
                json={
                    "hazard_type": "Heatwave",
                    "action_title": "Unauthorized create",
                    "purpose": "Should fail",
                    "responsible_department": "Health & Medical Services",
                },
            )
            self.assertEqual(r.status_code, 403)

        # Cannot create directly as Verified
        bad_ver = self.client.post(
            "/api/authority-actions",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "hazard_type": "Heatwave",
                "action_title": "Cool shelters",
                "purpose": "Open block heatwave shelters",
                "responsible_department": "Health & Medical Services",
                "implementation_status": "Verified",
            },
        )
        self.assertEqual(bad_ver.status_code, 400)

        before_stream = self.plat.get_live_stream_state()["change_token"]

        # Create valid action as Completed without evidence -> must stay Administrator Recorded!
        created_res = self.client.post(
            "/api/authority-actions",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "hazard_type": "Heatwave",
                "recommended_action_code": "REC-HW-02",
                "action_title": "Operationalize Cooling Shelters",
                "purpose": "Provide shade and ORS access at transit hubs",
                "responsible_department": "Health & Medical Services",
                "state": "Telangana",
                "priority": "High",
                "implementation_status": "In Progress",
            },
        )
        self.assertEqual(created_res.status_code, 201, created_res.get_json())
        action = created_res.get_json()["action"]
        action_id = action["action_id"]
        self.assertEqual(action["verification_badge"], "Administrator Recorded")

        after_stream = self.plat.get_live_stream_state()["change_token"]
        self.assertNotEqual(before_stream, after_stream)

        # PWD officer cannot update Health department record
        wrong_dept = self.client.patch(
            f"/api/authority-actions/{action_id}",
            headers={"Authorization": f"Bearer {pwd_tok}"},
            json={"implementation_status": "Completed"},
        )
        self.assertEqual(wrong_dept.status_code, 403)

        # Health officer cannot set Verified status
        self_verify = self.client.patch(
            f"/api/authority-actions/{action_id}",
            headers={"Authorization": f"Bearer {health_tok}"},
            json={
                "implementation_status": "Verified",
                "supporting_evidence": "Local photo log #12",
            },
        )
        self.assertEqual(self_verify.status_code, 403)

        # Health officer marks Completed WITHOUT evidence -> Administrator Recorded (NEVER verified!)
        ho_complete = self.client.patch(
            f"/api/authority-actions/{action_id}",
            headers={"Authorization": f"Bearer {health_tok}"},
            json={
                "implementation_status": "Completed",
                "progress_remarks": "12 booths setup in transit hubs",
            },
        )
        self.assertEqual(ho_complete.status_code, 200)
        self.assertEqual(ho_complete.get_json()["action"]["verification_badge"], "Administrator Recorded")

        # Admin marking Official Source Confirmed without evidence must fail (400)
        no_ev_conf = self.client.patch(
            f"/api/authority-actions/{action_id}",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"verification_badge": "Official Source Confirmed"},
        )
        self.assertEqual(no_ev_conf.status_code, 400)

        # DMO verifies with supporting evidence -> Officer Verified
        dmo_verify = self.client.patch(
            f"/api/authority-actions/{action_id}",
            headers={"Authorization": f"Bearer {dmo_tok}"},
            json={
                "implementation_status": "Verified",
                "progress_remarks": "Verified via inspection memo",
                "supporting_evidence": "GoTS Memo #HW-2026-44",
            },
        )
        self.assertEqual(dmo_verify.status_code, 200)
        verified_act = dmo_verify.get_json()["action"]
        self.assertEqual(verified_act["implementation_status"], "Verified")
        self.assertEqual(verified_act["verification_badge"], "Officer Verified")

        # Responder can inspect audit history read-only
        hist_res = self.client.get(
            f"/api/authority-actions/{action_id}/history",
            headers={"Authorization": f"Bearer {resp_tok}"},
        )
        self.assertEqual(hist_res.status_code, 200)
        hist = hist_res.get_json()["history"]
        self.assertEqual(len(hist), 3)
        self.assertEqual(hist[0]["event_action"], "VERIFIED")
        self.assertEqual(hist[-1]["event_action"], "CREATED")

    def test_5_global_state_and_district_filtering_and_readiness(self) -> None:
        from ingestion.models import AdapterResult, NormalizedHazardEvent

        # Verify /api/geography/hierarchy lists all 36 States/UTs including Telangana -> Hyderabad
        hier_res = self.client.get("/api/geography/hierarchy")
        self.assertEqual(hier_res.status_code, 200)
        hier = hier_res.get_json()
        self.assertEqual(hier["state_count"], 36)
        tg = next(s for s in hier["states"] if s["name"] == "Telangana")
        self.assertIn("Hyderabad", tg["districts"])

        # District boundary endpoint isolates Hyderabad polygon (matching 'Hydrabad' alias cleanly)
        bnd_res = self.client.get("/api/boundaries/geojson?level=ADM2&state=Telangana&district=Hyderabad")
        self.assertEqual(bnd_res.status_code, 200)
        features = bnd_res.get_json()["features"]
        self.assertEqual(len(features), 1)
        self.assertEqual(features[0]["properties"]["name"], "Hyderabad")

        admin_tok = self._login("kavach_admin", "AdminPass#2026!")

        # Seed distinct events across Telangana (Hyderabad), Himachal Pradesh (Kullu), and Unattributed (None)
        ev_tg = NormalizedHazardEvent(
            source_id="SRC-USGS-EQ",
            source_name="USGS Earthquake API",
            issuing_authority="USGS",
            source_event_id="eq-tg-hyd-01",
            hazard_type="Earthquake",
            title="Minor Tremor Hyderabad Basin",
            description="Telemetry event in Hyderabad.",
            severity="Moderate",
            original_severity="M3.4",
            source_url="https://example.test/eq1",
            published_at="2026-11-26T10:00:00+05:30",
            valid_from=None,
            valid_until=None,
            latitude=17.385,
            longitude=78.4867,
            state="Telangana",
            district="Hyderabad",
            location_description="Hyderabad, Telangana",
            data_classification="LIVE",
            verification_status="OPEN_AUTHORITATIVE",
            raw_reference="eq-tg-hyd-01",
            geo_verification_status="BOUNDARY_VERIFIED",
        )
        ev_hp = NormalizedHazardEvent(
            source_id="SRC-USGS-EQ",
            source_name="USGS Earthquake API",
            issuing_authority="USGS",
            source_event_id="eq-hp-kul-01",
            hazard_type="Earthquake",
            title="Tremor Kullu Himachal",
            description="Telemetry event in Himachal Pradesh.",
            severity="High",
            original_severity="M4.6",
            source_url="https://example.test/eq2",
            published_at="2026-11-26T11:00:00+05:30",
            valid_from=None,
            valid_until=None,
            latitude=31.9579,
            longitude=77.1095,
            state="Himachal Pradesh",
            district="Kullu",
            location_description="Kullu, Himachal Pradesh",
            data_classification="LIVE",
            verification_status="OPEN_AUTHORITATIVE",
            raw_reference="eq-hp-kul-01",
            geo_verification_status="BOUNDARY_VERIFIED",
        )
        ev_unattr = NormalizedHazardEvent(
            source_id="SRC-USGS-EQ",
            source_name="USGS Earthquake API",
            issuing_authority="USGS",
            source_event_id="eq-unattr-01",
            hazard_type="Earthquake",
            title="Unattributed Offshore Tremor",
            description="Missing state/district attribution.",
            severity="Low",
            original_severity="M2.8",
            source_url="https://example.test/eq3",
            published_at="2026-11-26T09:00:00+05:30",
            valid_from=None,
            valid_until=None,
            latitude=12.0,
            longitude=88.0,
            state=None,
            district=None,
            location_description="Bay of Bengal",
            data_classification="LIVE",
            verification_status="OPEN_AUTHORITATIVE",
            raw_reference="eq-unattr-01",
            geo_verification_status="BORDER_OR_OFFSHORE",
        )
        self.plat.persist_ingestion_result(
            run_id="RUN-GEO-TEST",
            started_at="2026-11-26T11:05:00+05:30",
            finished_at="2026-11-26T11:05:05+05:30",
            result=AdapterResult(source_id="SRC-USGS-EQ", status="CONNECTED", events=[ev_tg, ev_hp, ev_unattr]),
        )

        # Create 2 incidents (1 in Telangana/Hyderabad, 1 in Himachal Pradesh/Kullu) + tasks + field reports + resources
        inc_tg = self.client.post(
            "/api/incidents",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "hazard_category": "Earthquake",
                "title": "Hyderabad Structural Inspection",
                "location": "Hyderabad, Telangana",
                "state": "Telangana",
                "district": "Hyderabad",
                "description": "Routine post-tremor metro pillar inspection.",
                "severity": "Moderate",
            },
        ).get_json()["incident"]
        inc_hp = self.client.post(
            "/api/incidents",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "hazard_category": "Earthquake",
                "title": "Kullu Road Clearance",
                "location": "Kullu, Himachal Pradesh",
                "state": "Himachal Pradesh",
                "district": "Kullu",
                "description": "Mountain corridor clearance inspection.",
                "severity": "High",
            },
        ).get_json()["incident"]

        self.client.post(
            "/api/tasks",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "incident_id": inc_tg["incident_id"],
                "department": "Public Works Department (PWD)",
                "title": "Inspect metro corridor piers",
                "description": "Verify structural bearings across Secunderabad-Hyderabad stretch.",
                "priority": "Moderate",
            },
        )
        self.client.post(
            "/api/tasks",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "incident_id": inc_hp["incident_id"],
                "department": "Public Works Department (PWD)",
                "title": "Inspect Kullu tunnel portal",
                "description": "Check portal slope.",
                "priority": "High",
            },
        )
        self.client.post(
            "/api/field-reports",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "incident_id": inc_tg["incident_id"],
                "report_type": "FIELD_OBSERVATION",
                "summary": "Hyderabad metro piers intact",
                "observations": "Visual check shows zero cracks on pier caps.",
                "location_text": "Secunderabad",
            },
        )
        self.client.post(
            "/api/resources",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "resource_type": "Ambulance",
                "resource_name": "Hyderabad ALS Unit 9",
                "organization": "Telangana EMS",
                "state": "Telangana",
                "district": "Hyderabad",
                "location": "Osmania Hub, Hyderabad",
                "quantity": 3,
                "verification_status": "VERIFIED",
                "is_demo": False,
            },
        )

        # Verify Telangana Overview excludes HP & unattributed events cleanly and discloses unattributed counts
        tg_ov = self.client.get("/api/hazards/overview?state=Telangana").get_json()
        self.assertEqual(tg_ov["scope"]["level"], "STATE")
        self.assertEqual(tg_ov["summary_counts"]["active_incidents"], 1)
        self.assertEqual(tg_ov["summary_counts"]["open_tasks"], 1)
        self.assertEqual(tg_ov["summary_counts"]["pending_field_reports"], 1)
        self.assertGreaterEqual(tg_ov["unattributed_counts"]["events"], 1)

        eq_card = next(h for h in tg_ov["hazards"] if h["slug"] == "earthquake")
        self.assertEqual(eq_card["live_events_count"], 1)
        self.assertEqual(eq_card["highest_severity"], "Moderate")

        # Verify Hyderabad District filtering isolates exact district resources & events
        hyd_ov = self.client.get("/api/hazards/overview?state=Telangana&district=Hyderabad").get_json()
        self.assertEqual(hyd_ov["scope"]["level"], "DISTRICT")
        amb_bucket = next(b for b in hyd_ov["readiness_breakdown"] if b["category"] == "Ambulances")
        self.assertEqual(amb_bucket["verified_non_demo_records"], 1)
        self.assertEqual(amb_bucket["available_units"], 3)

        # Verify Medchal-Malkajgiri resource isolation does not include Hyderabad-only ambulance
        mdl_res = self.client.get(
            "/api/resources?state=Telangana&district=Medchal-Malkajgiri",
            headers={"Authorization": f"Bearer {admin_tok}"},
        ).get_json()["resources"]
        self.assertFalse(any(r["resource_name"] == "Hyderabad ALS Unit 9" for r in mdl_res))

        # Verify alerts, incidents, tasks, field-reports all isolate Telangana cleanly
        tg_incs = self.client.get(
            "/api/incidents?state=Telangana",
            headers={"Authorization": f"Bearer {admin_tok}"},
        ).get_json()["incidents"]
        self.assertEqual([i["incident_id"] for i in tg_incs], [inc_tg["incident_id"]])

        tg_tasks = self.client.get(
            "/api/tasks?state=Telangana",
            headers={"Authorization": f"Bearer {admin_tok}"},
        ).get_json()["tasks"]
        self.assertEqual(len(tg_tasks), 1)
        self.assertEqual(tg_tasks[0]["incident_id"], inc_tg["incident_id"])

        tg_reps = self.client.get(
            "/api/field-reports?state=Telangana",
            headers={"Authorization": f"Bearer {admin_tok}"},
        ).get_json()["reports"]
        self.assertEqual(len(tg_reps), 1)
        self.assertEqual(tg_reps[0]["incident_id"], inc_tg["incident_id"])


if __name__ == "__main__":
    unittest.main()
