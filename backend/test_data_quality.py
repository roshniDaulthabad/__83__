"""Automated Data Quality, Geographic Correctness & Model Coverage Tests for KAVACH."""

from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Ensure isolated temporary SQLite DB before importing api
_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_dq_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "dq_test.db")
os.environ["AAROH_DISABLE_SCHEDULER"] = "1"
os.environ["AAROH_JWT_SECRET"] = "test-secret-dq-verification-key-2026"

import api  # noqa: E402
from ingestion.models import AdapterResult, NormalizedHazardEvent  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


def _build_mock_openmeteo_hourly() -> dict:
    hourly_rows = []
    base_day = datetime.now(IST).date() - timedelta(days=14)
    for d in range(20):
        cur_d = base_day + timedelta(days=d)
        for hr in range(24):
            hourly_rows.append({
                "time": f"{cur_d.isoformat()}T{hr:02d}:00",
                "temperature_2m": 30.0 + (hr % 8),
                "relative_humidity_2m": 42.0,
                "wind_speed_10m": 7.5,
                "shortwave_radiation": 510.0 if 7 <= hr <= 17 else 0.0,
            })
    return {
        "current": {
            "time": f"{datetime.now(IST).date().isoformat()}T12:00",
            "temperature_2m": 36.8,
            "relative_humidity_2m": 38.0,
            "wind_speed_10m": 8.0,
            "shortwave_radiation": 620.0,
        },
        "hourly": {
            "time": [r["time"] for r in hourly_rows],
            "temperature_2m": [r["temperature_2m"] for r in hourly_rows],
            "relative_humidity_2m": [r["relative_humidity_2m"] for r in hourly_rows],
            "wind_speed_10m": [r["wind_speed_10m"] for r in hourly_rows],
            "shortwave_radiation": [r["shortwave_radiation"] for r in hourly_rows],
            "precipitation": [0.0 for _ in hourly_rows],
        },
    }


