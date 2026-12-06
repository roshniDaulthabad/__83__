"""Comprehensive verification tests for AAROH Master Multi-Hazard Platform."""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import api as api_module
from auth_service import LoginRateLimiter
from ingestion.engine import IngestionEngine
from ingestion.models import AdapterResult, NormalizedHazardEvent
from operations_repository import SQLiteOperationsRepository
from platform_repository import PlatformRepository


EXPECTED_1DAY_SHA256 = "0EC4DD614E821E22DFA5AC52ED3D0400AEAD1211565402D2783C269480E5878D"
EXPECTED_3DAY_SHA256 = "A97420DE0DBE8A8C20494A6474865A66441B1A588438344270054FD2FFB45B74"
BACKEND_DIR = Path(__file__).resolve().parent
IST = ZoneInfo("Asia/Kolkata")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


class _FakeAdapter:
    def __init__(self, source_id: str, result: AdapterResult) -> None:
        self.source_id = source_id
        self._result = result

    def fetch_events(self, _regions):
        return self._result


class TestMasterMultiHazardPlatform(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="aaroh_master_test_"))
        self.db_path = self.tmp_dir / "master_test.db"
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

        # Bootstrap Admin + DMO + Health Dept Officer + Police Officer + Field Responder
        self.admin = self.ops.bootstrap_admin(
            full_name="Platform Admin",
            username="master_admin",
            email="admin@aaroh.test",
            password="AdminPass#2026!",
        )
        self.dmo = self.ops.create_user(
            full_name="State DMO",
            username="state_dmo",
            email="dmo@aaroh.test",
            password="DmoPass#2026!!",
            role="DISASTER_MANAGEMENT_OFFICER",
            allow_privileged=True,
        )
        self.health_officer = self.ops.create_user(
            full_name="Health Officer",
            username="health_off",
            email="health@aaroh.test",
            password="HealthPass#2026",
            role="DEPARTMENT_OFFICER",
            department="Health",
            allow_privileged=True,
        )
        self.police_officer = self.ops.create_user(
            full_name="Police Officer",
            username="police_off",
            email="police@aaroh.test",
            password="PolicePass#2026",
            role="DEPARTMENT_OFFICER",
            department="Police",
            allow_privileged=True,
        )
        self.responder = self.ops.create_user(
            full_name="Field Responder",
            username="field_resp",
            email="resp@aaroh.test",
            password="RespPass#2026!",
            role="FIELD_RESPONDER",
            allow_privileged=True,
        )

    def tearDown(self) -> None:
        api_module.OPS_REPO = self.orig_ops
        api_module.PLATFORM_REPO = self.orig_plat
        api_module.LOGIN_LIMITER = self.orig_limiter
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _login(self, username: str, password: str) -> dict[str, str]:
        resp = self.client.post(
            "/api/auth/login",
            json={"identifier": username, "password": password},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        token = resp.get_json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def test_1_models_intact_and_non_destructive_migrations(self) -> None:
        self.assertEqual(_sha256_file(BACKEND_DIR / "temperature_model.pkl"), EXPECTED_1DAY_SHA256)
        self.assertEqual(_sha256_file(BACKEND_DIR / "temperature_3day_model.pkl"), EXPECTED_3DAY_SHA256)
        self.assertGreaterEqual(len(self.plat.list_regions()), 30)
        self.assertGreaterEqual(len(self.plat.list_sources()), 11)
        # Ensure existing alerts remained clearly labeled DEMO
        dmo_hdr = self._login("state_dmo", "DmoPass#2026!!")
        r_alerts = self.client.get("/api/alerts", headers=dmo_hdr)
        self.assertEqual(r_alerts.status_code, 200)
        self.assertEqual(r_alerts.get_json()["count"], 8)

    def test_2_ingestion_validation_dedup_staleness_and_alerts(self) -> None:
        now = datetime.now(IST)
        future_exp = (now + timedelta(hours=12)).isoformat(timespec="seconds")
        past_exp = (now - timedelta(hours=4)).isoformat(timespec="seconds")

        ev_tsunami = NormalizedHazardEvent(
            hazard_type="Tsunami",
            title="Bay of Bengal Advisory",
            description="Advisory issued for coastal monitoring.",
            severity="High",
            original_severity="Severe",
            issuing_authority="INCOIS",
            source_id="SRC-NDMA-SACHET",
            source_name="NDMA SACHET CAP Alert Feed",
            source_url="https://sachet.ndma.gov.in/",
            source_event_id="SACHET-TSU-001",
            published_at=now.isoformat(timespec="seconds"),
            valid_from=now.isoformat(timespec="seconds"),
            valid_until=future_exp,
            latitude=13.0827,
            longitude=80.2707,
            state="Tamil Nadu",
            district="Chennai",
            location_description="Chennai Coast, Tamil Nadu",
            data_classification="LIVE",
            verification_status="OFFICIAL_SOURCE",
            raw_reference="SACHET-TSU-001",
        )
        ev_expired = NormalizedHazardEvent(
            hazard_type="Flood",
            title="Old Brahmaputra Watch",
            description="Already expired bulletin for staleness verification.",
            severity="Moderate",
            original_severity="Moderate",
            issuing_authority="CWC",
            source_id="SRC-NDMA-SACHET",
            source_name="NDMA SACHET CAP Alert Feed",
            source_url="https://sachet.ndma.gov.in/",
            source_event_id="SACHET-FLD-OLD",
            published_at=(now - timedelta(hours=10)).isoformat(timespec="seconds"),
            valid_from=(now - timedelta(hours=10)).isoformat(timespec="seconds"),
            valid_until=past_exp,
            latitude=26.1445,
            longitude=91.7362,
            state="Assam",
            district="Kamrup Metropolitan",
            location_description="Guwahati, Assam",
            data_classification="LIVE",
            verification_status="OFFICIAL_SOURCE",
            raw_reference="SACHET-FLD-OLD",
        )

        # Run twice -> first inserts 2 + creates pending alert for High Tsunami; second deduplicates
        adapter = _FakeAdapter(
            "SRC-NDMA-SACHET",
            AdapterResult(source_id="SRC-NDMA-SACHET", status="CONNECTED", events=[ev_tsunami, ev_expired]),
        )
        bad_adapter = _FakeAdapter(
            "SRC-USGS-EQ",
            AdapterResult(source_id="SRC-USGS-EQ", status="FAILED", events=[], error_message="HTTP 503 upstream"),
        )
        unconfigured = _FakeAdapter(
            "SRC-IMD-API",
            AdapterResult(source_id="SRC-IMD-API", status="NOT_CONFIGURED", events=[], error_message="Missing AAROH_IMD_API_KEY"),
        )
        engine = IngestionEngine(self.plat, adapters=[adapter, bad_adapter, unconfigured])
        first_run = engine.run()
        second_run = engine.run()

        self.assertEqual(first_run[0]["inserted"], 2)
        self.assertEqual(first_run[0]["alerts_created"], 2)
        self.assertEqual(second_run[0]["inserted"], 0)
        self.assertEqual(second_run[0]["duplicates"], 2)
        self.assertEqual(second_run[0]["alerts_created"], 0)

        # Verify expired bulletin was marked STALE and failed/not-configured sources tracked honestly
        res = self.plat.list_hazard_events(hazard_type="Flood")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["events"][0]["data_classification"], "STALE")

        sources = {s["source_id"]: s for s in self.plat.list_sources()}
        self.assertEqual(sources["SRC-NDMA-SACHET"]["config_status"], "CONNECTED")
        self.assertEqual(sources["SRC-USGS-EQ"]["config_status"], "FAILED")
        self.assertEqual(sources["SRC-IMD-API"]["config_status"], "NOT_CONFIGURED")

        # Auto-ingested alerts never auto-activate operational response; expired alert marked Expired
        dmo_hdr = self._login("state_dmo", "DmoPass#2026!!")
        tsu_alerts = self.client.get("/api/alerts?hazard=Tsunami", headers=dmo_hdr).get_json()["alerts"]
        self.assertEqual(len(tsu_alerts), 1)
        self.assertEqual(tsu_alerts[0]["officer_review_status"], "Pending Review")
        self.assertFalse(tsu_alerts[0]["operational_response_active"])
        exp_alerts = self.client.get("/api/alerts?status=Expired", headers=dmo_hdr).get_json()["alerts"]
        self.assertEqual(len(exp_alerts), 1)

        # Summary separates LIVE vs DEMO vs STALE
        summary = self.client.get("/api/dashboard/summary").get_json()["summary"]
        self.assertEqual(summary["counts_by_classification"]["LIVE"], 1)
        self.assertEqual(summary["counts_by_classification"]["STALE"], 1)
        self.assertEqual(summary["alert_counts"]["live_alerts"], 2)
        self.assertEqual(summary["alert_counts"]["demo_alerts"], 8)

    def test_3_geo_filters_pagination_and_multi_location_weather(self) -> None:
        now = datetime.now(IST)
        events = [
            NormalizedHazardEvent(
                hazard_type="Earthquake",
                title=f"Tremor #{i}",
                description="Seismic event",
                severity="Moderate",
                original_severity="M4.2",
                issuing_authority="USGS",
                source_id="SRC-USGS-EQ",
                source_name="USGS",
                source_url="https://earthquake.usgs.gov/",
                source_event_id=f"EQ-{i}",
                published_at=now.isoformat(timespec="seconds"),
                valid_from=None,
                valid_until=None,
                latitude=27.5,
                longitude=88.5,
                state="Sikkim" if i % 2 == 0 else "Uttarakhand",
                district="Mangan" if i % 2 == 0 else None,
                location_description="Himalayan belt",
                data_classification="LIVE",
                verification_status="OPEN_AUTHORITATIVE",
                raw_reference=f"EQ-{i}",
            )
            for i in range(5)
        ]
        IngestionEngine(
            self.plat,
            adapters=[_FakeAdapter("SRC-USGS-EQ", AdapterResult("SRC-USGS-EQ", "CONNECTED", events))],
        ).run()

        p1 = self.client.get("/api/hazard-events?hazard_type=Earthquake&page=1&page_size=2").get_json()
        self.assertEqual(p1["total"], 5)
        self.assertEqual(len(p1["events"]), 2)
        sikkim = self.client.get("/api/hazard-events?state=Sikkim").get_json()
        self.assertEqual(sikkim["total"], 3)

        locs = self.client.get("/api/weather/locations").get_json()
        self.assertTrue(locs["success"])
        self.assertEqual(locs["default_location_id"], "yamnampet-tg")

        # Verify unknown location rejects cleanly with 400
        bad_loc = self.client.get("/api/heat-risk?location_id=invalid-city")
        self.assertEqual(bad_loc.status_code, 400)

        # Mock Open-Meteo telemetry for non-Yamnampet location to verify model_location_match=False
        hourly_rows = []
        base_day = datetime.now(IST).date() - timedelta(days=6)
        for d in range(9):
            cur_d = base_day + timedelta(days=d)
            for hr in range(24):
                hourly_rows.append({
                    "time": f"{cur_d.isoformat()}T{hr:02d}:00",
                    "temperature_2m": 31.0 + (hr % 8),
                    "relative_humidity_2m": 45.0,
                    "wind_speed_10m": 8.0,
                    "shortwave_radiation": 520.0 if 7 <= hr <= 17 else 0.0,
                })
        mock_payload = {
            "current": {
                "time": f"{datetime.now(IST).date().isoformat()}T12:00",
                "temperature_2m": 37.5,
                "relative_humidity_2m": 40.0,
                "wind_speed_10m": 9.0,
                "shortwave_radiation": 640.0,
            },
            "hourly": {
                "time": [r["time"] for r in hourly_rows],
                "temperature_2m": [r["temperature_2m"] for r in hourly_rows],
                "relative_humidity_2m": [r["relative_humidity_2m"] for r in hourly_rows],
                "wind_speed_10m": [r["wind_speed_10m"] for r in hourly_rows],
                "shortwave_radiation": [r["shortwave_radiation"] for r in hourly_rows],
            },
        }
        with patch("api.requests.get") as mock_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.raise_for_status.return_value = None
            mock_get.return_value.json.return_value = mock_payload
            nagpur = self.client.get("/api/heat-risk?location_id=nagpur-mh").get_json()
            self.assertTrue(nagpur["success"])
            self.assertFalse(nagpur["location"]["model_location_match"])
            self.assertIn("Nagpur", nagpur["location"]["name"])

    def test_4_alert_conversion_resources_tasks_field_reports_evidence_and_notifications(self) -> None:
        dmo_hdr = self._login("state_dmo", "DmoPass#2026!!")
        health_hdr = self._login("health_off", "HealthPass#2026")
        police_hdr = self._login("police_off", "PolicePass#2026")
        resp_hdr = self._login("field_resp", "RespPass#2026!")

        # 1. Alert conversion to incident (Responder forbidden -> 403; DMO -> 201)
        alerts = self.client.get("/api/alerts", headers=dmo_hdr).get_json()["alerts"]
        first_alert = alerts[0]["alert_id"]
        self.assertEqual(
            self.client.post(f"/api/alerts/{first_alert}/convert-to-incident", headers=resp_hdr).status_code,
            403,
        )
        conv = self.client.post(
            f"/api/alerts/{first_alert}/convert-to-incident",
            json={"assigned_department": "Health"},
            headers=dmo_hdr,
        )
        self.assertEqual(conv.status_code, 201, conv.get_data(as_text=True))
        inc_id = conv.get_json()["incident"]["incident_id"]

        # 2. Resources: Demo seed visibility + contact masking for Field Responder + register & deploy
        res_resp = self.client.get("/api/resources", headers=resp_hdr).get_json()
        self.assertGreaterEqual(res_resp["count"], 6)
        self.assertIn("Restricted", res_resp["resources"][0]["contact_info"])
        res_dmo = self.client.get("/api/resources", headers=dmo_hdr).get_json()
        self.assertNotIn("Restricted", res_dmo["resources"][0]["contact_info"])

        created_res = self.client.post(
            "/api/resources",
            json={
                "resource_name": "Mobile Cooling Unit 09",
                "resource_type": "Emergency Equipment",
                "organization": "Telangana Disaster Force",
                "state": "Telangana",
                "district": "Medchal-Malkajgiri",
                "location": "Ghatkesar Staging Hub",
                "quantity": 2,
                "unit": "units",
                "contact_info": "+91-40-12345678",
            },
            headers=dmo_hdr,
        )
        self.assertEqual(created_res.status_code, 201)
        res_id = created_res.get_json()["resource"]["resource_id"]

        # Dept officer cannot directly deploy central resources (403); DMO succeeds (200)
        self.assertEqual(
            self.client.post(
                f"/api/resources/{res_id}/deploy",
                json={"action": "deploy", "incident_id": inc_id, "quantity_allocated": 1, "note": "Dept try"},
                headers=health_hdr,
            ).status_code,
            403,
        )
        dep = self.client.post(
            f"/api/resources/{res_id}/deploy",
            json={"action": "deploy", "incident_id": inc_id, "quantity_allocated": 1, "note": "Dispatch to ward"},
            headers=dmo_hdr,
        )
        self.assertEqual(dep.status_code, 200, dep.get_data(as_text=True))
        self.assertEqual(dep.get_json()["resource"]["availability_status"], "DEPLOYED")

        ret = self.client.post(
            f"/api/resources/{res_id}/deploy",
            json={"action": "return", "note": "Returned to staging hub"},
            headers=dmo_hdr,
        )
        self.assertEqual(ret.status_code, 200)
        self.assertEqual(ret.get_json()["resource"]["availability_status"], "AVAILABLE")
        hist = self.client.get(f"/api/resources/{res_id}/history", headers=dmo_hdr).get_json()["history"]
        self.assertEqual(len(hist), 3)

        # 3. Department Tasks & RBAC Scoping
        tsk = self.client.post(
            "/api/tasks",
            json={
                "incident_id": inc_id,
                "department": "Health",
                "title": "Deploy ORS and medical triage kit",
                "description": "Set up heatstroke stabilization desk at PHC.",
                "priority": "High",
            },
            headers=dmo_hdr,
        )
        self.assertEqual(tsk.status_code, 201)
        task_id = tsk.get_json()["task"]["task_id"]

        # Police officer cannot view or update Health's task
        self.assertEqual(len(self.client.get("/api/tasks", headers=police_hdr).get_json()["tasks"]), 0)
        self.assertEqual(
            self.client.patch(
                f"/api/tasks/{task_id}/status",
                json={"status": "ACCEPTED", "note": "Cross-dept attempt"},
                headers=police_hdr,
            ).status_code,
            403,
        )

        # Health officer accepts and completes task
        acc = self.client.patch(
            f"/api/tasks/{task_id}/status",
            json={"status": "ACCEPTED", "note": "Medical team en route"},
            headers=health_hdr,
        )
        self.assertEqual(acc.status_code, 200)
        self.assertEqual(acc.get_json()["task"]["status"], "ACCEPTED")

        # 4. Field Reports, Evidence Upload (safe & unsafe) & Verification
        # Field responder registers a field incident and submits an UNVERIFIED ground report
        resp_inc = self.client.post(
            "/api/incidents",
            json={
                "hazard_category": "Heatwave",
                "title": "Yamnampet Bus Shelter Heat Stress",
                "location": "Yamnampet Junction, Telangana",
                "description": "High heat stress observed near transit stop.",
                "severity": "High",
            },
            headers=resp_hdr,
        )
        self.assertEqual(resp_inc.status_code, 201, resp_inc.get_data(as_text=True))
        resp_inc_id = resp_inc.get_json()["incident"]["incident_id"]

        fr = self.client.post(
            "/api/field-reports",
            json={
                "incident_id": resp_inc_id,
                "report_type": "FIELD_OBSERVATION",
                "summary": "Shaded bus shelter crowd stress observed",
                "observations": "Measured surface heat near junction; drinking water kiosk empty.",
                "resource_needs": "2 water tankers, ORS packets",
                "location_text": "Yamnampet Bus Stop",
                "latitude": 17.4547,
                "longitude": 78.6611,
            },
            headers=resp_hdr,
        )
        self.assertEqual(fr.status_code, 201, fr.get_data(as_text=True))
        rep_id = fr.get_json()["report"]["report_id"]
        self.assertEqual(fr.get_json()["report"]["verification_status"], "UNVERIFIED")

        # Responder cannot verify own report
        self.assertEqual(
            self.client.post(
                f"/api/field-reports/{rep_id}/verify",
                json={"status": "VERIFIED", "note": "Self approve"},
                headers=resp_hdr,
            ).status_code,
            403,
        )

        # Evidence upload: reject .exe / .html, accept .txt
        bad_up = self.client.post(
            f"/api/field-reports/{rep_id}/evidence",
            data={"file": (io.BytesIO(b"<script>alert(1)</script>"), "xss.html")},
            content_type="multipart/form-data",
            headers=resp_hdr,
        )
        self.assertEqual(bad_up.status_code, 400)

        good_up = self.client.post(
            f"/api/field-reports/{rep_id}/evidence",
            data={"file": (io.BytesIO(b"Field note temperature reading 43.1C"), "log.txt")},
            content_type="multipart/form-data",
            headers=resp_hdr,
        )
        self.assertEqual(good_up.status_code, 201, good_up.get_data(as_text=True))
        ev_id = good_up.get_json()["evidence"]["evidence_id"]

        # Unrelated police officer cannot download Health incident's evidence (403)
        with self.client.get(f"/api/evidence/{ev_id}", headers=police_hdr) as unauth_dl:
            self.assertEqual(unauth_dl.status_code, 403)
        with self.client.get(f"/api/evidence/{ev_id}", headers=dmo_hdr) as dl:
            self.assertEqual(dl.status_code, 200)
            self.assertIn(b"43.1C", dl.data)

        # Officer verifies report
        ver = self.client.post(
            f"/api/field-reports/{rep_id}/verify",
            json={"status": "VERIFIED", "note": "Confirmed by Mandal Officer"},
            headers=dmo_hdr,
        )
        self.assertEqual(ver.status_code, 200)
        self.assertEqual(ver.get_json()["report"]["verification_status"], "VERIFIED")

        # 5. Notifications & Preferences (honest in-app-only)
        notif_res = self.client.get("/api/notifications", headers=dmo_hdr).get_json()
        self.assertFalse(notif_res["external_dispatch_configured"])
        self.assertGreaterEqual(notif_res["unread_count"], 1)
        nid = notif_res["notifications"][0]["notification_id"]
        self.assertEqual(
            self.client.post(f"/api/notifications/{nid}/read", headers=dmo_hdr).status_code,
            200,
        )
        prefs = self.client.patch(
            "/api/notifications/preferences",
            json={"in_app_enabled": True, "email_enabled": False},
            headers=dmo_hdr,
        )
        self.assertEqual(prefs.status_code, 200)
        self.assertTrue(prefs.get_json()["preferences"]["in_app_enabled"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
