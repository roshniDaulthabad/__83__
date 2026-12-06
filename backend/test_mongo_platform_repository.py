"""Isolated unit & contract tests for MongoPlatformRepository Phase 1 (no Atlas writes)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
import inspect
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_mongo_plat_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "mongo_plat_unused.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-mongo-plat-2026"

from pymongo.errors import DuplicateKeyError, PyMongoError  # noqa: E402

from evidence_storage import LocalEvidenceStorage  # noqa: E402
from ingestion.models import AdapterResult, NormalizedHazardEvent  # noqa: E402
from mongo_operations_repository import MongoOperationsRepository  # noqa: E402
from mongo_platform_repository import MongoPlatformRepository  # noqa: E402
from operations_repository import ConflictError, ForbiddenError, NotFoundError, TIMEZONE, ValidationError  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402
import test_mongo_operations_repository as base_fake  # noqa: E402


def _ext_match_expr(val, expr):
    for op, target in expr.items():
        if op == "$nin":
            if val in target:
                return False
        elif op == "$lte":
            if val is None or val > target:
                return False
        elif op == "$gte":
            if val is None or val < target:
                return False
        else:
            if not _orig_match_expr(val, {op: target} if op != "$regex" else expr):
                return False
    return True


_orig_match_expr = base_fake._match_expr
base_fake._match_expr = _ext_match_expr


class _ExtUpdateResult(base_fake._UpdateResult):
    def __init__(self, matched_count: int, upserted_id=None) -> None:
        super().__init__(matched_count)
        self.upserted_id = upserted_id


class _ExtCursor(base_fake._InMemoryCursor):
    def skip(self, n: int) -> _ExtCursor:
        self._docs = self._docs[max(0, int(n)):]
        return self

    def limit(self, n: int) -> _ExtCursor:
        self._docs = self._docs[:n]
        return self


class _ExtCollection(base_fake._InMemoryCollection):
    def find(self, filt=None, projection=None, session=None):
        with self._lock:
            matches = [deepcopy(d) for d in self._docs if base_fake._match_doc(d, filt)]
        return _ExtCursor(matches, projection=projection)

    def update_one(self, filt, update, upsert=False, session=None):
        with self._lock:
            for i, d in enumerate(self._docs):
                if base_fake._match_doc(d, filt):
                    cand = deepcopy(d)
                    self._apply_update(cand, update, is_insert=False)
                    self._check_unique(cand, skip_idx=i)
                    self._docs[i] = cand
                    return _ExtUpdateResult(1, None)
            if upsert:
                cand = {k: deepcopy(v) for k, v in filt.items() if not k.startswith("$") and not isinstance(v, dict)}
                self._apply_update(cand, update, is_insert=True)
                self._check_unique(cand)
                self._docs.append(cand)
                return _ExtUpdateResult(0, cand.get("_id", "upserted"))
            return _ExtUpdateResult(0, None)

    def delete_one(self, filt, session=None):
        with self._lock:
            for i, d in enumerate(self._docs):
                if base_fake._match_doc(d, filt):
                    self._docs.pop(i)
                    return

    def aggregate(self, pipeline):
        with self._lock:
            docs = [deepcopy(d) for d in self._docs]
        for stage in pipeline:
            if "$match" in stage:
                docs = [d for d in docs if base_fake._match_doc(d, stage["$match"])]
            elif "$group" in stage:
                spec = stage["$group"]
                group_key = spec["_id"].lstrip("$")
                groups = {}
                for d in docs:
                    gk = d.get(group_key)
                    if gk not in groups:
                        groups[gk] = {"_id": gk}
                    for out_field, agg_expr in spec.items():
                        if out_field == "_id":
                            continue
                        if "$max" in agg_expr:
                            src_field = agg_expr["$max"].lstrip("$")
                            val = d.get(src_field)
                            if val is not None and (out_field not in groups[gk] or val > groups[gk][out_field]):
                                groups[gk][out_field] = val
                docs = list(groups.values())
        return docs


class _ExtDatabase(base_fake._InMemoryDatabase):
    def __getitem__(self, name: str):
        with self._lock:
            if name not in self._colls:
                self._colls[name] = _ExtCollection(name)
            return self._colls[name]


class _ExtAdmin:
    def __init__(self) -> None:
        self.fail_ping = False

    def command(self, name: str):
        if self.fail_ping:
            raise PyMongoError("ping failed")
        return {"ok": 1}


class _ExtMongoClient(base_fake._InMemoryMongoClient):
    def __init__(self) -> None:
        super().__init__()
        self.admin = _ExtAdmin()

    def __getitem__(self, name: str):
        if name not in self._dbs:
            self._dbs[name] = _ExtDatabase()
        return self._dbs[name]


def _make_event(
    *,
    source_id: str = "SRC-USGS",
    source_name: str = "USGS Earthquake",
    hazard_type: str = "Earthquake",
    title: str = "M5.1 Earthquake near Guwahati",
    severity: str = "High",
    dedup_key: str = "usgs-ev-1",
    state: str | None = "Assam",
    district: str | None = "Kamrup",
    lat: float | None = 26.14,
    lon: float | None = 91.73,
    geo_status: str = "VERIFIED",
    published_at: str | None = None,
    valid_until: str | None = None,
) -> NormalizedHazardEvent:
    now_iso = datetime.now(TIMEZONE).isoformat(timespec="seconds")
    return NormalizedHazardEvent(
        hazard_type=hazard_type,
        title=title,
        description="Automated seismic bulletin",
        severity=severity,
        original_severity="M5.1",
        issuing_authority="USGS",
        source_id=source_id,
        source_name=source_name,
        source_url="https://earthquake.usgs.gov",
        source_event_id=dedup_key,
        published_at=published_at or now_iso,
        valid_from=now_iso,
        valid_until=valid_until,
        latitude=lat,
        longitude=lon,
        state=state,
        district=district,
        location_description="Guwahati, Assam",
        data_classification="LIVE",
        verification_status="OFFICIAL_SOURCE",
        raw_reference="https://earthquake.usgs.gov/ev1",
        geo_verification_status=geo_status,
    )


class TestMongoPlatformRepositoryPhase1(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _ExtMongoClient()
        self.ops = MongoOperationsRepository(db_name="kavach_plat_test", mongo_client=self.client)
        self.ev_dir = Path(_TEST_TMP_DIR) / self._testMethodName
        self.repo = MongoPlatformRepository(
            self.ops,
            evidence_dir=self.ev_dir,
            evidence_storage=LocalEvidenceStorage(self.ev_dir),
        )
        self._seed_sources_and_regions()

    def _seed_sources_and_regions(self) -> None:
        now = datetime.now(TIMEZONE).isoformat(timespec="seconds")
        self.repo.db["source_registry"].insert_one(
            {
                "_id": "SRC-USGS",
                "source_id": "SRC-USGS",
                "source_name": "USGS Earthquake",
                "authority": "USGS",
                "source_url": "https://earthquake.usgs.gov",
                "hazard_categories": "Earthquake,Tsunami",
                "enabled": 1,
                "config_status": "CONNECTED",
                "freshness_threshold_minutes": 60,
                "retrieval_frequency_minutes": 15,
                "last_success_at": now,
                "last_error_at": None,
                "latest_event_at": now,
                "records_ingested": 0,
                "retry_count": 0,
                "next_run_at": None,
            }
        )
        self.repo.db["source_registry"].insert_one(
            {
                "_id": "SRC-GDACS",
                "source_id": "SRC-GDACS",
                "source_name": "GDACS Global",
                "authority": "GDACS",
                "source_url": "https://www.gdacs.org",
                "hazard_categories": "Earthquake,Flood,Cyclone",
                "enabled": 1,
                "config_status": "CONNECTED",
                "freshness_threshold_minutes": 60,
                "retrieval_frequency_minutes": 30,
                "last_success_at": now,
                "last_error_at": None,
                "latest_event_at": now,
                "records_ingested": 0,
                "retry_count": 0,
                "next_run_at": None,
            }
        )
        self.repo.db["geographic_regions"].insert_one(
            {"_id": "REG-AS", "region_id": "REG-AS", "level": "STATE", "state": "Assam", "name": "Assam"}
        )

    def test_1_phase1_signature_parity(self) -> None:
        phase1_methods = (
            "list_regions", "list_sources", "list_ingestion_runs", "persist_ingestion_result",
            "refresh_staleness_and_expiry", "list_hazard_events", "get_hazard_event",
            "get_geographic_summary", "list_hazard_observations", "list_unresolved_locations",
            "get_geography_hierarchy", "resolve_hazard_type", "acquire_scheduler_lock",
            "release_scheduler_lock", "get_scheduler_lock", "update_source_config",
            "update_source_schedule_state", "get_live_stream_state", "get_system_health",
        )
        self.assertEqual(len(phase1_methods), 19)
        for name in phase1_methods:
            sq_sig = inspect.signature(getattr(PlatformRepository, name))
            mg_sig = inspect.signature(getattr(MongoPlatformRepository, name))
            self.assertEqual(str(mg_sig), str(sq_sig), f"Signature mismatch on {name}")

    def test_2_geography_and_hazard_type_resolution(self) -> None:
        regions = self.repo.list_regions(level="state", state="assam")
        self.assertEqual(len(regions), 1)
        self.assertNotIn("_id", regions[0])
        hier = self.repo.get_geography_hierarchy()
        self.assertIn("states", hier)
        self.assertEqual(self.repo.resolve_hazard_type("heatwave"), ("heatwave", "Heatwave"))
        with self.assertRaises(NotFoundError):
            self.repo.resolve_hazard_type("unknown-hazard")

    def test_3_ingestion_persistence_dedup_correlation_and_rollback(self) -> None:
        now = datetime.now(TIMEZONE).isoformat(timespec="seconds")
        ev1 = _make_event(dedup_key="k1")
        ev_unres = _make_event(
            dedup_key="k-unres",
            state=None,
            district=None,
            lat=None,
            lon=None,
            geo_status="COORDINATES_MISSING",
        )
        res = AdapterResult(
            source_id="SRC-USGS",
            status="CONNECTED",
            events=[ev1, ev_unres],
            observations=[
                {
                    "observation_id": "OBS-1",
                    "hazard_type": "Earthquake",
                    "observation_type": "SEISMIC",
                    "source_location_name": "Guwahati",
                    "state": "Assam",
                    "district": "Kamrup",
                    "metric_name": "magnitude",
                    "metric_value": 5.1,
                    "unit": "Mw",
                    "observed_at": now,
                }
            ],
            weather_observations=[
                {
                    "weather_obs_id": "WOBS-1",
                    "location_id": "yamnampet-tg",
                    "location_name": "Yamnampet",
                    "state": "Telangana",
                    "district": "Medchal",
                    "latitude": 17.4,
                    "longitude": 78.6,
                    "observed_date": "2026-12-05",
                    "temperature_2m_max": 32.0,
                    "temperature_2m_min": 20.0,
                    "temperature_2m_mean": 26.0,
                    "relative_humidity_2m_mean": 55.0,
                    "wind_speed_10m_max": 12.0,
                    "shortwave_radiation_sum": 18.0,
                    "api_endpoint": "https://archive-api.open-meteo.com",
                }
            ],
            latest_event_at=now,
        )
        counts = self.repo.persist_ingestion_result("RUN-1", now, now, res)
        self.assertEqual(counts["inserted"], 4)  # 2 events + 1 obs + 1 weather obs
        self.assertEqual(counts["alerts_created"], 2)
        self.assertEqual(len(self.repo.list_ingestion_runs(source_id="SRC-USGS")), 1)
        self.assertEqual(len(self.repo.list_unresolved_locations()), 1)
        self.assertEqual(self.repo.list_unresolved_locations()[0]["id"], 1)
        self.assertEqual(len(self.repo.list_hazard_observations(hazard_type="earthquake", state="Assam")), 1)

        # Duplicate dedup_key & weather_obs_id -> counted as duplicates; updated title -> updated
        res_dup = AdapterResult(
            source_id="SRC-USGS",
            status="CONNECTED",
            events=[_make_event(dedup_key="k1"), _make_event(dedup_key="k-unres", title="Updated Title", state=None, district=None, lat=None, lon=None, geo_status="COORDINATES_MISSING")],
            weather_observations=res.weather_observations,
            latest_event_at=now,
        )
        counts2 = self.repo.persist_ingestion_result("RUN-2", now, now, res_dup)
        self.assertEqual(counts2["duplicates"], 2)  # k1 + WOBS-1
        self.assertEqual(counts2["updated"], 1)

        # Cross-source correlation from GDACS
        ev_gdacs = _make_event(source_id="SRC-GDACS", source_name="GDACS Global", dedup_key="gdacs-1")
        self.repo.persist_ingestion_result("RUN-3", now, now, AdapterResult(source_id="SRC-GDACS", status="CONNECTED", events=[ev_gdacs]))
        listed = self.repo.list_hazard_events(hazard_type="Earthquake", inside_india_only=True, page=1, page_size=10)
        self.assertEqual(listed["total"], 3)
        gdacs_ev = [e for e in listed["events"] if e["source_id"] == "SRC-GDACS"][0]
        detail = self.repo.get_hazard_event(gdacs_ev["event_id"])
        self.assertGreaterEqual(len(detail["correlated_events"]), 1)

        # Rollback when ingestion_runs.insert_one fails
        runs_coll = self.repo.db["ingestion_runs"]
        orig_insert = runs_coll.insert_one
        runs_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("run insert failed"))
        try:
            with self.assertRaises(RuntimeError):
                self.repo.persist_ingestion_result(
                    "RUN-FAIL", now, now,
                    AdapterResult(source_id="SRC-USGS", status="CONNECTED", events=[_make_event(dedup_key="k-rollback")]),
                )
        finally:
            runs_coll.insert_one = orig_insert
        self.assertIsNone(self.repo.db["hazard_events"].find_one({"dedup_key": "k-rollback"}))

    def test_4_staleness_expiry_and_list_sources(self) -> None:
        old_ts = (datetime.now(TIMEZONE) - timedelta(hours=3)).isoformat(timespec="seconds")
        past_exp = (datetime.now(TIMEZONE) - timedelta(minutes=10)).isoformat(timespec="seconds")
        self.repo.db["source_registry"].update_one({"source_id": "SRC-USGS"}, {"$set": {"last_success_at": old_ts}})
        self.repo.db["hazard_events"].insert_one(
            {
                "_id": "EVT-EXP", "event_id": "EVT-EXP", "source_id": "SRC-GDACS",
                "hazard_type": "Flood", "severity": "High", "data_classification": "LIVE",
                "valid_until": past_exp, "published_at": old_ts, "ingested_at": old_ts,
            }
        )
        self.repo.db["alerts"].insert_one(
            {
                "_id": "ALT-EXP", "alert_id": "ALT-EXP", "event_id": "EVT-EXP",
                "is_demo": 0, "alert_status": "New", "officer_review_status": "Pending Review",
                "valid_until": past_exp, "updated_at": old_ts,
            }
        )
        sources = self.repo.list_sources()
        usgs = [s for s in sources if s["source_id"] == "SRC-USGS"][0]
        self.assertEqual(usgs["config_status"], "STALE")
        self.assertEqual(self.repo.db["hazard_events"].find_one({"event_id": "EVT-EXP"})["data_classification"], "STALE")
        self.assertEqual(self.repo.db["alerts"].find_one({"alert_id": "ALT-EXP"})["alert_status"], "Expired")

    def test_5_scheduler_locks_races_expiry_and_ownership(self) -> None:
        barrier = threading.Barrier(2)

        def _race(owner: str) -> bool:
            barrier.wait(timeout=5)
            return self.repo.acquire_scheduler_lock("primary_lock", owner, lease_seconds=60)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [f.result() for f in [pool.submit(_race, "W1"), pool.submit(_race, "W2")]]
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 1)

        winner = "W1" if results[0] else "W2"
        loser = "W2" if winner == "W1" else "W1"
        self.assertTrue(self.repo.acquire_scheduler_lock("primary_lock", winner, lease_seconds=60))
        self.repo.release_scheduler_lock("primary_lock", loser)  # Non-owner cannot release
        self.assertIsNotNone(self.repo.get_scheduler_lock("primary_lock"))

        # Expired lock can be taken over by loser
        past = (datetime.now(TIMEZONE) - timedelta(seconds=5)).isoformat(timespec="seconds")
        self.repo.db["scheduler_locks"].update_one({"_id": "primary_lock"}, {"$set": {"expires_at": past}})
        self.assertTrue(self.repo.acquire_scheduler_lock("primary_lock", loser, lease_seconds=60))
        self.repo.release_scheduler_lock("primary_lock", loser)
        self.assertIsNone(self.repo.get_scheduler_lock("primary_lock"))

    def test_6_source_config_summary_live_stream_and_health(self) -> None:
        with self.assertRaises(ValidationError):
            self.repo.update_source_config("SRC-USGS")
        with self.assertRaises(ValidationError):
            self.repo.update_source_config("SRC-USGS", interval_minutes=9999)
        with self.assertRaises(NotFoundError):
            self.repo.update_source_config("SRC-MISSING", enabled=False)

        upd = self.repo.update_source_config("SRC-USGS", enabled=False, interval_minutes=45)
        self.assertEqual(upd["enabled"], 0)
        self.assertEqual(upd["retrieval_frequency_minutes"], 45)
        self.repo.update_source_schedule_state("SRC-USGS", 2, "2026-12-06T19:00:00+05:30")
        self.assertEqual(self.repo.db["source_registry"].find_one({"source_id": "SRC-USGS"})["retry_count"], 2)

        s1 = self.repo.get_live_stream_state()
        self.repo.db["alerts"].insert_one({"_id": "A1", "alert_id": "A1", "is_demo": 0, "officer_review_status": "Pending Review", "updated_at": "2026-12-06T18:50:00+05:30"})
        s2 = self.repo.get_live_stream_state()
        self.assertNotEqual(s1["change_token"], s2["change_token"])

        summary = self.repo.get_geographic_summary()
        self.assertEqual(summary["alert_counts"]["pending_officer_reviews"], 1)

        health = self.repo.get_system_health()
        self.assertEqual(health["mongodb"]["status"], "HEALTHY")
        self.assertEqual(health["sqlite"]["status"], "INACTIVE")
        self.client.admin.fail_ping = True
        self.assertEqual(self.repo.get_system_health()["mongodb"]["status"], "UNAVAILABLE")

    def test_7_phase2_signature_parity_39_methods(self) -> None:
        phase2_methods = (
            "convert_alert_to_incident", "list_resources", "create_resource",
            "deploy_or_update_resource", "get_resource_history", "list_tasks_for_user",
            "create_task", "update_task_status", "get_task_history",
            "list_field_reports_for_user", "create_field_report", "verify_field_report",
            "save_evidence_file", "get_evidence_for_user", "list_notifications_for_user",
            "mark_notification_read", "get_notification_preferences",
            "update_notification_preferences", "dispatch_notification_to_user",
            "list_notification_deliveries",
        )
        self.assertEqual(len(phase2_methods), 20)
        for name in phase2_methods:
            sq_sig = inspect.signature(getattr(PlatformRepository, name))
            mg_sig = inspect.signature(getattr(MongoPlatformRepository, name))
            self.assertEqual(str(mg_sig), str(sq_sig), f"Signature mismatch on {name}")

    def test_8_convert_alert_and_resources_workflows(self) -> None:
        dmo = self.ops.create_user(
            "P2 DMO", "p2dmo", "p2dmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        resp = self.ops.create_user("P2 Resp", "p2resp", "p2resp@kavach.in", "StrongPass123!")
        now = datetime.now(TIMEZONE).isoformat(timespec="seconds")
        self.repo.db["alerts"].insert_one(
            {
                "_id": "ALT-P2-1", "alert_id": "ALT-P2-1", "hazard_category": "Flood",
                "title": "Flood Warning", "description": "River rising", "affected_location": "Guwahati, Assam",
                "severity": "High", "source": "CWC", "is_demo": 0, "is_expired": 0,
                "data_classification": "LIVE", "created_at": now, "alert_status": "Approved",
                "officer_review_status": "Approved", "operational_response_active": 0,
                "state": "Assam", "district": "Kamrup", "updated_at": now,
            }
        )
        self.repo.db["alerts"].insert_one(
            {
                "_id": "ALT-P2-REJ", "alert_id": "ALT-P2-REJ", "hazard_category": "Flood",
                "title": "Rejected Alert", "description": "False alarm", "affected_location": "Assam",
                "severity": "Low", "source": "CWC", "is_demo": 0, "is_expired": 0,
                "data_classification": "LIVE", "created_at": now, "alert_status": "Resolved",
                "officer_review_status": "Rejected", "operational_response_active": 0, "updated_at": now,
            }
        )
        with self.assertRaises(ForbiddenError):
            self.repo.convert_alert_to_incident("ALT-P2-1", resp)
        with self.assertRaises(ConflictError):
            self.repo.convert_alert_to_incident("ALT-P2-REJ", dmo)

        inc = self.repo.convert_alert_to_incident("ALT-P2-1", dmo, assigned_department="Health")
        self.assertEqual(inc["linked_alert_id"], "ALT-P2-1")

        # Resource creation + contact RBAC + deployment + rollback
        with self.assertRaises(ForbiddenError):
            self.repo.create_resource({"resource_type": "Ambulance", "resource_name": "Amb 1", "organization": "EMRI", "state": "Assam", "location": "Guwahati"}, resp)

        res = self.repo.create_resource(
            {"resource_type": "Ambulance", "resource_name": "Amb 108", "organization": "EMRI", "state": "Assam", "district": "Kamrup", "location": "Guwahati", "contact_info": "+91-99999"},
            dmo,
        )
        self.assertEqual(self.repo.list_resources(dmo)[0]["contact_info"], "+91-99999")
        self.assertIn("Restricted", self.repo.list_resources(resp)[0]["contact_info"])

        with self.assertRaises(NotFoundError):
            self.repo.deploy_or_update_resource(res["resource_id"], "deploy", dmo, "Bad inc", incident_id="INC-MISSING")

        deployed = self.repo.deploy_or_update_resource(
            res["resource_id"], "deploy", dmo, "Deploying to Guwahati", incident_id=inc["incident_id"]
        )
        self.assertEqual(deployed["availability_status"], "DEPLOYED")
        self.assertEqual(len(self.repo.get_resource_history(res["resource_id"])), 2)

        # Rollback when resource_assignments.insert_one fails during return
        ra_coll = self.repo.db["resource_assignments"]
        orig_ra_insert = ra_coll.insert_one
        ra_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("ra fail"))
        try:
            with self.assertRaises(RuntimeError):
                self.repo.deploy_or_update_resource(res["resource_id"], "return", dmo, "Should rollback")
        finally:
            ra_coll.insert_one = orig_ra_insert
        self.assertEqual(self.repo.db["resources"].find_one({"resource_id": res["resource_id"]})["availability_status"], "DEPLOYED")

    def test_9_tasks_workflows_and_rollback(self) -> None:
        dmo = self.ops.create_user("T DMO", "tdmo", "tdmo@kavach.in", "StrongPass123!", role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True)
        dept = self.ops.create_user("T Dept", "tdept", "tdept@kavach.in", "StrongPass123!", role="DEPARTMENT_OFFICER", department="Health", allow_privileged=True)
        resp = self.ops.create_user("T Resp", "tresp", "tresp@kavach.in", "StrongPass123!")
        other = self.ops.create_user("T Other", "tother", "tother@kavach.in", "StrongPass123!")
        inc = self.ops.create_incident("Flood", "Task Inc", "Guwahati", "Flooding", "High", dmo, state="Assam", district="Kamrup")

        with self.assertRaises(NotFoundError):
            self.repo.create_task({"incident_id": "INC-NOPE", "department": "Health", "title": "Bad", "description": "Bad desc"}, dmo)

        task = self.repo.create_task(
            {"incident_id": inc["incident_id"], "department": "Health", "assigned_user_id": resp["user_id"], "title": "Deploy Medical Camp", "description": "Set up camp at school"},
            dmo,
        )
        self.assertEqual(len(self.repo.list_tasks_for_user(dept, state="Assam")), 1)
        self.assertEqual(len(self.repo.list_tasks_for_user(other)), 0)

        with self.assertRaises(ConflictError):
            self.repo.update_task_status(task["task_id"], "PENDING", "No change", resp)
        with self.assertRaises(ForbiddenError):
            self.repo.update_task_status(task["task_id"], "CANCELLED", "Resp cannot cancel", resp)

        updated = self.repo.update_task_status(task["task_id"], "IN_PROGRESS", "Team en route", resp)
        self.assertEqual(updated["status"], "IN_PROGRESS")
        self.assertEqual(len(self.repo.get_task_history(task["task_id"], dept)), 2)

        # Rollback when task_history.insert_one fails
        th_coll = self.repo.db["task_history"]
        orig_th_insert = th_coll.insert_one
        th_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("th fail"))
        try:
            with self.assertRaises(RuntimeError):
                self.repo.update_task_status(task["task_id"], "COMPLETED", "Should rollback", resp)
        finally:
            th_coll.insert_one = orig_th_insert
        self.assertEqual(self.repo.db["response_tasks"].find_one({"task_id": task["task_id"]})["status"], "IN_PROGRESS")

    def test_10_field_reports_and_evidence_cleanup(self) -> None:
        dmo = self.ops.create_user("F DMO", "fdmo", "fdmo@kavach.in", "StrongPass123!", role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True)
        resp = self.ops.create_user("F Resp", "fresp", "fresp@kavach.in", "StrongPass123!")
        other = self.ops.create_user("F Other", "fother", "fother@kavach.in", "StrongPass123!")
        inc = self.ops.create_incident("Flood", "Report Inc", "Guwahati", "Flooding", "High", dmo, assigned_user_id=resp["user_id"], state="Assam")

        rep = self.repo.create_field_report(
            {"incident_id": inc["incident_id"], "summary": "Road submerged", "observations": "Water level 1.2m above road"},
            resp,
        )
        self.assertEqual(len(self.repo.list_field_reports_for_user(resp)), 1)
        self.assertEqual(len(self.repo.list_field_reports_for_user(other)), 0)

        with self.assertRaises(ForbiddenError):
            self.repo.verify_field_report(rep["report_id"], "VERIFIED", "Resp cannot verify", resp)
        ver = self.repo.verify_field_report(rep["report_id"], "VERIFIED", "Confirmed via control room", dmo)
        self.assertEqual(ver["verification_status"], "VERIFIED")

        # Save valid evidence
        ev = self.repo.save_evidence_file(rep["report_id"], "note.txt", "text/plain", b"Field observation OK", resp)
        meta, obj = self.repo.get_evidence_for_user(ev["evidence_id"], dmo)
        self.assertEqual(meta["evidence_id"], ev["evidence_id"])
        self.assertTrue(obj.local_path.is_file())
        with self.assertRaises(ForbiddenError):
            self.repo.get_evidence_for_user(ev["evidence_id"], other)

        # Simulate metadata insert failure on new upload -> new blob cleaned up, existing blob untouched!
        ev_coll = self.repo.db["evidence_metadata"]
        orig_ev_insert = ev_coll.insert_one
        ev_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("ev meta fail"))
        files_before = set(p.name for p in self.ev_dir.iterdir())
        try:
            with self.assertRaises(RuntimeError):
                self.repo.save_evidence_file(rep["report_id"], "fail.txt", "text/plain", b"Should be cleaned up", resp)
        finally:
            ev_coll.insert_one = orig_ev_insert
        files_after = set(p.name for p in self.ev_dir.iterdir())
        self.assertEqual(files_before, files_after)
        self.assertTrue(obj.local_path.is_file())

    def test_11_notifications_preferences_and_smtp_outside_tx(self) -> None:
        dmo = self.ops.create_user("N DMO", "ndmo", "ndmo@kavach.in", "StrongPass123!", role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True)
        resp = self.ops.create_user("N Resp", "nresp", "nresp@kavach.in", "StrongPass123!")

        prefs = self.repo.get_notification_preferences(resp["user_id"])
        self.assertTrue(prefs["in_app_enabled"])
        self.assertFalse(prefs["email_enabled"])

        upd_prefs = self.repo.update_notification_preferences(resp["user_id"], {"in_app_enabled": True, "email_enabled": True})
        self.assertTrue(upd_prefs["email_enabled"])

        # Simulate TransientTransactionError on notification_deliveries insert:
        # SMTP must be called ONLY ONCE (outside the retryable transaction callback!)
        dlv_coll = self.repo.db["notification_deliveries"]
        orig_dlv_insert = dlv_coll.insert_one
        attempts = {"n": 0}

        class _TransientErr(PyMongoError):
            def has_error_label(self, label: str) -> bool:
                return label == "TransientTransactionError"

        def _flaky_dlv_insert(doc, session=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise _TransientErr("WriteConflict")
            return orig_dlv_insert(doc, session=session)

        dlv_coll.insert_one = _flaky_dlv_insert
        try:
            with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send") as mock_smtp:
                from notification_providers import DeliveryOutcome
                mock_smtp.return_value = DeliveryOutcome(channel="EMAIL", status="DELIVERED", attempts=1, provider_response="250 OK")
                dispatched = self.repo.dispatch_notification_to_user(
                    "Evacuation Order", "Move to relief shelter", resp, channels=["IN_APP", "EMAIL"]
                )
            self.assertEqual(mock_smtp.call_count, 1)
        finally:
            dlv_coll.insert_one = orig_dlv_insert

        self.assertEqual(len(dispatched["deliveries"]), 2)
        self.assertEqual(len(self.repo.list_notification_deliveries(resp)), 2)

        inbox = self.repo.list_notifications_for_user(resp, unread_only=True)
        self.assertEqual(inbox["unread_count"], 1)
        self.repo.mark_notification_read(inbox["notifications"][0]["notification_id"], resp)
        self.assertEqual(self.repo.list_notifications_for_user(resp, unread_only=True)["unread_count"], 0)
        other_resp = self.ops.create_user("N Other", "nother", "nother@kavach.in", "StrongPass123!")
        with self.assertRaises(ForbiddenError):
            self.repo.mark_notification_read(inbox["notifications"][0]["notification_id"], other_resp)

    def test_12_phase3_signature_parity_all_55_methods(self) -> None:
        sq_pub = {
            m for m in dir(PlatformRepository)
            if not m.startswith("_") and callable(getattr(PlatformRepository, m))
        }
        mg_pub = {
            m for m in dir(MongoPlatformRepository)
            if not m.startswith("_") and callable(getattr(MongoPlatformRepository, m))
        }
        self.assertEqual(len(sq_pub), 55)
        self.assertEqual(sq_pub - mg_pub, set())
        for name in sorted(sq_pub):
            sq_sig = inspect.signature(getattr(PlatformRepository, name))
            mg_sig = inspect.signature(getattr(MongoPlatformRepository, name))
            self.assertEqual(str(mg_sig), str(sq_sig), f"Signature mismatch on {name}")

    def test_13_hazards_overview_detail_locations_and_models(self) -> None:
        self.repo.db["location_registry"].insert_one(
            {
                "_id": "yamnampet-tg", "location_id": "yamnampet-tg",
                "location_type": "WEATHER_STATION", "canonical_name": "Yamnampet AWS",
                "state": "Telangana", "district": "Medchal-Malkajgiri",
                "latitude": 17.45, "longitude": 78.65,
            }
        )
        self.repo.db["model_registry"].insert_one(
            {
                "_id": "MDL-HW-3D", "model_id": "MDL-HW-3D", "hazard_type": "Heatwave",
                "deployment_status": "DEPLOYED_LOCAL_ONLY",
                "validated_location_ids": '["yamnampet-tg"]',
                "evaluation_metrics_json": '{"mae": 1.1}',
            }
        )

        overview = self.repo.get_hazards_overview(state="Telangana")
        self.assertEqual(overview["scope"]["level"], "STATE")
        self.assertEqual(len(overview["hazards"]), 9)
        self.assertIn("readiness_breakdown", overview)

        detail = self.repo.get_hazard_detail("heatwave", state="Telangana")
        self.assertEqual(detail["hazard"]["hazard_type"], "Heatwave")
        self.assertEqual(len(detail["models"]), 1)
        self.assertEqual(detail["models"][0]["evaluation_metrics"]["mae"], 1.1)

        locs = self.repo.list_locations(state="Telangana", district="Hyderabad", include_nearby=True)
        self.assertGreaterEqual(len(locs), 1)
        self.assertTrue(self.repo.is_model_validated_for_location("MDL-HW-3D", "yamnampet-tg"))
        self.assertFalse(self.repo.is_model_validated_for_location("MDL-HW-3D", "other-loc"))
        self.assertFalse(self.repo.is_model_validated_for_location("MDL-HW-3D", None))

    def test_14_historical_archive_weather_and_pilot_dataset(self) -> None:
        self.repo.db["location_registry"].insert_one(
            {
                "_id": "yamnampet-tg", "location_id": "yamnampet-tg",
                "location_type": "WEATHER_STATION", "canonical_name": "Yamnampet",
                "state": "Telangana", "district": "Medchal", "latitude": 17.45, "longitude": 78.65,
            }
        )
        self.assertEqual(len(self.repo.list_weather_archival_locations()), 1)

        # Seed 15 days of weather observations for build_heatwave_pilot_dataset_from_archive
        base_dt = datetime(2026, 11, 1, tzinfo=TIMEZONE)
        for i in range(15):
            d_str = (base_dt + timedelta(days=i)).strftime("%Y-%m-%d")
            self.repo.db["historical_weather_observations"].insert_one(
                {
                    "_id": f"W-{i}", "weather_obs_id": f"W-{i}",
                    "source_id": "SRC-OPENMETEO-WEATHER", "location_id": "yamnampet-tg",
                    "location_name": "Yamnampet", "state": "Telangana", "district": "Medchal",
                    "latitude": 17.45, "longitude": 78.65, "observed_date": d_str,
                    "temperature_2m_max": 33.0 + (i % 3), "temperature_2m_min": 21.0,
                    "temperature_2m_mean": 27.0, "relative_humidity_2m_mean": 55.0,
                    "wind_speed_10m_max": 12.0, "shortwave_radiation_sum": 18.0,
                    "precipitation_sum": 0.0,
                }
            )
        latest = self.repo.get_latest_weather_dates()
        self.assertEqual(latest["yamnampet-tg"], "2026-11-15")
        pilot = self.repo.build_heatwave_pilot_dataset_from_archive("yamnampet-tg", limit_days=15)
        self.assertEqual(pilot["source_rows"], 15)
        self.assertGreaterEqual(pilot["feature_rows"], 1)

        raw_recs = [
            {
                "hazard_type": "Flood",
                "source_id": "SRC-CWC",
                "source_record_id": "REC-1",
                "state": "Assam",
                "district": "Kamrup",
                "latitude": 26.14,
                "longitude": 91.73,
                "observed_at": "2026-07-15T10:00:00+05:30",
                "measurements": {"river_discharge_m3s": 4250.5, "river_stage_m": 49.8},
            },
            {
                "hazard_type": "Flood",
                "source_id": "SRC-CWC",
                "source_record_id": "REC-BAD",
                "state": "Assam",
                "district": "Kamrup",
                "latitude": 26.14,
                "longitude": 91.73,
                "observed_at": "2026-07-15T10:00:00+05:30",
                "measurements": {},
            },
        ]
        arch = self.repo.register_and_archive_historical_dataset(
            "Assam Floods", "Flood", "v1", "CWC Gauge", "Assam", raw_recs, source_id="SRC-CWC"
        )
        self.assertEqual(arch["inserted"], 1)
        self.assertEqual(arch["rejected_count"], 1)
        self.assertEqual(arch["duplicates"], 0)
        # Re-archiving same records counts as duplicate
        arch2 = self.repo.register_and_archive_historical_dataset(
            "Assam Floods", "Flood", "v1", "CWC Gauge", "Assam", raw_recs, source_id="SRC-CWC"
        )
        self.assertEqual(arch2["inserted"], 0)
        self.assertEqual(arch2["duplicates"], 1)
        self.assertEqual(len(self.repo.list_historical_dataset_versions("Flood")), 1)
        self.assertEqual(len(self.repo.list_historical_hazard_records("flood", state="Assam")), 1)

        # Rollback on historical_hazard_records failure
        hr_coll = self.repo.db["historical_hazard_records"]
        orig_upd = hr_coll.update_one
        hr_coll.update_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("archive fail"))
        try:
            with self.assertRaises(RuntimeError):
                self.repo.register_and_archive_historical_dataset(
                    "Rollback DS", "Flood", "v99", "CWC", "Assam", raw_recs
                )
        finally:
            hr_coll.update_one = orig_upd
        self.assertEqual(len(self.repo.list_historical_dataset_versions("Flood")), 1)

    def test_15_authority_actions_concurrency_and_history(self) -> None:
        dmo = self.ops.create_user(
            "A DMO", "admo", "admo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        dept = self.ops.create_user(
            "A Dept", "adept", "adept@kavach.in", "StrongPass123!",
            role="DEPARTMENT_OFFICER", department="Health", allow_privileged=True,
        )
        resp = self.ops.create_user("A Resp", "aresp", "aresp@kavach.in", "StrongPass123!")

        with self.assertRaises(ForbiddenError):
            self.repo.create_authority_action(
                {"hazard_type": "heatwave", "action_title": "Bad", "purpose": "Bad purpose", "responsible_department": "Health"},
                resp,
            )
        with self.assertRaises(NotFoundError):
            self.repo.create_authority_action(
                {"hazard_type": "heatwave", "action_title": "Bad Officer", "purpose": "Purpose", "responsible_department": "Health", "assigned_officer_user_id": "USR-NOPE"},
                dmo,
            )

        act = self.repo.create_authority_action(
            {
                "hazard_type": "heatwave",
                "action_title": "Open Cooling Shelters",
                "purpose": "Reduce afternoon heatstroke morbidity",
                "responsible_department": "Health",
                "state": "Telangana",
                "assigned_officer_user_id": dept["user_id"],
            },
            dmo,
        )
        self.assertEqual(act["verification_badge"], "Administrator Recorded")
        self.assertEqual(len(self.repo.list_authority_actions(hazard_type="heatwave", state="Telangana")), 1)

        # Department officer can update remarks/status, but cannot mark Verified
        with self.assertRaises(ForbiddenError):
            self.repo.update_authority_action(act["action_id"], {"implementation_status": "Verified", "supporting_evidence": "Doc 1"}, dept)

        upd = self.repo.update_authority_action(
            act["action_id"],
            {"implementation_status": "In Progress", "progress_remarks": "12 shelters opened"},
            dept,
        )
        self.assertEqual(upd["implementation_status"], "In Progress")

        # Stale/concurrent update on authority_actions raises ConflictError
        aa_coll = self.repo.db["authority_actions"]
        orig_fau = aa_coll.find_one_and_update
        aa_coll.find_one_and_update = lambda *a, **kw: None
        try:
            with self.assertRaises(ConflictError):
                self.repo.update_authority_action(act["action_id"], {"progress_remarks": "Stale"}, dmo)
        finally:
            aa_coll.find_one_and_update = orig_fau

        hist = self.repo.get_authority_action_history(act["action_id"])
        self.assertEqual(len(hist), 2)
        with self.assertRaises(NotFoundError):
            self.repo.get_authority_action_history("ACT-MISSING")

    def test_16_hardening_dataset_concurrency_and_index_consistency(self) -> None:
        from mongo_migration import TABLE_COLLECTION_SPECS

        # 7 & 8. Index definitions match TABLE_COLLECTION_SPECS and _ensure_indexes() is idempotent
        self.repo._ensure_indexes()
        self.repo._ensure_indexes()
        hr_indexes = self.repo.db["historical_hazard_records"].indexes
        aa_hist_indexes = self.repo.db["authority_action_history"].indexes
        self.assertIn(((("dedup_key", 1),), True), hr_indexes)
        self.assertEqual(len(hr_indexes), 2)
        self.assertEqual(
            TABLE_COLLECTION_SPECS["historical_hazard_records"].get("unique_indexes"),
            [[("dedup_key", 1)]],
        )
        self.assertIn(((("id", 1),), False), aa_hist_indexes)
        self.assertEqual(len(aa_hist_indexes), 2)
        self.assertIn([("id", 1)], TABLE_COLLECTION_SPECS["authority_action_history"]["indexes"])

        def _make_flood_rec(rec_id: str) -> dict:
            return {
                "hazard_type": "Flood",
                "source_id": "SRC-CWC",
                "source_record_id": rec_id,
                "state": "Assam",
                "district": "Kamrup",
                "latitude": 26.14,
                "longitude": 91.73,
                "observed_at": "2026-07-16T10:00:00+05:30",
                "measurements": {"river_discharge_m3s": 4100.0},
            }

        # 6. Dataset-version upsert uses _id filter
        ds_coll = self.repo.db["historical_dataset_versions"]
        seen_filters: list[dict] = []
        orig_ds_upd = ds_coll.update_one

        def _spy_ds_upd(filt, update, upsert=False, session=None):
            seen_filters.append(dict(filt))
            return orig_ds_upd(filt, update, upsert=upsert, session=session)

        ds_coll.update_one = _spy_ds_upd
        try:
            res0 = self.repo.register_and_archive_historical_dataset(
                "Spy Floods", "Flood", "v1", "CWC Gauge", "Assam", [_make_flood_rec("SPY-1")]
            )
        finally:
            ds_coll.update_one = orig_ds_upd
        self.assertEqual(seen_filters, [{"_id": res0["dataset_version_id"]}])

        # 1. Concurrent registration of the same dataset version (including simulated first-time DuplicateKeyError)
        ds_coll_calls = 0

        def _flaky_once_ds_upd(filt, update, upsert=False, session=None):
            nonlocal ds_coll_calls
            ds_coll_calls += 1
            if ds_coll_calls == 1:
                raise DuplicateKeyError(
                    "E11000 duplicate key error collection: historical_dataset_versions index: _id_",
                    11000,
                    {"keyPattern": {"_id": 1}, "keyValue": {"_id": filt["_id"]}},
                )
            return orig_ds_upd(filt, update, upsert=upsert, session=session)

        ds_coll.update_one = _flaky_once_ds_upd
        try:
            res_ds_retry = self.repo.register_and_archive_historical_dataset(
                "Concurrent DS", "Flood", "v1", "CWC Gauge", "Assam", [_make_flood_rec("CONC-DS-1")]
            )
        finally:
            ds_coll.update_one = orig_ds_upd
        self.assertEqual(res_ds_retry["inserted"], 1)
        self.assertEqual(ds_coll_calls, 2)

        def _reg_same(i: int) -> dict:
            return self.repo.register_and_archive_historical_dataset(
                "Shared Thread DS", "Flood", "v1", "CWC Gauge", "Assam", [_make_flood_rec(f"TH-{i % 2}")]
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            thread_results = list(pool.map(_reg_same, range(4)))
        self.assertEqual(sum(r["inserted"] for r in thread_results), 2)
        self.assertEqual(sum(r["duplicates"] for r in thread_results), 2)

        # 2 & 3. Concurrent/overlapping historical records DuplicateKeyError recovery & duplicate counting
        hr_coll = self.repo.db["historical_hazard_records"]
        orig_hr_upd = hr_coll.update_one
        hr_calls = 0

        def _flaky_once_hr_upd(filt, update, upsert=False, session=None):
            nonlocal hr_calls
            hr_calls += 1
            if hr_calls == 1:
                raise DuplicateKeyError(
                    "E11000 duplicate key error index: dedup_key_1",
                    11000,
                    {"keyPattern": {"dedup_key": 1}, "keyValue": {"dedup_key": filt["dedup_key"]}},
                )
            return orig_hr_upd(filt, update, upsert=upsert, session=session)

        hr_coll.update_one = _flaky_once_hr_upd
        try:
            res_hr_retry = self.repo.register_and_archive_historical_dataset(
                "Overlap DS", "Flood", "v2", "CWC Gauge", "Assam", [_make_flood_rec("OVERLAP-1")]
            )
        finally:
            hr_coll.update_one = orig_hr_upd
        self.assertEqual(res_hr_retry["inserted"], 1)
        self.assertEqual(res_hr_retry["duplicates"], 0)
        self.assertEqual(hr_calls, 2)
        res_hr_dup = self.repo.register_and_archive_historical_dataset(
            "Overlap DS", "Flood", "v2", "CWC Gauge", "Assam", [_make_flood_rec("OVERLAP-1")]
        )
        self.assertEqual(res_hr_dup["inserted"], 0)
        self.assertEqual(res_hr_dup["duplicates"], 1)

        # 5. Unrelated DuplicateKeyError must NOT be retried and must propagate as RuntimeError
        unrelated_calls = 0

        def _unrelated_dup(filt, update, upsert=False, session=None):
            nonlocal unrelated_calls
            unrelated_calls += 1
            raise DuplicateKeyError(
                "E11000 duplicate key error index: unrelated_idx",
                11000,
                {"keyPattern": {"unrelated_field": 1}, "keyValue": {"unrelated_field": "x"}},
            )

        hr_coll.update_one = _unrelated_dup
        try:
            with self.assertRaises(RuntimeError):
                self.repo.register_and_archive_historical_dataset(
                    "Unrelated Err DS", "Flood", "v1", "CWC Gauge", "Assam", [_make_flood_rec("UNREL-1")]
                )
        finally:
            hr_coll.update_one = orig_hr_upd
        self.assertEqual(unrelated_calls, 1)

        # 9. Missing/null dedup_key is rejected safely and never inserted
        with patch(
            "mongo_platform_repository.validate_and_normalize_historical_record",
            return_value={
                "record_id": "HREC-NULL",
                "hazard_type": "Flood",
                "source_id": "SRC-CWC",
                "source_record_id": "NULL-1",
                "latitude": 26.14,
                "longitude": 91.73,
                "geo_verification_status": "VERIFIED",
                "observed_at": "2026-07-16T10:00:00+05:30",
                "observed_date": "2026-07-16",
                "timezone": "Asia/Kolkata",
                "data_classification": "HISTORICAL",
                "quality_status": "VERIFIED",
                "is_forecast": 0,
                "measurements": {},
                "measurements_json": "{}",
                "attributes_json": "{}",
                "dedup_key": None,
                "retrieved_at": "2026-07-16T10:00:00+05:30",
            },
        ):
            res_null = self.repo.register_and_archive_historical_dataset(
                "Null DK DS", "Flood", "v1", "CWC Gauge", "Assam", [_make_flood_rec("NULL-1")]
            )
        self.assertEqual(res_null["rejected_count"], 1)
        self.assertEqual(res_null["inserted"], 0)
        self.assertIsNone(self.repo.db["historical_hazard_records"].find_one({"record_id": "HREC-NULL"}))

    def test_17_transactional_outbox_notifications_and_idempotency(self) -> None:
        from notification_providers import DeliveryOutcome
        from mongo_migration import TABLE_COLLECTION_SPECS

        # Verify TABLE_COLLECTION_SPECS indexes for notifications & notification_deliveries
        self.assertIn([("idempotency_key", 1)], TABLE_COLLECTION_SPECS["notifications"]["indexes"])
        self.assertIn([("idempotency_key", 1)], TABLE_COLLECTION_SPECS["notification_deliveries"]["indexes"])

        user = self.ops.create_user("Outbox User", "outboxu", "outboxu@kavach.in", "StrongPass123!")
        self.repo.update_notification_preferences(user["user_id"], {"in_app_enabled": True, "email_enabled": True, "sms_enabled": False})

        # 1, 3, 4, 11. PENDING persisted before external delivery, then updated to DELIVERED; SMS stays SKIPPED_PREF
        observed_pre_send_status: list[str] = []

        def _check_pending_then_deliver(u, t, m):
            docs = list(self.repo.db["notification_deliveries"].find({"user_id": u["user_id"], "channel": "EMAIL"}))
            observed_pre_send_status.extend(d["status"] for d in docs)
            return DeliveryOutcome(channel="EMAIL", status="DELIVERED", attempts=1, provider_response="250 OK")

        with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send", side_effect=_check_pending_then_deliver) as mock_smtp:
            res1 = self.repo.dispatch_notification_to_user(
                "Flood Alert", "Evacuate low-lying zone", user, channels=["IN_APP", "EMAIL", "SMS"]
            )
            self.assertEqual(mock_smtp.call_count, 1)
        self.assertEqual(observed_pre_send_status, ["PENDING"])
        by_ch = {d["channel"]: d for d in res1["deliveries"]}
        self.assertEqual(by_ch["IN_APP"]["status"], "DELIVERED")
        self.assertEqual(by_ch["EMAIL"]["status"], "DELIVERED")
        self.assertEqual(by_ch["SMS"]["status"], "SKIPPED_PREF")
        self.assertIsNone(by_ch["EMAIL"]["dispatch_lease_token"])

        # 6. Repeated dispatch does NOT create duplicate deliveries or re-send EMAIL
        with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send") as mock_smtp_repeat:
            res_repeat = self.repo.dispatch_notification_to_user(
                "Flood Alert", "Evacuate low-lying zone", user, channels=["IN_APP", "EMAIL", "SMS"]
            )
            self.assertEqual(mock_smtp_repeat.call_count, 0)
        self.assertEqual(res_repeat["notification_id"], res1["notification_id"])
        self.assertEqual(len(self.repo.list_notification_deliveries(user, notification_id=res1["notification_id"])), 3)

        # 2. Transaction failure prevents external delivery and leaves no partial state
        dlv_coll = self.repo.db["notification_deliveries"]
        orig_dlv_insert = dlv_coll.insert_one
        dlv_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("tx fail"))
        try:
            with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send") as mock_smtp_txfail:
                with self.assertRaises(RuntimeError):
                    self.repo.dispatch_notification_to_user("Tx Fail Alert", "Should not send", user, channels=["IN_APP", "EMAIL"])
                self.assertEqual(mock_smtp_txfail.call_count, 0)
        finally:
            dlv_coll.insert_one = orig_dlv_insert
        self.assertEqual(len(list(self.repo.db["notifications"].find({"title": "Tx Fail Alert"}))), 0)

        # 5. Failed delivery (provider returns FAILED) updates status to FAILED and does not re-send on retry
        with patch(
            "mongo_platform_repository.SMTPMailDeliveryProvider.send",
            return_value=DeliveryOutcome(channel="EMAIL", status="FAILED", attempts=3, provider_response="SMTP failed", last_error="Connection refused"),
        ) as mock_smtp_fail:
            res_fail = self.repo.dispatch_notification_to_user("Failed Alert", "Provider fails", user, channels=["EMAIL"])
            self.assertEqual(mock_smtp_fail.call_count, 1)
        self.assertEqual(res_fail["deliveries"][0]["status"], "FAILED")
        with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send") as mock_smtp_after_fail:
            res_fail_repeat = self.repo.dispatch_notification_to_user("Failed Alert", "Provider fails", user, channels=["EMAIL"])
            self.assertEqual(mock_smtp_after_fail.call_count, 0)
        self.assertEqual(res_fail_repeat["deliveries"][0]["status"], "FAILED")

        # 7. Concurrent dispatch attempts coordinate via atomic lease so SMTP sends only once
        gate = threading.Barrier(4)
        send_count = {"n": 0}
        send_lock = threading.Lock()

        def _concurrent_send(u, t, m):
            with send_lock:
                send_count["n"] += 1
            return DeliveryOutcome(channel="EMAIL", status="DELIVERED", attempts=1, provider_response="250 OK")

        def _worker(_i: int) -> dict:
            gate.wait()
            return self.repo.dispatch_notification_to_user("Concurrent Alert", "Coordinate send", user, channels=["EMAIL"])

        with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send", side_effect=_concurrent_send):
            with ThreadPoolExecutor(max_workers=4) as pool:
                conc_results = list(pool.map(_worker, range(4)))
        self.assertEqual(send_count["n"], 1)
        self.assertEqual(len({r["notification_id"] for r in conc_results}), 1)

        # 8. Failure after persistence (PENDING) is recovered on next call
        orig_fau = dlv_coll.find_one_and_update
        dlv_coll.find_one_and_update = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("claim crash"))
        try:
            with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send") as mock_smtp_crash1:
                with self.assertRaises(RuntimeError):
                    self.repo.dispatch_notification_to_user("Crash Before Send", "Pending survives", user, channels=["EMAIL"])
                self.assertEqual(mock_smtp_crash1.call_count, 0)
        finally:
            dlv_coll.find_one_and_update = orig_fau

        with patch(
            "mongo_platform_repository.SMTPMailDeliveryProvider.send",
            return_value=DeliveryOutcome(channel="EMAIL", status="DELIVERED", attempts=1, provider_response="250 OK"),
        ) as mock_smtp_rec:
            res_rec = self.repo.dispatch_notification_to_user("Crash Before Send", "Pending survives", user, channels=["EMAIL"])
            self.assertEqual(mock_smtp_rec.call_count, 1)
        self.assertEqual(res_rec["deliveries"][0]["status"], "DELIVERED")

        # 9. Failure after external delivery before status update is not swallowed (raises RuntimeError)
        fau_calls = {"n": 0}

        def _fail_second_fau(*a, **kw):
            fau_calls["n"] += 1
            if fau_calls["n"] == 1:
                return orig_fau(*a, **kw)
            raise PyMongoError("status update lost")

        dlv_coll.find_one_and_update = _fail_second_fau
        try:
            with patch(
                "mongo_platform_repository.SMTPMailDeliveryProvider.send",
                return_value=DeliveryOutcome(channel="EMAIL", status="DELIVERED", attempts=1, provider_response="250 OK"),
            ):
                with self.assertRaises(RuntimeError):
                    self.repo.dispatch_notification_to_user("Crash After Send", "Status update fails", user, channels=["EMAIL"])
        finally:
            dlv_coll.find_one_and_update = orig_fau

        # 10. Unrelated DuplicateKeyError in TX is NOT retried or swallowed
        unrel_calls = {"n": 0}

        def _unrel_dup_insert(doc, session=None):
            unrel_calls["n"] += 1
            raise DuplicateKeyError(
                "E11000 duplicate key error index: unrelated_idx",
                11000,
                {"keyPattern": {"unrelated_field": 1}, "keyValue": {"unrelated_field": "x"}},
            )

        dlv_coll.insert_one = _unrel_dup_insert
        try:
            with self.assertRaises(RuntimeError):
                self.repo.dispatch_notification_to_user("Unrelated Dup", "Must fail immediately", user, channels=["EMAIL"])
        finally:
            dlv_coll.insert_one = orig_dlv_insert
        self.assertEqual(unrel_calls["n"], 1)

    def test_18_explicit_idempotency_key_and_lease_lifecycle(self) -> None:
        from notification_providers import DeliveryOutcome

        self.assertEqual(
            str(inspect.signature(PlatformRepository.dispatch_notification_to_user)),
            str(inspect.signature(MongoPlatformRepository.dispatch_notification_to_user)),
        )
        user = self.ops.create_user("Lease User", "leaseu", "leaseu@kavach.in", "StrongPass123!")
        self.repo.update_notification_preferences(user["user_id"], {"in_app_enabled": True, "email_enabled": True})

        # 1. Two identical notifications with different explicit idempotency_key values both deliver distinctly
        with patch(
            "mongo_platform_repository.SMTPMailDeliveryProvider.send",
            return_value=DeliveryOutcome(channel="EMAIL", status="DELIVERED", attempts=1, provider_response="250 OK"),
        ) as mock_smtp:
            r_a = self.repo.dispatch_notification_to_user(
                "Drill Alert", "Identical body", user, channels=["EMAIL"], idempotency_key="evt-001"
            )
            r_b = self.repo.dispatch_notification_to_user(
                "Drill Alert", "Identical body", user, channels=["EMAIL"], idempotency_key="evt-002"
            )
            self.assertEqual(mock_smtp.call_count, 2)
        self.assertNotEqual(r_a["notification_id"], r_b["notification_id"])

        # 2. Repeated call with same explicit key reuses existing notification & delivery without re-sending
        with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send") as mock_smtp_same:
            r_a2 = self.repo.dispatch_notification_to_user(
                "Drill Alert", "Identical body", user, channels=["EMAIL"], idempotency_key="evt-001"
            )
            self.assertEqual(mock_smtp_same.call_count, 0)
        self.assertEqual(r_a2["notification_id"], r_a["notification_id"])

        # 3. Active lease prevents a second claim; expired lease allows recovery
        dlv_coll = self.repo.db["notification_deliveries"]
        orig_fau = dlv_coll.find_one_and_update
        # Leave a PENDING record with an active future lease
        dlv_coll.find_one_and_update = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("abort before send"))
        try:
            with self.assertRaises(RuntimeError):
                self.repo.dispatch_notification_to_user(
                    "Lease Test", "Check active vs expired", user, channels=["EMAIL"], idempotency_key="lease-1"
                )
        finally:
            dlv_coll.find_one_and_update = orig_fau

        future_lease = (datetime.now(TIMEZONE) + timedelta(seconds=120)).isoformat(timespec="seconds")
        dlv_coll.update_one(
            {"user_id": user["user_id"], "status": "PENDING"},
            {"$set": {"dispatch_lease_token": "active-tok", "dispatch_lease_until": future_lease}},
        )
        with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send") as mock_smtp_active:
            r_active = self.repo.dispatch_notification_to_user(
                "Lease Test", "Check active vs expired", user, channels=["EMAIL"], idempotency_key="lease-1"
            )
            self.assertEqual(mock_smtp_active.call_count, 0)
        self.assertEqual(r_active["deliveries"][0]["status"], "PENDING")

        # Now expire the lease and verify recovery succeeds
        expired_lease = (datetime.now(TIMEZONE) - timedelta(seconds=10)).isoformat(timespec="seconds")
        dlv_coll.update_one(
            {"_id": r_active["deliveries"][0]["delivery_id"]},
            {"$set": {"dispatch_lease_until": expired_lease}},
        )
        with patch(
            "mongo_platform_repository.SMTPMailDeliveryProvider.send",
            return_value=DeliveryOutcome(channel="EMAIL", status="DELIVERED", attempts=1, provider_response="250 OK"),
        ) as mock_smtp_expired:
            r_rec = self.repo.dispatch_notification_to_user(
                "Lease Test", "Check active vs expired", user, channels=["EMAIL"], idempotency_key="lease-1"
            )
            self.assertEqual(mock_smtp_expired.call_count, 1)
        self.assertEqual(r_rec["deliveries"][0]["status"], "DELIVERED")

        # 4. Old lease token cannot overwrite a newer owner's result
        def _steal_lease_mid_send(u, t, m):
            # Simulate a newer owner reclaiming & finalizing while old owner is in send()
            dlv_coll.update_one(
                {"user_id": u["user_id"], "status": "PENDING"},
                {"$set": {"status": "DELIVERED", "dispatch_lease_token": None, "dispatch_lease_until": None, "provider_response": "Newer owner won"}},
            )
            return DeliveryOutcome(channel="EMAIL", status="FAILED", attempts=1, provider_response="Old owner failed")

        with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send", side_effect=_steal_lease_mid_send):
            r_stolen = self.repo.dispatch_notification_to_user(
                "Stolen Lease", "Old token must not overwrite", user, channels=["EMAIL"], idempotency_key="stolen-1"
            )
        self.assertEqual(r_stolen["deliveries"][0]["status"], "DELIVERED")
        self.assertEqual(r_stolen["deliveries"][0]["provider_response"], "Newer owner won")

    def test_19_task22_explicit_key_scope_smtp_deadline_and_validation(self) -> None:
        from notification_providers import DeliveryOutcome, SMTPMailDeliveryProvider

        user = self.ops.create_user("Scope User", "scopeu", "scopeu@kavach.in", "StrongPass123!")
        self.repo.update_notification_preferences(user["user_id"], {"in_app_enabled": True, "email_enabled": True})

        # 1. Different notification_type values with the same explicit key must NOT collide
        with patch(
            "mongo_platform_repository.SMTPMailDeliveryProvider.send",
            return_value=DeliveryOutcome(channel="EMAIL", status="DELIVERED", attempts=1, provider_response="250 OK"),
        ) as mock_smtp:
            r1 = self.repo.dispatch_notification_to_user(
                "Alert Msg", "Same content", user, notification_type="ALERT_CREATED", channels=["EMAIL"], idempotency_key="shared-evt-1"
            )
            r2 = self.repo.dispatch_notification_to_user(
                "Alert Msg", "Same content", user, notification_type="TASK_ASSIGNED", channels=["EMAIL"], idempotency_key="shared-evt-1"
            )
            r1_retry = self.repo.dispatch_notification_to_user(
                "Alert Msg", "Same content", user, notification_type="ALERT_CREATED", channels=["EMAIL"], idempotency_key="shared-evt-1"
            )
            self.assertEqual(mock_smtp.call_count, 2)
        self.assertNotEqual(r1["notification_id"], r2["notification_id"])
        self.assertEqual(r1_retry["notification_id"], r1["notification_id"])

        # 2. Concurrent ThreadPoolExecutor with same explicit idempotency_key sends only once
        gate = threading.Barrier(4)
        send_count = {"n": 0}
        send_lock = threading.Lock()

        def _conc_send(u, t, m):
            with send_lock:
                send_count["n"] += 1
            return DeliveryOutcome(channel="EMAIL", status="DELIVERED", attempts=1, provider_response="250 OK")

        def _worker(_i: int) -> dict:
            gate.wait()
            return self.repo.dispatch_notification_to_user(
                "Conc Explicit", "Body", user, notification_type="SYSTEM_ALERT", channels=["EMAIL"], idempotency_key="conc-key-99"
            )

        with patch("mongo_platform_repository.SMTPMailDeliveryProvider.send", side_effect=_conc_send):
            with ThreadPoolExecutor(max_workers=4) as pool:
                conc_res = list(pool.map(_worker, range(4)))
        self.assertEqual(send_count["n"], 1)
        self.assertEqual(len({r["notification_id"] for r in conc_res}), 1)

        # 3. Excessively long idempotency_key raises ValidationError; whitespace falls back cleanly
        with self.assertRaises(ValidationError):
            self.repo.dispatch_notification_to_user(
                "Long Key", "Body", user, channels=["IN_APP"], idempotency_key="x" * 257
            )
        r_ws = self.repo.dispatch_notification_to_user(
            "Whitespace Key", "Body", user, channels=["IN_APP"], idempotency_key="   "
        )
        self.assertEqual(r_ws["deliveries"][0]["status"], "DELIVERED")

        # 4. SMTPMailDeliveryProvider respects wall-clock deadline and stops retries
        attempt_calls = {"n": 0}
        mono_values = iter([100.0, 100.0, 106.0])  # deadline = 105.0 -> 2nd attempt sees remaining <= 0

        class _FailSMTP:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def ehlo(self):
                attempt_calls["n"] += 1
                raise OSError("slow connection")

        provider = SMTPMailDeliveryProvider(max_attempts=3, smtp_factory=lambda h, p: _FailSMTP(), max_total_seconds=5.0)
        with patch.dict(os.environ, {"AAROH_SMTP_HOST": "smtp.example.com", "AAROH_SMTP_FROM": "noreply@example.com"}):
            with patch("notification_providers.is_dev_test_mode", return_value=False):
                with patch("notification_providers.time.monotonic", side_effect=lambda: next(mono_values, 200.0)):
                    outcome = provider.send({"email": "u@example.com"}, "Subj", "Msg")
        self.assertEqual(outcome.status, "FAILED")
        self.assertEqual(outcome.attempts, 1)
        self.assertEqual(attempt_calls["n"], 1)

    def test_20_concurrent_ingestion_dedup_and_staleness_guard(self) -> None:
        now_dt = datetime.now(TIMEZONE)
        now_iso = now_dt.isoformat(timespec="seconds")
        self.repo.db["source_registry"].insert_one(
            {
                "_id": "SRC-CONC", "source_id": "SRC-CONC", "source_name": "CWC Gauge",
                "authority": "CWC", "hazard_categories": "Flood", "config_status": "CONNECTED",
                "enabled": 1, "freshness_threshold_minutes": 30, "last_success_at": now_iso,
            }
        )

        def _make_ev(src_ev_id: str) -> NormalizedHazardEvent:
            return NormalizedHazardEvent(
                hazard_type="Flood",
                title=f"Flood {src_ev_id}",
                description="River rising",
                severity="High",
                original_severity="Warning",
                issuing_authority="CWC",
                source_id="SRC-CONC",
                source_name="CWC Gauge",
                source_url="https://example.in/cwc",
                source_event_id=src_ev_id,
                published_at=now_iso,
                valid_from=now_iso,
                valid_until=(now_dt + timedelta(hours=6)).isoformat(timespec="seconds"),
                latitude=26.14,
                longitude=91.73,
                state="Assam",
                district="Kamrup",
                location_description="Kamrup",
                data_classification="LIVE",
                verification_status="OFFICIAL_SOURCE",
                raw_reference="https://example.in/cwc",
            )

        shared_ev = _make_ev("SAME-1")
        # 1. Concurrent ingestion using the same dedup_key produces 1 inserted & 3 duplicates
        gate1 = threading.Barrier(4)

        def _ingest_same(i: int) -> dict[str, int]:
            gate1.wait()
            res = AdapterResult(
                source_id="SRC-CONC",
                status="CONNECTED",
                events=[_make_ev("SAME-1")],
                observations=[{
                    "observation_id": f"OBS-SAME-{i}",
                    "hazard_type": "Flood",
                    "observation_type": "RIVER_LEVEL",
                    "source_location_name": "Guwahati",
                    "metric_name": "stage",
                    "metric_value": 49.5,
                    "observed_at": now_iso,
                }],
            )
            return self.repo.persist_ingestion_result(f"RUN-SAME-{i}", now_iso, now_iso, res)

        with ThreadPoolExecutor(max_workers=4) as pool:
            same_results = list(pool.map(_ingest_same, range(4)))
        self.assertEqual(len(list(self.repo.db["hazard_events"].find({"dedup_key": shared_ev.dedup_key}))), 1)
        self.assertEqual(sum(r["duplicates"] for r in same_results), 3)
        self.assertEqual(len(list(self.repo.db["hazard_observations"].find({"source_id": "SRC-CONC"}))), 4)

        # 2. Concurrent ingestion using different dedup_key values persists all 4 events
        gate2 = threading.Barrier(4)

        def _ingest_diff(i: int) -> dict[str, int]:
            gate2.wait()
            res = AdapterResult(
                source_id="SRC-CONC",
                status="CONNECTED",
                events=[_make_ev(f"DIFF-{i}")],
            )
            return self.repo.persist_ingestion_result(f"RUN-DIFF-{i}", now_iso, now_iso, res)

        with ThreadPoolExecutor(max_workers=4) as pool:
            diff_results = list(pool.map(_ingest_diff, range(4)))
        self.assertEqual(sum(r["inserted"] for r in diff_results), 4)
        self.assertEqual(len(list(self.repo.db["hazard_events"].find({"source_id": "SRC-CONC"}))), 5)

        # 3 & 4. DuplicateKeyError on dedup_key retries cleanly; unrelated DuplicateKeyError fails immediately; exhaustion raises
        he_coll = self.repo.db["hazard_events"]
        orig_he_insert = he_coll.insert_one
        dk_calls = {"n": 0}

        def _flaky_dedup_once(doc, session=None):
            dk_calls["n"] += 1
            if dk_calls["n"] == 1:
                raise DuplicateKeyError(
                    "E11000 duplicate key error index: dedup_key_1",
                    11000,
                    {"keyPattern": {"dedup_key": 1}, "keyValue": {"dedup_key": doc["dedup_key"]}},
                )
            return orig_he_insert(doc, session=session)

        he_coll.insert_one = _flaky_dedup_once
        try:
            r_retry = self.repo.persist_ingestion_result(
                "RUN-RETRY-1",
                now_iso,
                now_iso,
                AdapterResult(source_id="SRC-CONC", status="CONNECTED", events=[_make_ev("RET-1")]),
            )
        finally:
            he_coll.insert_one = orig_he_insert
        self.assertEqual(dk_calls["n"], 2)
        self.assertEqual(r_retry["inserted"], 1)

        # Exhaustion after 4 attempts
        exhaust_calls = {"n": 0}

        def _always_dedup(doc, session=None):
            exhaust_calls["n"] += 1
            raise DuplicateKeyError(
                "E11000 duplicate key error index: dedup_key_1",
                11000,
                {"keyPattern": {"dedup_key": 1}, "keyValue": {"dedup_key": doc["dedup_key"]}},
            )

        he_coll.insert_one = _always_dedup
        try:
            with self.assertRaises(RuntimeError):
                self.repo.persist_ingestion_result(
                    "RUN-EXH",
                    now_iso,
                    now_iso,
                    AdapterResult(source_id="SRC-CONC", status="CONNECTED", events=[_make_ev("EXH-1")]),
                )
        finally:
            he_coll.insert_one = orig_he_insert
        self.assertEqual(exhaust_calls["n"], 4)

        # Unrelated DuplicateKeyError must NOT retry
        unrel_calls = {"n": 0}

        def _unrelated_dup(doc, session=None):
            unrel_calls["n"] += 1
            raise DuplicateKeyError(
                "E11000 duplicate key error index: unrelated_idx",
                11000,
                {"keyPattern": {"unrelated_field": 1}, "keyValue": {"unrelated_field": "x"}},
            )

        he_coll.insert_one = _unrelated_dup
        try:
            with self.assertRaises(RuntimeError):
                self.repo.persist_ingestion_result(
                    "RUN-UNREL",
                    now_iso,
                    now_iso,
                    AdapterResult(source_id="SRC-CONC", status="CONNECTED", events=[_make_ev("UNREL-1")]),
                )
        finally:
            he_coll.insert_one = orig_he_insert
        self.assertEqual(unrel_calls["n"], 1)

        # 5. Staleness refresh when last_success_at has advanced concurrently must NOT overwrite CONNECTED -> STALE
        old_ok = (now_dt - timedelta(minutes=120)).isoformat(timespec="seconds")
        fresh_ok = now_iso
        self.repo.db["source_registry"].insert_one(
            {
                "_id": "SRC-GUARD", "source_id": "SRC-GUARD", "source_name": "CWC Guard",
                "authority": "CWC", "hazard_categories": "Flood", "config_status": "CONNECTED",
                "enabled": 1, "freshness_threshold_minutes": 30, "last_success_at": old_ok,
            }
        )
        self.repo.db["hazard_events"].insert_one(
            {
                "_id": "EVT-GUARD-1", "event_id": "EVT-GUARD-1", "source_id": "SRC-GUARD",
                "hazard_type": "Flood", "data_classification": "LIVE", "dedup_key": "DK-GUARD-1",
                "valid_until": (now_dt + timedelta(hours=6)).isoformat(timespec="seconds"),
                "published_at": now_iso,
            }
        )
        sr_coll = self.repo.db["source_registry"]
        orig_sr_upd = sr_coll.update_one

        def _advance_last_success_mid_sweep(filt, upd, upsert=False, session=None):
            # Simulate a concurrent ingestion advancing last_success_at before staleness update lands
            if filt.get("source_id") == "SRC-GUARD":
                orig_sr_upd({"source_id": "SRC-GUARD"}, {"$set": {"last_success_at": fresh_ok}})
            return orig_sr_upd(filt, upd, upsert=upsert, session=session)

        sr_coll.update_one = _advance_last_success_mid_sweep
        try:
            self.repo.refresh_staleness_and_expiry()
        finally:
            sr_coll.update_one = orig_sr_upd

        src_after = sr_coll.find_one({"source_id": "SRC-GUARD"})
        ev_after = self.repo.db["hazard_events"].find_one({"event_id": "EVT-GUARD-1"})
        self.assertEqual(src_after["config_status"], "CONNECTED")
        self.assertEqual(ev_after["data_classification"], "LIVE")

        # 6. When last_success_at is unchanged (still old_ok), refresh_staleness_and_expiry marks both STALE
        sr_coll.update_one({"source_id": "SRC-GUARD"}, {"$set": {"last_success_at": old_ok}})
        self.repo.refresh_staleness_and_expiry()
        self.assertEqual(sr_coll.find_one({"source_id": "SRC-GUARD"})["config_status"], "STALE")
        self.assertEqual(self.repo.db["hazard_events"].find_one({"event_id": "EVT-GUARD-1"})["data_classification"], "STALE")

    def test_21_duplicate_alert_to_incident_conversion_protection(self) -> None:
        self.assertEqual(
            str(inspect.signature(PlatformRepository.convert_alert_to_incident)),
            str(inspect.signature(MongoPlatformRepository.convert_alert_to_incident)),
        )
        dmo = self.ops.create_user(
            "Conv DMO", "convdmo", "convdmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        now = datetime.now(TIMEZONE).isoformat(timespec="seconds")
        for aid in ("ALT-C1", "ALT-C2", "ALT-CONC", "ALT-RB", "ALT-DUP", "ALT-UNREL"):
            self.repo.db["alerts"].insert_one(
                {
                    "_id": aid, "alert_id": aid, "hazard_category": "Flood",
                    "title": f"Alert {aid}", "description": "River level critical",
                    "affected_location": "Kamrup, Assam", "state": "Assam", "district": "Kamrup",
                    "severity": "High", "source": "CWC", "is_demo": 0, "data_classification": "LIVE",
                    "created_at": now, "alert_status": "Approved", "officer_review_status": "Approved",
                    "operational_response_active": 0, "updated_at": now,
                }
            )

        # 1 & 2. Normal conversion + repeated conversion returns existing incident without duplicates
        inc1 = self.repo.convert_alert_to_incident("ALT-C1", dmo, assigned_department="Health")
        inc1_rep = self.repo.convert_alert_to_incident("ALT-C1", dmo, assigned_department="Health")
        self.assertEqual(inc1["incident_id"], inc1_rep["incident_id"])
        self.assertEqual(len(list(self.repo.db["incidents"].find({"linked_alert_id": "ALT-C1"}))), 1)
        self.assertEqual(len(list(self.repo.db["incident_history"].find({"incident_id": inc1["incident_id"]}))), 1)
        self.assertEqual(len(list(self.repo.db["notifications"].find({"entity_id": inc1["incident_id"]}))), 1)

        # 4. Different alert converts independently
        inc2 = self.repo.convert_alert_to_incident("ALT-C2", dmo)
        self.assertNotEqual(inc1["incident_id"], inc2["incident_id"])

        # 3, 5, 6. Four concurrent conversion attempts for the same alert produce 1 incident, 1 history, 1 notification
        gate = threading.Barrier(4)

        def _conv_worker(_i: int) -> dict:
            gate.wait()
            return self.repo.convert_alert_to_incident("ALT-CONC", dmo, assigned_department="SDRF")

        with ThreadPoolExecutor(max_workers=4) as pool:
            conc_incs = list(pool.map(_conv_worker, range(4)))
        conc_ids = {r["incident_id"] for r in conc_incs}
        self.assertEqual(len(conc_ids), 1)
        conc_id = next(iter(conc_ids))
        self.assertEqual(len(list(self.repo.db["incidents"].find({"linked_alert_id": "ALT-CONC"}))), 1)
        self.assertEqual(len(list(self.repo.db["incident_history"].find({"incident_id": conc_id}))), 1)
        self.assertEqual(len(list(self.repo.db["notifications"].find({"entity_id": conc_id}))), 1)

        # 7. Transaction failure & rollback: notification failure rolls back incident, history, and alert claim
        ntf_coll = self.repo.db["notifications"]
        orig_ntf_insert = ntf_coll.insert_one
        ntf_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("ntf tx fail"))
        try:
            with self.assertRaises(RuntimeError):
                self.repo.convert_alert_to_incident("ALT-RB", dmo)
        finally:
            ntf_coll.insert_one = orig_ntf_insert
        self.assertEqual(len(list(self.repo.db["incidents"].find({"linked_alert_id": "ALT-RB"}))), 0)
        self.assertIsNone(self.repo.db["alerts"].find_one({"alert_id": "ALT-RB"}).get("converted_incident_id"))
        inc_rb_ok = self.repo.convert_alert_to_incident("ALT-RB", dmo)
        self.assertEqual(inc_rb_ok["linked_alert_id"], "ALT-RB")

        # 8. Expected incident_id DuplicateKeyError retries cleanly and succeeds
        inc_coll = self.repo.db["incidents"]
        orig_inc_insert = inc_coll.insert_one
        dup_calls = {"n": 0}

        def _flaky_inc_id_once(doc, session=None):
            dup_calls["n"] += 1
            if dup_calls["n"] == 1:
                raise DuplicateKeyError(
                    "E11000 duplicate key error index: _id_",
                    11000,
                    {"keyPattern": {"_id": 1}, "keyValue": {"_id": doc["_id"]}},
                )
            return orig_inc_insert(doc, session=session)

        inc_coll.insert_one = _flaky_inc_id_once
        try:
            inc_dup_ok = self.repo.convert_alert_to_incident("ALT-DUP", dmo)
        finally:
            inc_coll.insert_one = orig_inc_insert
        self.assertEqual(dup_calls["n"], 2)
        self.assertEqual(inc_dup_ok["linked_alert_id"], "ALT-DUP")

        # 9. Unrelated DuplicateKeyError fails immediately without retry
        unrel_calls = {"n": 0}

        def _unrel_inc_dup(doc, session=None):
            unrel_calls["n"] += 1
            raise DuplicateKeyError(
                "E11000 duplicate key error index: unrelated_idx",
                11000,
                {"keyPattern": {"unrelated_field": 1}, "keyValue": {"unrelated_field": "x"}},
            )

        inc_coll.insert_one = _unrel_inc_dup
        try:
            with self.assertRaises(RuntimeError):
                self.repo.convert_alert_to_incident("ALT-UNREL", dmo)
        finally:
            inc_coll.insert_one = orig_inc_insert
        self.assertEqual(unrel_calls["n"], 1)

    def test_22_evidence_storage_deletion_and_cleanup_logging(self) -> None:
        from evidence_storage import S3CompatibleEvidenceStorage

        # 1 & 3. LocalEvidenceStorage delete_object & missing-object deletion
        local_store = self.repo.evidence_storage
        key = local_store.put_bytes("EVD-LOCAL1.txt", b"hello evidence", "text/plain; charset=utf-8")
        self.assertTrue((self.ev_dir / key).is_file())
        self.assertTrue(local_store.delete_object(key))
        self.assertFalse((self.ev_dir / key).is_file())
        self.assertFalse(local_store.delete_object(key))  # repeated / missing returns False

        # 2 & 3. S3CompatibleEvidenceStorage delete_object (success + NoSuchKey)
        class _FakeS3Client:
            def __init__(self) -> None:
                self.deleted: list[tuple[str, str]] = []
                self.raise_missing = False

            def put_object(self, **kw):
                pass

            def delete_object(self, Bucket: str, Key: str):
                if self.raise_missing:
                    err = RuntimeError("NoSuchKey")
                    err.response = {"Error": {"Code": "NoSuchKey"}}  # type: ignore[attr-defined]
                    raise err
                self.deleted.append((Bucket, Key))

        fake_s3 = _FakeS3Client()
        r2_store = S3CompatibleEvidenceStorage(
            bucket="kavach-test",
            endpoint_url="https://r2.example.com",
            access_key_id="ak",
            secret_access_key="sk",
            client=fake_s3,
        )
        self.assertTrue(r2_store.delete_object("EVD-R2.png"))
        self.assertEqual(fake_s3.deleted, [("kavach-test", "EVD-R2.png")])
        fake_s3.raise_missing = True
        self.assertFalse(r2_store.delete_object("EVD-MISSING.png"))

        # Seed incident & field report for save_evidence_file tests
        dmo = self.ops.create_user(
            "Ev DMO", "evdmo", "evdmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        inc = self.ops.create_incident(
            "Flood", "Evidence Incident", "Assam", "River rising rapidly", "High", dmo
        )
        rep = self.repo.create_field_report(
            {"incident_id": inc["incident_id"], "summary": "Bridge report", "observations": "Water level high"},
            dmo,
        )

        # 4. Successful upload and metadata persistence
        ev_ok = self.repo.save_evidence_file(
            rep["report_id"], "photo.png", "image/png", b"\x89PNG\r\n\x1a\nPNGDATA", dmo
        )
        meta, obj = self.repo.get_evidence_for_user(ev_ok["evidence_id"], dmo)
        self.assertEqual(meta["stored_filename"], ev_ok["stored_filename"])
        self.assertTrue(obj.local_path is not None and obj.local_path.is_file())

        # 5. Metadata persistence failure followed by successful cleanup
        ev_coll = self.repo.db["evidence_metadata"]
        orig_ev_insert = ev_coll.insert_one
        ev_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("meta insert fail"))
        before_files = set(self.ev_dir.iterdir())
        try:
            with self.assertRaises(RuntimeError):
                self.repo.save_evidence_file(
                    rep["report_id"], "fail_clean.png", "image/png", b"\x89PNG\r\n\x1a\nFAILCLEAN", dmo
                )
        finally:
            ev_coll.insert_one = orig_ev_insert
        self.assertEqual(set(self.ev_dir.iterdir()), before_files)

        # 6. Metadata persistence failure followed by cleanup failure logs safely & preserves original RuntimeError
        ev_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("primary meta fail"))
        try:
            with patch.object(local_store, "delete_object", side_effect=OSError("disk locked")):
                with self.assertLogs("mongo_platform_repository", level="ERROR") as log_ctx:
                    with self.assertRaises(RuntimeError) as ctx:
                        self.repo.save_evidence_file(
                            rep["report_id"], "fail_log.png", "image/png", b"\x89PNG\r\n\x1a\nFAILLOG", dmo
                        )
        finally:
            ev_coll.insert_one = orig_ev_insert
        self.assertIn("Evidence metadata transaction failed", str(ctx.exception))
        self.assertTrue(any("Evidence blob cleanup failed" in m and "OSError" in m for m in log_ctx.output))

        # 7. Prevention of deletion of pre-existing evidence objects
        with self.assertLogs("mongo_platform_repository", level="WARNING") as warn_ctx:
            self.repo._cleanup_uploaded_blob(ev_ok["stored_filename"], evidence_id=ev_ok["evidence_id"], report_id=rep["report_id"])
        self.assertTrue((self.ev_dir / ev_ok["stored_filename"]).is_file())
        self.assertTrue(any("Skipping evidence blob cleanup" in m for m in warn_ctx.output))

    def test_23_task6_pagination_geo_and_concurrency(self) -> None:
        from mongo_migration import TABLE_COLLECTION_SPECS

        # Index parity for hazard_events server-side pagination
        self.assertIn(
            [("published_at", -1), ("ingested_at", -1), ("event_id", 1)],
            TABLE_COLLECTION_SPECS["hazard_events"]["indexes"],
        )

        # 1. Server-side pagination & deterministic tie-breaking on list_hazard_events
        same_ts = "2026-12-06T12:00:00+05:30"
        older_ts = "2026-12-06T10:00:00+05:30"
        for eid, ts in (("EVT-B", same_ts), ("EVT-A", same_ts), ("EVT-C", same_ts), ("EVT-D", older_ts)):
            self.repo.db["hazard_events"].insert_one(
                {
                    "_id": eid, "event_id": eid, "source_id": "SRC-TEST",
                    "hazard_type": "Flood", "title": f"Event {eid}", "severity": "High",
                    "data_classification": "LIVE", "verification_status": "OFFICIAL_SOURCE",
                    "geo_verification_status": "VERIFIED", "state": "Assam", "district": "Kamrup",
                    "published_at": ts, "ingested_at": ts, "dedup_key": f"DK-{eid}",
                }
            )
        p1 = self.repo.list_hazard_events(hazard_type="Flood", state="Assam", page=1, page_size=2)
        p2 = self.repo.list_hazard_events(hazard_type="Flood", state="Assam", page=2, page_size=2)
        p3 = self.repo.list_hazard_events(hazard_type="Flood", state="Assam", page=3, page_size=2)
        self.assertEqual(p1["total"], 4)
        self.assertEqual([e["event_id"] for e in p1["events"]], ["EVT-A", "EVT-B"])
        self.assertEqual([e["event_id"] for e in p2["events"]], ["EVT-C", "EVT-D"])
        self.assertEqual(p3["events"], [])

        # 2. Geo query pushdown on get_hazards_overview, list_tasks_for_user, list_field_reports_for_user
        dmo = self.ops.create_user(
            "T6 DMO", "t6dmo", "t6dmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        resp = self.ops.create_user("T6 Resp", "t6resp", "t6resp@kavach.in", "StrongPass123!")
        inc_as = self.ops.create_incident("Flood", "Assam Inc", "Guwahati", "Flooding in Kamrup", "High", dmo, assigned_user_id=resp["user_id"], state="Assam", district="Kamrup")
        inc_tg = self.ops.create_incident("Heatwave", "TG Inc", "Hyderabad", "Heatwave in Hyd", "High", dmo, state="Telangana", district="Hyderabad")
        tsk_as = self.repo.create_task({"incident_id": inc_as["incident_id"], "department": "Health", "title": "Task AS", "description": "Deploy med", "assigned_user_id": resp["user_id"]}, dmo)
        self.repo.create_task({"incident_id": inc_tg["incident_id"], "department": "Health", "title": "Task TG", "description": "Deploy ORS"}, dmo)
        self.repo.create_field_report({"incident_id": inc_as["incident_id"], "summary": "Rep AS", "observations": "Water high in Kamrup"}, resp)
        self.repo.create_field_report({"incident_id": inc_tg["incident_id"], "summary": "Rep TG", "observations": "Temp high in Hyd"}, dmo)

        self.assertEqual([t["task_id"] for t in self.repo.list_tasks_for_user(dmo, state="Assam")], [tsk_as["task_id"]])
        self.assertEqual(self.repo.list_tasks_for_user(dmo, state="Kerala"), [])
        self.assertEqual(len(self.repo.list_field_reports_for_user(resp, state="Assam")), 1)
        self.assertEqual(self.repo.list_field_reports_for_user(resp, state="Telangana"), [])
        ov_as = self.repo.get_hazards_overview(state="Assam", district="Kamrup")
        self.assertEqual(ov_as["summary_counts"]["active_incidents"], 1)
        self.assertEqual(ov_as["summary_counts"]["open_tasks"], 1)

        # 3. Multithreaded deploy_or_update_resource & update_task_status concurrency
        res = self.repo.create_resource(
            {"resource_type": "Ambulance", "resource_name": "Amb T6", "organization": "EMRI", "state": "Assam", "location": "Guwahati"},
            dmo,
        )
        gate_r = threading.Barrier(4)
        res_outcomes: list[str] = []
        res_lock = threading.Lock()

        def _deploy_worker(i: int) -> None:
            gate_r.wait()
            try:
                self.repo.deploy_or_update_resource(res["resource_id"], "deploy", dmo, f"Deploy {i}", incident_id=inc_as["incident_id"])
                with res_lock:
                    res_outcomes.append("OK")
            except ConflictError:
                with res_lock:
                    res_outcomes.append("CONFLICT")

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(_deploy_worker, range(4)))
        self.assertGreaterEqual(res_outcomes.count("OK"), 1)
        self.assertEqual(len(self.repo.get_resource_history(res["resource_id"])), 1 + res_outcomes.count("OK"))

        gate_t = threading.Barrier(4)
        tsk_outcomes: list[str] = []
        tsk_lock = threading.Lock()

        def _task_worker(i: int) -> None:
            gate_t.wait()
            try:
                self.repo.update_task_status(tsk_as["task_id"], "ACCEPTED", f"Accept {i}", resp)
                with tsk_lock:
                    tsk_outcomes.append("OK")
            except ConflictError:
                with tsk_lock:
                    tsk_outcomes.append("CONFLICT")

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(_task_worker, range(4)))
        self.assertEqual(tsk_outcomes.count("OK"), 1)
        self.assertEqual(tsk_outcomes.count("CONFLICT"), 3)
        self.assertEqual(len(self.repo.get_task_history(tsk_as["task_id"], dmo)), 2)

        # 4. Authority action monotonic version prevents same-second silent overwrite
        act = self.repo.create_authority_action(
            {"hazard_type": "flood", "action_title": "Clear Drains", "purpose": "Prevent waterlogging", "responsible_department": "Health"},
            dmo,
        )
        self.assertEqual(act["version"], 1)
        u1 = self.repo.update_authority_action(act["action_id"], {"implementation_status": "In Progress", "progress_remarks": "Started"}, dmo)
        self.assertEqual(u1["version"], 2)
        # Simulate stale version in same second while implementation_status stays In Progress
        aa_coll = self.repo.db["authority_actions"]
        orig_aa_fau = aa_coll.find_one_and_update
        observed_filters: list[dict] = []

        def _spy_aa_fau(filt, upd, **kw):
            observed_filters.append(dict(filt))
            return orig_aa_fau({"action_id": filt["action_id"], "version": 999}, upd, **kw)

        aa_coll.find_one_and_update = _spy_aa_fau
        try:
            with self.assertRaises(ConflictError):
                self.repo.update_authority_action(act["action_id"], {"progress_remarks": "Same-second stale"}, dmo)
        finally:
            aa_coll.find_one_and_update = orig_aa_fau
        self.assertEqual(observed_filters[0]["version"], 2)

    def test_22_notification_recipient_indexes_and_query_behavior(self) -> None:
        from mongo_migration import TABLE_COLLECTION_SPECS

        # 1. Notification index specifications in TABLE_COLLECTION_SPECS
        ntf_spec = TABLE_COLLECTION_SPECS["notifications"]
        self.assertFalse(ntf_spec.get("unique_indexes"))
        expected_specs = [
            [("recipient_user_id", 1), ("is_read", 1)],
            [("recipient_user_id", 1), ("created_at", -1)],
            [("recipient_role", 1), ("created_at", -1)],
            [("recipient_department", 1), ("created_at", -1)],
            [("idempotency_key", 1)],
        ]
        self.assertEqual(ntf_spec["indexes"], expected_specs)

        # 2. _ensure_indexes() creates all 5 non-unique indexes and is idempotent
        self.repo._ensure_indexes()
        self.repo._ensure_indexes()
        ntf_indexes = self.repo.db["notifications"].indexes
        for idx_fields in expected_specs:
            self.assertIn((tuple(idx_fields), False), ntf_indexes)
        self.assertEqual(len(ntf_indexes), len(expected_specs))

        # 3. Recipient matching (user, role, department), descending created_at sort, and unread filtering
        dept_officer = self.ops.create_user(
            "Dept Officer 1", "dept_ntf_1", "dept1@kavach.in", "StrongPass123!",
            role="DEPARTMENT_OFFICER", department="Revenue", allow_privileged=True,
        )
        other_dept = self.ops.create_user(
            "Dept Officer 2", "dept_ntf_2", "dept2@kavach.in", "StrongPass123!",
            role="DEPARTMENT_OFFICER", department="Health", allow_privileged=True,
        )
        responder = self.ops.create_user(
            "Resp User", "resp_ntf_1", "resp1@kavach.in", "StrongPass123!",
        )

        for ntype, title, msg, kwargs, ts in [
            ("TASK_ASSIGNED", "User Direct", "Direct to dept_officer", {"recipient_user_id": dept_officer["user_id"]}, "2026-12-06T10:00:00+05:30"),
            ("ROLE_ALERT", "Role Broadcast", "For all DEPARTMENT_OFFICER", {"recipient_role": "DEPARTMENT_OFFICER"}, "2026-12-06T10:05:00+05:30"),
            ("DEPT_ACTION", "Dept Notice", "For Revenue dept", {"recipient_department": "revenue"}, "2026-12-06T10:10:00+05:30"),
            ("OTHER_DEPT", "Health Notice", "For Health dept only", {"recipient_department": "Health"}, "2026-12-06T10:15:00+05:30"),
            ("RESP_ALERT", "Responder Notice", "For FIELD_RESPONDER role", {"recipient_role": "FIELD_RESPONDER"}, "2026-12-06T10:20:00+05:30"),
        ]:
            nid = self.repo._insert_notification(ntype, title, msg, **kwargs)
            self.repo.db["notifications"].update_one({"notification_id": nid}, {"$set": {"created_at": ts}})

        # dept_officer matches user, role, and case-insensitive department, sorted newest-first
        dept_res = self.repo.list_notifications_for_user(dept_officer)
        self.assertEqual(dept_res["unread_count"], 3)
        self.assertEqual(
            [n["title"] for n in dept_res["notifications"]],
            ["Dept Notice", "Role Broadcast", "User Direct"],
        )

        # Mark newest read and verify unread_only=True
        newest_nid = dept_res["notifications"][0]["notification_id"]
        self.repo.mark_notification_read(newest_nid, dept_officer)
        dept_unread = self.repo.list_notifications_for_user(dept_officer, unread_only=True)
        self.assertEqual(dept_unread["unread_count"], 2)
        self.assertEqual(
            [n["title"] for n in dept_unread["notifications"]],
            ["Role Broadcast", "User Direct"],
        )

        # other_dept matches role + Health dept, not Revenue or User Direct
        other_res = self.repo.list_notifications_for_user(other_dept)
        self.assertEqual(
            [n["title"] for n in other_res["notifications"]],
            ["Health Notice", "Role Broadcast"],
        )

        # responder matches only RESPONDER role
        resp_res = self.repo.list_notifications_for_user(responder)
        self.assertEqual([n["title"] for n in resp_res["notifications"]], ["Responder Notice"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