class TestDataQualityAndGeography(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        api.OPS_REPO.create_user(
            full_name="DQ Admin",
            username="dq_admin",
            email="dq_admin@kavach.test",
            password="AdminPass#2026!!",
            role="ADMIN",
            department="SDMA",
            status="ACTIVE",
            allow_privileged=True,
        )
        api.OPS_REPO.create_user(
            full_name="DQ Responder",
            username="dq_resp",
            email="dq_resp@kavach.test",
            password="RespPass#2026!!",
            role="FIELD_RESPONDER",
            department="SDRF",
            status="ACTIVE",
            allow_privileged=True,
        )
        cls.client = api.app.test_client()

    def _login(self, username: str, password: str) -> dict[str, str]:
        resp = self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(resp.status_code, 200)
        token = resp.get_json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def test_1_hyderabad_telangana_never_selects_yamnampet_or_bihar(self) -> None:
        resp = self.client.get("/api/weather/locations?state=Telangana&district=Hyderabad")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(data["default_location_id"], "hyderabad-tg")
        loc_ids = [item["location_id"] for item in data["locations"]]
        states = {item["state"] for item in data["locations"]}
        self.assertEqual(states, {"Telangana"})
        self.assertNotIn("patna-br", loc_ids)
        self.assertNotIn("nagpur-mh", loc_ids)
        if "yamnampet-tg" in loc_ids:
            yam = next(item for item in data["locations"] if item["location_id"] == "yamnampet-tg")
            self.assertFalse(yam["is_exact_district_match"])
            self.assertGreater(yam["distance_km"] or 0.0, 0.0)

        # Default national view preserves Yamnampet contract
        nat = self.client.get("/api/weather/locations").get_json()
        self.assertEqual(nat["default_location_id"], "yamnampet-tg")

    def test_2_ml_model_blocked_outside_yamnampet_and_allowed_inside(self) -> None:
        mock_payload = _build_mock_openmeteo_hourly()
        with patch("api.requests.get") as mock_get, patch(
            "forecast_3day_pipeline.requests.get"
        ) as mock_3d_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.raise_for_status.return_value = None
            mock_get.return_value.json.return_value = mock_payload

            mock_3d_get.return_value.status_code = 200
            mock_3d_get.return_value.raise_for_status.return_value = None
            mock_3d_get.return_value.json.return_value = mock_payload

            # Hyderabad -> ML blocked cleanly
            hyd_risk = self.client.get("/api/heat-risk?state=Telangana&district=Hyderabad").get_json()
            self.assertTrue(hyd_risk["success"])
            self.assertEqual(hyd_risk["location"]["location_id"], "hyderabad-tg")
            self.assertFalse(hyd_risk["location"]["model_location_match"])
            self.assertFalse(hyd_risk["location"]["model_coverage_validated"])
            self.assertEqual(hyd_risk["prediction"]["status"], "OUTSIDE_MODEL_COVERAGE")
            self.assertIsNone(hyd_risk["prediction"]["temperature"])
            self.assertFalse(hyd_risk["location"]["data_provenance"]["wbgt_is_measured"])
            self.assertTrue(hyd_risk["location"]["data_provenance"]["observed_at"])
            self.assertTrue(hyd_risk["location"]["data_provenance"]["retrieved_at"])

            hyd_3d = self.client.get("/api/heat-forecast?state=Telangana&district=Hyderabad").get_json()
            self.assertTrue(hyd_3d["success"], hyd_3d)
            self.assertEqual(hyd_3d["location"]["location_id"], "hyderabad-tg")
            self.assertFalse(hyd_3d["model_coverage"]["ml_model_applied"])
            self.assertEqual(hyd_3d["model_coverage"]["status"], "OUTSIDE_MODEL_COVERAGE")
            self.assertEqual(
                hyd_3d["forecast"][0]["prediction_source"],
                "Open-Meteo Provisional Forecast (ML fallback)",
            )
            self.assertEqual(
                hyd_3d["forecast"][0]["predicted_max_temperature"],
                hyd_3d["forecast"][0]["openmeteo_forecast_max_temperature"],
            )

            # Yamnampet default -> ML runs as expected
            yam_risk = self.client.get("/api/heat-risk").get_json()
            self.assertTrue(yam_risk["success"])
            self.assertEqual(yam_risk["location"]["location_id"], "yamnampet-tg")
            self.assertTrue(yam_risk["prediction"]["model_validated"])
            self.assertIsInstance(yam_risk["prediction"]["temperature"], float)

    def test_3_archival_decay_expiry_observations_and_unresolved_queue(self) -> None:
        now = datetime.now(IST)
        old_published = (now - timedelta(days=30)).isoformat(timespec="seconds")
        expired_until = (now - timedelta(hours=3)).isoformat(timespec="seconds")
        obs_time = (now - timedelta(hours=1)).isoformat(timespec="seconds")

        result = AdapterResult(
            source_id="SRC-OM-FLOOD",
            status="CONNECTED",
            events=[
                NormalizedHazardEvent(
                    source_id="SRC-OM-FLOOD",
                    source_name="Open-Meteo GloFAS River Discharge Monitor",
                    issuing_authority="CWC / Open-Meteo",
                    source_event_id="ev-archival-30d",
                    hazard_type="Flood",
                    title="Old historical flood bulletin",
                    description="30 days old bulletin should classify as HISTORICAL",
                    severity="High",
                    original_severity="High",
                    source_url="https://flood-api.open-meteo.com/v1/flood",
                    published_at=old_published,
                    valid_from=old_published,
                    valid_until=None,
                    latitude=17.385,
                    longitude=78.4867,
                    state="Telangana",
                    district="Hyderabad",
                    location_description="Hyderabad",
                    data_classification="LIVE",
                    verification_status="OPEN_AUTHORITATIVE",
                    raw_reference="https://flood-api.open-meteo.com/v1/flood",
                    geographic_precision="DISTRICT_CENTROID",
                ),
                NormalizedHazardEvent(
                    source_id="SRC-OM-FLOOD",
                    source_name="Open-Meteo GloFAS River Discharge Monitor",
                    issuing_authority="CWC / Open-Meteo",
                    source_event_id="ev-expired-3h",
                    hazard_type="Flood",
                    title="Expired flood advisory",
                    description="Expired window must decay to STALE",
                    severity="Moderate",
                    original_severity="Moderate",
                    source_url="https://flood-api.open-meteo.com/v1/flood",
                    published_at=now.isoformat(timespec="seconds"),
                    valid_from=now.isoformat(timespec="seconds"),
                    valid_until=expired_until,
                    latitude=17.385,
                    longitude=78.4867,
                    state="Telangana",
                    district="Hyderabad",
                    location_description="Hyderabad",
                    data_classification="LIVE",
                    verification_status="OPEN_AUTHORITATIVE",
                    raw_reference="https://flood-api.open-meteo.com/v1/flood",
                    geographic_precision="DISTRICT_CENTROID",
                ),
                NormalizedHazardEvent(
                    source_id="SRC-OM-FLOOD",
                    source_name="Open-Meteo GloFAS River Discharge Monitor",
                    issuing_authority="Test",
                    source_event_id="ev-unattributed-01",
                    hazard_type="Flood",
                    title="Unattributed flood report",
                    description="Missing state/district must queue to unresolved_locations_queue",
                    severity="Low",
                    original_severity="Low",
                    source_url="https://flood-api.open-meteo.com/v1/flood",
                    published_at=now.isoformat(timespec="seconds"),
                    valid_from=now.isoformat(timespec="seconds"),
                    valid_until=None,
                    latitude=None,
                    longitude=None,
                    state=None,
                    district=None,
                    location_description="Unknown basin sector",
                    data_classification="UNVERIFIED",
                    verification_status="UNVERIFIED",
                    raw_reference="https://flood-api.open-meteo.com/v1/flood",
                    geographic_precision="UNATTRIBUTED",
                    geo_verification_status="UNATTRIBUTED",
                ),
            ],
            observations=[
                {
                    "observation_id": "obs-musi-test-01",
                    "source_id": "SRC-OM-FLOOD",
                    "hazard_type": "Flood",
                    "observation_type": "RIVER_DISCHARGE",
                    "canonical_location_id": "musi-hyderabad-tg",
                    "source_location_name": "Musi River Basin near Hyderabad, Telangana",
                    "state": "Telangana",
                    "district": "Hyderabad",
                    "latitude": 17.3616,
                    "longitude": 78.4747,
                    "geographic_precision": "RIVER_GAUGE",
                    "metric_name": "river_discharge",
                    "metric_value": 142.5,
                    "unit": "m3/s",
                    "observed_at": obs_time,
                    "data_classification": "LIVE",
                    "quality_status": "VERIFIED",
                    "methodology_note": "GloFAS ensemble test observation",
                }
            ],
        )

        now_iso = now.isoformat(timespec="seconds")
        run_id = f"RUN-DQ-TEST-{uuid.uuid4().hex[:8].upper()}"
        persist_summary = api.PLATFORM_REPO.persist_ingestion_result(
            run_id,
            now_iso,
            now_iso,
            result,
        )
        self.assertGreaterEqual(persist_summary["inserted"], 2)

        detail = api.PLATFORM_REPO.get_hazard_detail("flood", state="Telangana", district="Hyderabad")
        hist_titles = {e["title"] for e in detail["historical_events"]}
        cur_titles = {e["title"] for e in detail["current_events"]}
        self.assertIn("Old historical flood bulletin", hist_titles)
        self.assertNotIn("Old historical flood bulletin", cur_titles)

        expired_ev = next(e for e in detail["events"] if e["title"] == "Expired flood advisory")
        self.assertEqual(expired_ev["data_classification"], "STALE")

        self.assertTrue(any(o["metric_name"] == "river_discharge" and o["observed_at"] == obs_time for o in detail["observations"]))

        # Unresolved queue RBAC & content check
        resp_hdr = self._login("dq_resp", "RespPass#2026!!")
        admin_hdr = self._login("dq_admin", "AdminPass#2026!!")
        self.assertEqual(self.client.get("/api/unresolved-locations", headers=resp_hdr).status_code, 403)
        uq = self.client.get("/api/unresolved-locations", headers=admin_hdr)
        self.assertEqual(uq.status_code, 200)
        self.assertGreaterEqual(uq.get_json()["count"], 1)

    def test_4_all_9_hazards_models_and_sources_provenance(self) -> None:
        slugs = [
            "heatwave",
            "flood",
            "cyclone",
            "earthquake",
            "landslide",
            "drought",
            "forest-fire",
            "severe-storm",
            "tsunami",
        ]
        for slug in slugs:
            res = self.client.get(f"/api/hazards/{slug}?state=Telangana&district=Hyderabad")
            self.assertEqual(res.status_code, 200, f"Failed for {slug}")
            body = res.get_json()
            self.assertIn("models", body)
            self.assertIn("sources_methodology", body)
            self.assertIn("observations", body)
            self.assertIn("historical_events", body)
            self.assertIn("official_warnings", body)

        flood_models = self.client.get("/api/models/registry?hazard_type=Flood").get_json()["models"]
        self.assertEqual(flood_models[0]["deployment_status"], "MODEL_NOT_READY")

        srcs = self.client.get("/api/sources/registry").get_json()["sources"]
        cred_statuses = {s["source_id"]: s["config_status"] for s in srcs}
        self.assertEqual(cred_statuses.get("SRC-IMD-API"), "NOT_CONFIGURED")
        self.assertEqual(cred_statuses.get("SRC-CWC-WRIS"), "NOT_CONFIGURED")
        self.assertEqual(cred_statuses.get("SRC-FSI-FIRE"), "NOT_CONFIGURED")
        self.assertEqual(cred_statuses.get("SRC-OPENMETEO-WEATHER"), "CONNECTED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
