"""MongoDB Atlas runtime implementation of PlatformRepository for KAVACH (Phase 1: 19 methods).

Composes over MongoOperationsRepository and reuses its shared MongoClient,
_run_in_transaction(), and _next_sequence() helpers without modifying SQLite.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import logging
import os
from pathlib import Path
import re
from typing import Any
import uuid

try:
    from .evidence_storage import (
        EvidenceObject,
        EvidenceStorageBackend,
        LocalEvidenceStorage,
        build_evidence_storage,
        validate_evidence_signature,
    )
    from .historical_datasets import (
        SCHEMA_VERSION as HISTORICAL_SCHEMA_VERSION,
        build_heatwave_ml_features_from_rows,
        validate_and_normalize_historical_record,
    )
    from .ingestion.geo import (
        canonical_district_name,
        canonical_state_name,
        district_match_candidates,
        get_adm_centroid,
        get_india_geography_hierarchy,
        haversine_km,
        state_match_candidates,
    )
    from .ingestion.models import ALL_HAZARD_TYPES, AdapterResult, DATA_CLASSIFICATIONS, STANDARD_SEVERITIES
    from .mongo_migration import TABLE_COLLECTION_SPECS
    from .mongo_operations_repository import (
        MongoOperationsRepository,
        _ci_contains_regex,
        _ci_in_regex,
        _is_incident_id_duplicate,
    )
    from .notification_providers import (
        InAppDeliveryProvider,
        SMTPMailDeliveryProvider,
        UnconfiguredExternalProvider,
    )
    from .operations_repository import (
        ConflictError,
        ForbiddenError,
        NotFoundError,
        TIMEZONE,
        ValidationError,
        _clean_required_text,
        _now_ist_iso,
        _validate_enum,
    )
    from .platform_repository import (
        ALLOWED_EVIDENCE_EXTENSIONS,
        ALLOWED_TASK_TRANSITIONS,
        AUTHORITY_ACTION_STATUSES,
        AUTHORITY_VERIFICATION_BADGES,
        EVIDENCE_DIR,
        HAZARD_SLUG_MAP,
        MAX_EVIDENCE_BYTES,
        RESOURCE_STATUSES,
        RESOURCE_TYPES,
        TASK_PRIORITIES,
        TASK_STATUSES,
        _SEVERITY_RANK,
    )
except ImportError:
    from evidence_storage import (
        EvidenceObject,
        EvidenceStorageBackend,
        LocalEvidenceStorage,
        build_evidence_storage,
        validate_evidence_signature,
    )
    from historical_datasets import (
        SCHEMA_VERSION as HISTORICAL_SCHEMA_VERSION,
        build_heatwave_ml_features_from_rows,
        validate_and_normalize_historical_record,
    )
    from ingestion.geo import (
        canonical_district_name,
        canonical_state_name,
        district_match_candidates,
        get_adm_centroid,
        get_india_geography_hierarchy,
        haversine_km,
        state_match_candidates,
    )
    from ingestion.models import ALL_HAZARD_TYPES, AdapterResult, DATA_CLASSIFICATIONS, STANDARD_SEVERITIES
    from mongo_migration import TABLE_COLLECTION_SPECS
    from mongo_operations_repository import (
        MongoOperationsRepository,
        _ci_contains_regex,
        _ci_in_regex,
        _is_incident_id_duplicate,
    )
    from notification_providers import (
        InAppDeliveryProvider,
        SMTPMailDeliveryProvider,
        UnconfiguredExternalProvider,
    )
    from operations_repository import (
        ConflictError,
        ForbiddenError,
        NotFoundError,
        TIMEZONE,
        ValidationError,
        _clean_required_text,
        _now_ist_iso,
        _validate_enum,
    )
    from platform_repository import (
        ALLOWED_EVIDENCE_EXTENSIONS,
        ALLOWED_TASK_TRANSITIONS,
        AUTHORITY_ACTION_STATUSES,
        AUTHORITY_VERIFICATION_BADGES,
        EVIDENCE_DIR,
        HAZARD_SLUG_MAP,
        MAX_EVIDENCE_BYTES,
        RESOURCE_STATUSES,
        RESOURCE_TYPES,
        TASK_PRIORITIES,
        TASK_STATUSES,
        _SEVERITY_RANK,
    )

try:
    from pymongo import ReturnDocument  # type: ignore[import-not-found]
    from pymongo.errors import DuplicateKeyError, PyMongoError  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    class ReturnDocument:  # type: ignore[no-redef]
        AFTER = True

    class PyMongoError(Exception):  # type: ignore[no-redef]
        pass

    class DuplicateKeyError(PyMongoError):  # type: ignore[no-redef]
        pass


_PHASE1_COLLECTIONS = (
    "geographic_regions",
    "source_registry",
    "ingestion_runs",
    "hazard_events",
    "hazard_observations",
    "historical_weather_observations",
    "unresolved_locations_queue",
    "scheduler_locks",
    "notifications",
)

_PHASE2_COLLECTIONS = (
    "resources",
    "resource_assignments",
    "response_tasks",
    "task_history",
    "field_reports",
    "evidence_metadata",
    "notification_preferences",
    "notification_deliveries",
)

_PHASE3_COLLECTIONS = (
    "authority_actions",
    "authority_action_history",
    "location_registry",
    "model_registry",
    "historical_dataset_versions",
    "historical_hazard_records",
)

logger = logging.getLogger(__name__)


class _ArchiveDuplicateKeyConflict(Exception):
    """Internal sentinel for expected concurrent duplicate-key races during dataset archival."""


class _OutboxDuplicateKeyConflict(Exception):
    """Internal sentinel for expected concurrent duplicate-key races in notification outbox."""


class _IngestionDuplicateKeyConflict(Exception):
    """Internal sentinel for expected concurrent dedup_key/observation_id races during ingestion."""


class _IncidentConvertCollision(Exception):
    """Internal sentinel for concurrent incident_id/_id collision during alert conversion."""

    def __init__(self, next_num: int) -> None:
        super().__init__("incident_id_collision")
        self.next_num = next_num


def _is_expected_ingestion_dedup_error(
    exc: Exception,
    expected_dedup_keys: set[str],
    expected_obs_ids: set[str],
) -> bool:
    """Return True only when DuplicateKeyError was caused by expected dedup_key or observation_id."""
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        key_pattern = details.get("keyPattern") or {}
        key_value = details.get("keyValue") or {}
        if "dedup_key" in key_pattern:
            return (key_value.get("dedup_key") in expected_dedup_keys) if key_value else True
        if "observation_id" in key_pattern:
            return (key_value.get("observation_id") in expected_obs_ids) if key_value else True
        if "_id" in key_pattern and key_value:
            return key_value.get("_id") in expected_obs_ids
        if key_pattern:
            return False
    msg = str(exc)
    if "dedup_key" in msg or "observation_id" in msg:
        return True
    return any(k in msg for k in expected_dedup_keys) or any(o in msg for o in expected_obs_ids)


def _is_expected_outbox_duplicate(exc: Exception, nid: str, expected_dids: set[str]) -> bool:
    """Return True only when DuplicateKeyError matches expected notification/delivery _id or idempotency_key."""
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        key_pattern = details.get("keyPattern") or {}
        key_value = details.get("keyValue") or {}
        if "_id" in key_pattern or "notification_id" in key_pattern or "delivery_id" in key_pattern:
            if key_value:
                val = key_value.get("_id") or key_value.get("notification_id") or key_value.get("delivery_id")
                return val == nid or val in expected_dids
            return True
        if key_pattern:
            return False
    msg = str(exc)
    return nid in msg or any(d in msg for d in expected_dids)


def _is_expected_archive_duplicate(
    exc: Exception,
    ds_id: str,
    expected_dedup_keys: set[str],
    expected_record_ids: set[str],
) -> bool:
    """Return True only when DuplicateKeyError matches expected archival uniqueness keys."""
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        key_pattern = details.get("keyPattern") or {}
        key_value = details.get("keyValue") or {}
        if "dedup_key" in key_pattern:
            return (key_value.get("dedup_key") in expected_dedup_keys) if key_value else True
        if "dataset_version_id" in key_pattern:
            return (key_value.get("dataset_version_id") == ds_id) if key_value else True
        if "_id" in key_pattern:
            if key_value:
                val = key_value.get("_id")
                return val == ds_id or val in expected_record_ids
            return True
        if key_pattern:
            return False
    msg = str(exc)
    if ds_id in msg or "dedup_key" in msg or "dataset_version_id" in msg:
        return True
    if any(k in msg for k in expected_dedup_keys) or any(r in msg for r in expected_record_ids):
        return True
    return False


def _strip_mongo_id(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    out = dict(doc)
    out.pop("_id", None)
    return out


class MongoPlatformRepository:
    """MongoDB-backed platform repository matching PlatformRepository (Phase 1: 19 methods)."""

    _CORRELATION_FAMILIES = (
        frozenset(("Earthquake", "Tsunami")),
        frozenset(("Flood", "Severe Storm", "Cyclone", "Landslide")),
        frozenset(("Heatwave", "Drought")),
        frozenset(("Forest Fire",)),
    )

    def __init__(
        self,
        ops_repo: MongoOperationsRepository,
        evidence_dir: Path | None = None,
        evidence_storage: EvidenceStorageBackend | None = None,
        ensure_indexes: bool = True,
    ) -> None:
        self.ops = ops_repo
        self.db = ops_repo.db
        self.evidence_dir = Path(evidence_dir) if evidence_dir is not None else EVIDENCE_DIR
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.evidence_storage: EvidenceStorageBackend = (
            evidence_storage
            if evidence_storage is not None
            else build_evidence_storage(self.evidence_dir, force_local=(evidence_dir is not None))
        )
        if ensure_indexes:
            self._ensure_indexes()

    def _ensure_indexes(self) -> None:
        try:
            for coll_name in (*_PHASE1_COLLECTIONS, *_PHASE2_COLLECTIONS, *_PHASE3_COLLECTIONS):
                spec = TABLE_COLLECTION_SPECS.get(coll_name, {})
                coll = self.db[coll_name]
                seen: set[tuple[tuple[str, int], ...]] = set()
                for uidx_fields in spec.get("unique_indexes", []):
                    key_tuple = tuple(uidx_fields)
                    if key_tuple not in seen:
                        coll.create_index(uidx_fields, unique=True)
                        seen.add(key_tuple)
                for idx_fields in spec.get("indexes", []):
                    key_tuple = tuple(idx_fields)
                    if key_tuple not in seen:
                        coll.create_index(idx_fields)
                        seen.add(key_tuple)
            self.db["unresolved_locations_queue"].create_index([("id", 1)])
            self.db["resource_assignments"].create_index([("id", 1)])
            self.db["task_history"].create_index([("id", 1)])
            self.db["hazard_events"].create_index([("event_id", 1)], unique=True)
            self.db["source_registry"].create_index([("source_id", 1)], unique=True)
        except PyMongoError as exc:
            raise RuntimeError(f"MongoDB platform index setup failed ({type(exc).__name__}).") from None

    @classmethod
    def _hazards_correlate(cls, h1: str, h2: str) -> bool:
        if h1 == h2:
            return True
        return any(h1 in fam and h2 in fam for fam in cls._CORRELATION_FAMILIES)

    @staticmethod
    def _parse_iso_dt(raw: str | None) -> datetime | None:
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=TIMEZONE)
        except ValueError:
            return None

    @classmethod
    def _classify_ingested_event_freshness(
        cls,
        raw_class: str,
        published_at: str | None,
        valid_until: str | None,
        now_dt: datetime,
    ) -> str:
        if raw_class in ("DEMO", "HISTORICAL", "STALE"):
            return raw_class
        exp_dt = cls._parse_iso_dt(valid_until)
        if exp_dt is not None and exp_dt < now_dt:
            return "STALE"
        pub_dt = cls._parse_iso_dt(published_at)
        if pub_dt is not None and (now_dt - pub_dt) > timedelta(days=14):
            return "HISTORICAL"
        return raw_class

    def _insert_notification(
        self,
        notification_type: str,
        title: str,
        message: str,
        recipient_user_id: str | None = None,
        recipient_role: str | None = None,
        recipient_department: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        session: Any | None = None,
        notification_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        nid = notification_id or f"NTF-{uuid.uuid4().hex[:10].upper()}"
        now = _now_ist_iso()
        doc: dict[str, Any] = {
            "_id": nid,
            "notification_id": nid,
            "notification_type": notification_type,
            "title": title[:160],
            "message": message[:500],
            "recipient_user_id": recipient_user_id,
            "recipient_role": recipient_role,
            "recipient_department": recipient_department,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "is_read": 0,
            "read_at": None,
            "channel": "IN_APP",
            "created_at": now,
        }
        if idempotency_key is not None:
            doc["idempotency_key"] = idempotency_key
        self.db["notifications"].insert_one(doc, session=session)
        return nid

    def _correlate_event(
        self,
        event_id: str,
        hazard_type: str,
        source_id: str,
        published_at: str | None,
        latitude: float | None,
        longitude: float | None,
        state: str | None,
        session: Any | None = None,
    ) -> None:
        """Link independent cross-source bulletins spatially/temporally without merging records."""
        ev_dt = self._parse_iso_dt(published_at)
        candidates = list(
            self.db["hazard_events"].find(
                {
                    "event_id": {"$ne": event_id},
                    "source_id": {"$ne": source_id},
                    "data_classification": {"$ne": "DEMO"},
                },
                session=session,
            )
        )
        candidates.sort(
            key=lambda d: d.get("published_at") or d.get("ingested_at") or "",
            reverse=True,
        )
        candidates = candidates[:120]

        matched_ids: list[str] = []
        matched_sources: set[str] = {source_id}
        chosen_group_id: str | None = None

        for cand in candidates:
            if not self._hazards_correlate(hazard_type, cand["hazard_type"]):
                continue
            cand_dt = self._parse_iso_dt(cand.get("published_at"))
            if ev_dt and cand_dt and abs((ev_dt - cand_dt).total_seconds()) > 24 * 3600:
                continue

            spatial_match = False
            if (
                latitude is not None
                and longitude is not None
                and cand.get("latitude") is not None
                and cand.get("longitude") is not None
            ):
                if haversine_km(latitude, longitude, float(cand["latitude"]), float(cand["longitude"])) <= 150.0:
                    spatial_match = True
            elif state and cand.get("state") and state.strip().lower() == str(cand["state"]).strip().lower():
                spatial_match = True

            if spatial_match:
                matched_ids.append(cand["event_id"])
                matched_sources.add(cand["source_id"])
                if not chosen_group_id and cand.get("correlation_group_id"):
                    chosen_group_id = cand["correlation_group_id"]

        if not matched_ids:
            return

        group_id = chosen_group_id or f"COR-{uuid.uuid4().hex[:10].upper()}"
        note = (
            f"Correlated across {len(matched_sources)} sources "
            f"({', '.join(sorted(matched_sources))}) within <=150 km / <=24h window. Records kept distinct."
        )
        all_group = [event_id, *matched_ids]
        self.db["hazard_events"].update_many(
            {"event_id": {"$in": all_group}},
            {"$set": {"correlation_group_id": group_id, "correlation_note": note}},
            session=session,
        )

    # ------------------------------------------------------------------
    # Geography & Sources (12 methods)
    # ------------------------------------------------------------------

    def list_regions(self, level: str | None = None, state: str | None = None) -> list[dict[str, Any]]:
        filt: dict[str, Any] = {}
        if level:
            filt["level"] = level.strip().upper()
        if state:
            filt["state"] = {"$regex": f"^{re.escape(state.strip())}$", "$options": "i"}
        docs = list(
            self.db["geographic_regions"].find(filt).sort([("level", 1), ("state", 1), ("name", 1)])
        )
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def list_sources(self) -> list[dict[str, Any]]:
        self.refresh_staleness_and_expiry()
        docs = list(self.db["source_registry"].find({}).sort([("source_id", 1)]))
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def list_ingestion_runs(self, source_id: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        filt: dict[str, Any] = {"source_id": source_id} if source_id else {}
        lim = max(1, min(int(limit), 100))
        docs = list(self.db["ingestion_runs"].find(filt).sort([("started_at", -1)]).limit(lim))
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def persist_ingestion_result(
        self,
        run_id: str,
        started_at: str,
        finished_at: str,
        result: AdapterResult,
        attempts: int = 1,
        duration_ms: int | None = None,
        trigger_mode: str = "MANUAL",
    ) -> dict[str, int]:
        now_dt = datetime.now(TIMEZONE)
        now = now_dt.isoformat(timespec="seconds")
        expected_dedup_keys = {ev.dedup_key for ev in result.events}
        expected_obs_ids = {obs["observation_id"] for obs in (getattr(result, "observations", None) or [])}

        def _tx(session: Any) -> dict[str, int]:
            inserted = 0
            updated = 0
            duplicates = 0
            alerts_created = 0

            src_row = self.db["source_registry"].find_one(
                {"source_id": result.source_id},
                session=session,
            )
            if src_row is None:
                raise NotFoundError(f"Source '{result.source_id}' not found in registry.")

            hazard_events = self.db["hazard_events"]
            alerts_coll = self.db["alerts"]

            for ev in result.events:
                effective_class = self._classify_ingested_event_freshness(
                    ev.data_classification,
                    ev.published_at,
                    ev.valid_until,
                    now_dt,
                )
                geo_prec = getattr(ev, "geographic_precision", "COORDINATE_POINT") or "COORDINATE_POINT"
                dkey = ev.dedup_key
                existing = hazard_events.find_one({"dedup_key": dkey}, session=session)

                if existing is not None:
                    changed = (
                        existing.get("title") != ev.title
                        or existing.get("description") != ev.description
                        or existing.get("severity") != ev.severity
                        or existing.get("valid_until") != ev.valid_until
                        or existing.get("geo_verification_status") != ev.geo_verification_status
                        or existing.get("data_classification") != effective_class
                    )
                    if changed:
                        hazard_events.update_one(
                            {"event_id": existing["event_id"]},
                            {
                                "$set": {
                                    "title": ev.title,
                                    "description": ev.description,
                                    "severity": ev.severity,
                                    "original_severity": ev.original_severity,
                                    "valid_until": ev.valid_until,
                                    "latitude": ev.latitude,
                                    "longitude": ev.longitude,
                                    "state": ev.state,
                                    "district": ev.district,
                                    "geo_verification_status": ev.geo_verification_status,
                                    "geographic_precision": geo_prec,
                                    "source_confidence": ev.source_confidence,
                                    "raw_payload_excerpt": ev.raw_payload_excerpt,
                                    "updated_at": now,
                                    "ingested_at": now,
                                    "data_classification": effective_class,
                                }
                            },
                            session=session,
                        )
                        if existing.get("linked_alert_id"):
                            alerts_coll.update_one(
                                {"alert_id": existing["linked_alert_id"]},
                                {
                                    "$set": {
                                        "title": ev.title,
                                        "description": ev.description,
                                        "severity": ev.severity,
                                        "original_severity": ev.original_severity,
                                        "valid_until": ev.valid_until,
                                        "state": ev.state,
                                        "district": ev.district,
                                        "latitude": ev.latitude,
                                        "longitude": ev.longitude,
                                        "data_classification": effective_class,
                                        "updated_at": now,
                                    }
                                },
                                session=session,
                            )
                        updated += 1
                    else:
                        hazard_events.update_one(
                            {"event_id": existing["event_id"]},
                            {"$set": {"ingested_at": now}},
                            session=session,
                        )
                        duplicates += 1
                    continue

                event_id = f"EVT-{uuid.uuid4().hex[:12].upper()}"
                alert_id = f"ALT-{uuid.uuid4().hex[:10].upper()}"
                is_demo = 1 if effective_class == "DEMO" else 0

                try:
                    hazard_events.insert_one(
                        {
                            "_id": event_id,
                            "event_id": event_id,
                            "hazard_type": ev.hazard_type,
                            "title": ev.title,
                            "description": ev.description,
                            "severity": ev.severity,
                            "original_severity": ev.original_severity,
                            "issuing_authority": ev.issuing_authority,
                            "source_id": ev.source_id,
                            "source_name": ev.source_name,
                            "source_url": ev.source_url,
                            "source_event_id": ev.source_event_id,
                            "published_at": ev.published_at,
                            "updated_at": now,
                            "valid_from": ev.valid_from,
                            "valid_until": ev.valid_until,
                            "latitude": ev.latitude,
                            "longitude": ev.longitude,
                            "state": ev.state,
                            "district": ev.district,
                            "location_description": ev.location_description,
                            "data_classification": effective_class,
                            "verification_status": ev.verification_status,
                            "ingested_at": now,
                            "raw_reference": ev.raw_reference,
                            "dedup_key": dkey,
                            "linked_alert_id": None,
                            "geo_verification_status": ev.geo_verification_status,
                            "geographic_precision": geo_prec,
                            "source_confidence": ev.source_confidence,
                            "raw_payload_excerpt": ev.raw_payload_excerpt,
                        },
                        session=session,
                    )
                except DuplicateKeyError as exc:
                    if _is_expected_ingestion_dedup_error(exc, expected_dedup_keys, set()):
                        raise _IngestionDuplicateKeyConflict("dedup_key") from None
                    raise

                if ev.state is None and ev.geo_verification_status in (
                    "COORDINATES_MISSING",
                    "UNATTRIBUTED",
                    "UNVERIFIED_CENTROID",
                ):
                    qid = self.ops._next_sequence(
                        "unresolved_locations_queue",
                        "unresolved_locations_queue",
                        session=session,
                    )
                    self.db["unresolved_locations_queue"].insert_one(
                        {
                            "_id": qid,
                            "id": qid,
                            "source_id": ev.source_id,
                            "source_event_id": ev.source_event_id,
                            "source_location_text": ev.location_description,
                            "latitude": ev.latitude,
                            "longitude": ev.longitude,
                            "hazard_type": ev.hazard_type,
                            "reason": f"Geographic status {ev.geo_verification_status}: no reliable State/District match.",
                            "recorded_at": now,
                        },
                        session=session,
                    )

                should_emit_alert = bool(getattr(ev, "emit_alert", True)) and effective_class != "HISTORICAL"
                if should_emit_alert and ev.source_id == "SRC-NASA-FIRMS":
                    ev_day = (ev.published_at or now)[:10]
                    firms_filt: dict[str, Any] = {
                        "source": ev.source_name,
                        "hazard_category": ev.hazard_type,
                        "created_at": {"$regex": f"^{re.escape(ev_day)}"},
                        "alert_status": {"$nin": ["Resolved", "Expired"]},
                        "state": {"$in": [None, ""]} if not ev.state else ev.state,
                        "district": {"$in": [None, ""]} if not ev.district else ev.district,
                    }
                    existing_alert = alerts_coll.find_one(firms_filt, session=session)
                    if existing_alert is not None:
                        hazard_events.update_one(
                            {"event_id": event_id},
                            {"$set": {"linked_alert_id": existing_alert["alert_id"]}},
                            session=session,
                        )
                        should_emit_alert = False

                if should_emit_alert:
                    alerts_coll.insert_one(
                        {
                            "_id": alert_id,
                            "alert_id": alert_id,
                            "hazard_category": ev.hazard_type,
                            "title": ev.title,
                            "description": ev.description,
                            "affected_location": ev.location_description,
                            "severity": ev.severity,
                            "source": ev.source_name,
                            "is_demo": is_demo,
                            "created_at": ev.published_at or now,
                            "alert_status": "New",
                            "officer_review_status": "Pending Review",
                            "reviewed_by": None,
                            "reviewed_by_user_id": None,
                            "reviewed_at": None,
                            "review_reason": None,
                            "operational_response_active": 0,
                            "updated_at": now,
                            "review_auth_verified": 0,
                            "event_id": event_id,
                            "state": ev.state,
                            "district": ev.district,
                            "latitude": ev.latitude,
                            "longitude": ev.longitude,
                            "original_severity": ev.original_severity,
                            "issuing_authority": ev.issuing_authority,
                            "valid_until": ev.valid_until,
                            "is_expired": 0,
                            "data_classification": effective_class,
                        },
                        session=session,
                    )
                    hazard_events.update_one(
                        {"event_id": event_id},
                        {"$set": {"linked_alert_id": alert_id}},
                        session=session,
                    )
                    self._insert_notification(
                        notification_type="NEW_ALERT_AWAITING_REVIEW",
                        title=f"New {ev.hazard_type} alert awaiting officer review",
                        message=f"{ev.title} ({ev.location_description}) from {ev.issuing_authority}.",
                        recipient_role="DISASTER_MANAGEMENT_OFFICER",
                        entity_type="alert",
                        entity_id=alert_id,
                        session=session,
                    )
                    alerts_created += 1

                self._correlate_event(
                    event_id=event_id,
                    hazard_type=ev.hazard_type,
                    source_id=ev.source_id,
                    published_at=ev.published_at or now,
                    latitude=ev.latitude,
                    longitude=ev.longitude,
                    state=ev.state,
                    session=session,
                )
                inserted += 1

            obs_list = getattr(result, "observations", None) or []
            obs_coll = self.db["hazard_observations"]
            for obs in obs_list:
                existing_obs = obs_coll.find_one({"observation_id": obs["observation_id"]}, session=session)
                if existing_obs is not None:
                    obs_changed = (
                        existing_obs.get("metric_value") != obs.get("metric_value")
                        or existing_obs.get("metric_text") != obs.get("metric_text")
                        or existing_obs.get("valid_until") != obs.get("valid_until")
                        or existing_obs.get("data_classification") != obs.get("data_classification", "LIVE")
                    )
                    if obs_changed:
                        obs_coll.update_one(
                            {"observation_id": obs["observation_id"]},
                            {
                                "$set": {
                                    "metric_value": obs.get("metric_value"),
                                    "metric_text": obs.get("metric_text"),
                                    "unit": obs.get("unit"),
                                    "retrieved_at": now,
                                    "valid_from": obs.get("valid_from"),
                                    "valid_until": obs.get("valid_until"),
                                    "data_classification": obs.get("data_classification", "LIVE"),
                                    "quality_status": obs.get("quality_status", "VERIFIED"),
                                    "methodology_note": obs.get("methodology_note"),
                                }
                            },
                            session=session,
                        )
                        updated += 1
                    else:
                        obs_coll.update_one(
                            {"observation_id": obs["observation_id"]},
                            {"$set": {"retrieved_at": now}},
                            session=session,
                        )
                        duplicates += 1
                else:
                    try:
                        obs_coll.insert_one(
                            {
                                "_id": obs["observation_id"],
                                "observation_id": obs["observation_id"],
                                "source_id": result.source_id,
                                "hazard_type": obs["hazard_type"],
                                "observation_type": obs["observation_type"],
                                "canonical_location_id": obs.get("canonical_location_id"),
                                "source_location_name": obs["source_location_name"],
                                "state": obs.get("state"),
                                "district": obs.get("district"),
                                "latitude": obs.get("latitude"),
                                "longitude": obs.get("longitude"),
                                "distance_km": None,
                                "geographic_precision": obs.get("geographic_precision", "BASIN_NODE"),
                                "metric_name": obs["metric_name"],
                                "metric_value": obs.get("metric_value"),
                                "metric_text": obs.get("metric_text"),
                                "unit": obs.get("unit"),
                                "observed_at": obs["observed_at"],
                                "retrieved_at": now,
                                "valid_from": obs.get("valid_from"),
                                "valid_until": obs.get("valid_until"),
                                "data_classification": obs.get("data_classification", "LIVE"),
                                "quality_status": obs.get("quality_status", "VERIFIED"),
                                "methodology_note": obs.get("methodology_note"),
                                "created_at": now,
                            },
                            session=session,
                        )
                    except DuplicateKeyError as exc:
                        if _is_expected_ingestion_dedup_error(exc, set(), expected_obs_ids):
                            raise _IngestionDuplicateKeyConflict("observation_id") from None
                        raise
                    inserted += 1

            weather_obs_list = getattr(result, "weather_observations", None) or []
            weather_coll = self.db["historical_weather_observations"]
            weather_inserted = 0
            weather_duplicates = 0
            for wobs in weather_obs_list:
                wdoc = {
                    "_id": wobs["weather_obs_id"],
                    "weather_obs_id": wobs["weather_obs_id"],
                    "source_id": result.source_id,
                    "location_id": wobs["location_id"],
                    "location_name": wobs["location_name"],
                    "state": wobs.get("state"),
                    "district": wobs.get("district"),
                    "latitude": float(wobs["latitude"]),
                    "longitude": float(wobs["longitude"]),
                    "observed_date": wobs["observed_date"],
                    "timezone": wobs.get("timezone", "Asia/Kolkata"),
                    "temperature_2m_max": float(wobs["temperature_2m_max"]),
                    "temperature_2m_min": float(wobs["temperature_2m_min"]),
                    "temperature_2m_mean": float(wobs["temperature_2m_mean"]),
                    "relative_humidity_2m_mean": float(wobs["relative_humidity_2m_mean"]),
                    "wind_speed_10m_max": float(wobs["wind_speed_10m_max"]),
                    "shortwave_radiation_sum": float(wobs["shortwave_radiation_sum"]),
                    "precipitation_sum": float(wobs["precipitation_sum"]) if wobs.get("precipitation_sum") is not None else None,
                    "temperature_unit": wobs.get("temperature_unit", "°C"),
                    "humidity_unit": wobs.get("humidity_unit", "%"),
                    "wind_speed_unit": wobs.get("wind_speed_unit", "km/h"),
                    "radiation_unit": wobs.get("radiation_unit", "MJ/m²"),
                    "precipitation_unit": wobs.get("precipitation_unit", "mm"),
                    "data_classification": wobs.get("data_classification", "HISTORICAL"),
                    "quality_status": wobs.get("quality_status", "VERIFIED"),
                    "provider_name": wobs.get("provider_name", "Open-Meteo Historical Weather API (ERA5)"),
                    "api_endpoint": wobs["api_endpoint"],
                    "is_forecast": int(wobs.get("is_forecast", 0)),
                    "retrieved_at": wobs.get("retrieved_at", now),
                    "created_at": now,
                }
                wres = weather_coll.update_one(
                    {"weather_obs_id": wobs["weather_obs_id"]},
                    {"$setOnInsert": wdoc},
                    upsert=True,
                    session=session,
                )
                if getattr(wres, "upserted_id", None) is not None or getattr(wres, "matched_count", 0) == 0:
                    weather_inserted += 1
                else:
                    weather_duplicates += 1

            inserted += weather_inserted
            duplicates += weather_duplicates

            if weather_obs_list or result.source_id == "SRC-OPENMETEO-WEATHER":
                total_records = weather_coll.count_documents({"source_id": result.source_id}, session=session)
            else:
                events_total = hazard_events.count_documents({"source_id": result.source_id}, session=session)
                obs_total = obs_coll.count_documents({"source_id": result.source_id}, session=session)
                total_records = events_total + obs_total

            last_success = now if result.status in ("CONNECTED", "DEGRADED") else src_row.get("last_success_at")
            last_err_at = now if result.status in ("FAILED", "DEGRADED") else src_row.get("last_error_at")
            latest_ev = result.latest_event_at or src_row.get("latest_event_at")

            self.db["source_registry"].update_one(
                {"source_id": result.source_id},
                {
                    "$set": {
                        "config_status": result.status,
                        "last_attempted_at": finished_at,
                        "last_success_at": last_success,
                        "last_error_at": last_err_at,
                        "latest_event_at": latest_ev,
                        "records_ingested": int(total_records),
                        "last_error": result.error_message,
                        "last_duration_ms": duration_ms,
                    }
                },
                session=session,
            )
            self.db["ingestion_runs"].insert_one(
                {
                    "_id": run_id,
                    "run_id": run_id,
                    "source_id": result.source_id,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "status": result.status,
                    "fetched_count": len(result.events) + len(obs_list) + len(weather_obs_list),
                    "inserted_count": inserted,
                    "updated_count": updated,
                    "duplicate_count": duplicates,
                    "error_message": result.error_message,
                    "attempts": int(attempts),
                    "duration_ms": duration_ms,
                    "trigger_mode": trigger_mode,
                },
                session=session,
            )
            return {
                "inserted": inserted,
                "updated": updated,
                "duplicates": duplicates,
                "alerts_created": alerts_created,
            }

        max_attempts = 4
        for attempt in range(max_attempts):
            try:
                return self.ops._run_in_transaction("Ingestion persistence transaction failed", _tx)
            except _IngestionDuplicateKeyConflict:
                if attempt + 1 >= max_attempts:
                    raise RuntimeError(
                        "Ingestion persistence failed after concurrent dedup_key retries (DuplicateKeyError)."
                    ) from None
        raise RuntimeError("Ingestion persistence failed after concurrent dedup_key retries.")

    def refresh_staleness_and_expiry(self) -> None:
        """Independently idempotent staleness/expiry sweep across sources, alerts, and hazard_events."""
        now_dt = datetime.now(TIMEZONE)
        now_iso = now_dt.isoformat(timespec="seconds")

        for src in list(self.db["source_registry"].find({"config_status": "CONNECTED"})):
            if src.get("last_success_at"):
                try:
                    last_ok = datetime.fromisoformat(src["last_success_at"])
                    age_min = (now_dt - last_ok).total_seconds() / 60.0
                    if age_min > src["freshness_threshold_minutes"]:
                        upd_res = self.db["source_registry"].update_one(
                            {
                                "source_id": src["source_id"],
                                "config_status": "CONNECTED",
                                "last_success_at": src["last_success_at"],
                            },
                            {"$set": {"config_status": "STALE"}},
                        )
                        if getattr(upd_res, "matched_count", 0) == 1:
                            self.db["hazard_events"].update_many(
                                {"source_id": src["source_id"], "data_classification": "LIVE"},
                                {"$set": {"data_classification": "STALE"}},
                            )
                except ValueError:
                    pass

        for row in list(
            self.db["alerts"].find(
                {
                    "valid_until": {"$ne": None},
                    "alert_status": {"$nin": ["Resolved", "Expired"]},
                }
            )
        ):
            try:
                exp_dt = datetime.fromisoformat(row["valid_until"])
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=TIMEZONE)
                if exp_dt < now_dt:
                    self.db["alerts"].update_one(
                        {"alert_id": row["alert_id"]},
                        {"$set": {"alert_status": "Expired", "is_expired": 1, "updated_at": now_iso}},
                    )
            except ValueError:
                pass

        for row in list(self.db["hazard_events"].find({"data_classification": "LIVE"})):
            try:
                if row.get("valid_until"):
                    exp_dt = datetime.fromisoformat(row["valid_until"])
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=TIMEZONE)
                    if exp_dt < now_dt:
                        self.db["hazard_events"].update_one(
                            {"event_id": row["event_id"]},
                            {"$set": {"data_classification": "STALE"}},
                        )
                        self.db["alerts"].update_many(
                            {"event_id": row["event_id"], "is_demo": {"$in": [0, False, None]}},
                            {"$set": {"data_classification": "STALE"}},
                        )
                        continue
                if row.get("published_at"):
                    pub_dt = self._parse_iso_dt(row["published_at"])
                    if pub_dt is not None and (now_dt - pub_dt) > timedelta(days=14):
                        self.db["hazard_events"].update_one(
                            {"event_id": row["event_id"]},
                            {"$set": {"data_classification": "HISTORICAL"}},
                        )
                        self.db["alerts"].update_many(
                            {"event_id": row["event_id"], "is_demo": {"$in": [0, False, None]}},
                            {"$set": {"data_classification": "HISTORICAL"}},
                        )
            except ValueError:
                pass

    def list_hazard_events(
        self,
        hazard_type: str | None = None,
        severity: str | None = None,
        classification: str | None = None,
        state: str | None = None,
        district: str | None = None,
        source_id: str | None = None,
        hours: int | None = None,
        query: str | None = None,
        geo_verification_status: str | None = None,
        inside_india_only: bool = False,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        and_clauses: list[dict[str, Any]] = []
        if hazard_type:
            and_clauses.append({"hazard_type": _validate_enum(hazard_type, ALL_HAZARD_TYPES, "hazard_type")})
        if severity:
            and_clauses.append({"severity": _validate_enum(severity, STANDARD_SEVERITIES, "severity")})
        if classification:
            and_clauses.append({"data_classification": _validate_enum(classification, DATA_CLASSIFICATIONS, "classification")})
        if geo_verification_status:
            and_clauses.append({"geo_verification_status": geo_verification_status.strip().upper()})
        if inside_india_only:
            and_clauses.append({"geo_verification_status": {"$ne": "OUTSIDE_INDIA"}})
        if state and state.strip():
            and_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
        if district and district.strip():
            and_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
        if source_id:
            and_clauses.append({"source_id": source_id.strip()})
        if hours is not None and hours > 0:
            cutoff = (datetime.now(TIMEZONE) - timedelta(hours=int(hours))).isoformat(timespec="seconds")
            and_clauses.append(
                {
                    "$or": [
                        {"published_at": {"$gte": cutoff}},
                        {"published_at": None, "ingested_at": {"$gte": cutoff}},
                    ]
                }
            )
        if query and query.strip():
            rx = _ci_contains_regex(query)
            and_clauses.append({"$or": [{"title": rx}, {"description": rx}, {"location_description": rx}]})

        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        page_num = max(1, int(page))
        size_num = max(1, min(int(page_size), 200))
        offset = (page_num - 1) * size_num

        total = int(self.db["hazard_events"].count_documents(filt))
        docs = list(
            self.db["hazard_events"]
            .find(filt)
            .sort([("published_at", -1), ("ingested_at", -1), ("event_id", 1)])
            .skip(offset)
            .limit(size_num)
        )
        paged = [_strip_mongo_id(d) for d in docs]

        return {
            "total": int(total),
            "page": page_num,
            "page_size": size_num,
            "events": paged,
        }

    def get_hazard_event(self, event_id: str) -> dict[str, Any]:
        cleaned_id = _clean_required_text(event_id, "event_id", min_len=3, max_len=40)
        doc = self.db["hazard_events"].find_one({"event_id": cleaned_id})
        if doc is None:
            raise NotFoundError(f"Hazard event '{cleaned_id}' not found.")
        event = _strip_mongo_id(doc)
        assert event is not None

        related_incidents: list[dict[str, Any]] = []
        if event.get("linked_alert_id"):
            for inc in self.db["incidents"].find(
                {"linked_alert_id": event["linked_alert_id"]},
                {"_id": 0, "incident_id": 1, "title": 1, "hazard_category": 1, "severity": 1, "status": 1, "location": 1},
            ):
                related_incidents.append(dict(inc))
        event["related_incidents"] = related_incidents

        correlated: list[dict[str, Any]] = []
        if event.get("correlation_group_id"):
            c_docs = list(
                self.db["hazard_events"].find(
                    {"correlation_group_id": event["correlation_group_id"], "event_id": {"$ne": cleaned_id}},
                    {
                        "_id": 0,
                        "event_id": 1,
                        "source_id": 1,
                        "source_name": 1,
                        "hazard_type": 1,
                        "title": 1,
                        "severity": 1,
                        "original_severity": 1,
                        "published_at": 1,
                        "state": 1,
                        "district": 1,
                        "ingested_at": 1,
                    },
                )
            )
            c_docs.sort(key=lambda d: d.get("published_at") or d.get("ingested_at") or "", reverse=True)
            for c in c_docs:
                c.pop("ingested_at", None)
                correlated.append(c)
        event["correlated_events"] = correlated
        return event

    def get_geographic_summary(
        self,
        classification: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> dict[str, Any]:
        and_clauses: list[dict[str, Any]] = []
        if classification:
            and_clauses.append({"data_classification": _validate_enum(classification, DATA_CLASSIFICATIONS, "classification")})
        if state and state.strip():
            and_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
        if district and district.strip():
            and_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}

        all_events = list(self.db["hazard_events"].find({}))
        by_class: dict[str, int] = {}
        for ev in all_events:
            cls_val = ev.get("data_classification")
            if cls_val:
                by_class[cls_val] = by_class.get(cls_val, 0) + 1

        filtered_events = list(self.db["hazard_events"].find(filt)) if filt else all_events
        haz_counts: dict[str, int] = {}
        sev_counts: dict[str, int] = {}
        st_counts: dict[str, int] = {}
        for ev in filtered_events:
            ht = ev.get("hazard_type")
            if ht is not None:
                haz_counts[ht] = haz_counts.get(ht, 0) + 1
            sv = ev.get("severity")
            if sv is not None:
                sev_counts[sv] = sev_counts.get(sv, 0) + 1
            st = ev.get("state") or "Unmapped / All-India"
            st_counts[st] = st_counts.get(st, 0) + 1

        by_hazard = [{"hazard_type": k, "count": v} for k, v in sorted(haz_counts.items(), key=lambda kv: -kv[1])]
        by_severity = [{"severity": k, "count": v} for k, v in sev_counts.items()]
        by_state = [{"state": k, "count": v} for k, v in sorted(st_counts.items(), key=lambda kv: -kv[1])]

        pending_reviews = self.db["alerts"].count_documents(
            {"officer_review_status": {"$in": ["Pending Review", "Under Review"]}}
        )
        active_incidents = self.db["incidents"].count_documents({"status": {"$nin": ["Resolved", "Closed"]}})
        demo_alert_count = self.db["alerts"].count_documents({"is_demo": {"$in": [1, True]}})
        live_alert_count = self.db["alerts"].count_documents({"is_demo": {"$in": [0, False, None]}})

        sources = [
            {
                "source_id": s["source_id"],
                "source_name": s["source_name"],
                "config_status": s["config_status"],
                "last_success_at": s.get("last_success_at"),
                "records_ingested": s.get("records_ingested", 0),
            }
            for s in self.db["source_registry"].find({}).sort([("source_id", 1)])
        ]

        return {
            "classification_filter": classification or "ALL",
            "state_filter": state,
            "district_filter": district,
            "counts_by_classification": {
                "LIVE": by_class.get("LIVE", 0),
                "HISTORICAL": by_class.get("HISTORICAL", 0),
                "DEMO": by_class.get("DEMO", 0),
                "UNVERIFIED": by_class.get("UNVERIFIED", 0),
                "STALE": by_class.get("STALE", 0),
            },
            "alert_counts": {
                "live_alerts": int(live_alert_count),
                "demo_alerts": int(demo_alert_count),
                "pending_officer_reviews": int(pending_reviews),
            },
            "active_incidents": int(active_incidents),
            "by_hazard": by_hazard,
            "by_severity": by_severity,
            "by_state": by_state,
            "sources": sources,
        }

    def list_hazard_observations(
        self,
        hazard_type: str | None = None,
        state: str | None = None,
        district: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        and_clauses: list[dict[str, Any]] = []
        if hazard_type:
            _, resolved = self.resolve_hazard_type(hazard_type)
            and_clauses.append({"hazard_type": resolved})
        if state and state.strip():
            and_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
        if district and district.strip():
            and_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        lim = max(1, min(int(limit), 100))

        src_map = {s["source_id"]: s for s in self.db["source_registry"].find({})}
        docs = list(
            self.db["hazard_observations"].find(filt).sort([("observed_at", -1), ("retrieved_at", -1)])
        )
        out: list[dict[str, Any]] = []
        for d in docs:
            src = src_map.get(d.get("source_id"))
            if src is None:
                continue
            item = _strip_mongo_id(d)
            assert item is not None
            item["source_name"] = src.get("source_name")
            item["authority"] = src.get("authority")
            item["source_url"] = src.get("source_url")
            out.append(item)
            if len(out) >= lim:
                break
        return out

    def list_unresolved_locations(self, limit: int = 50) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 200))
        docs = list(self.db["unresolved_locations_queue"].find({}).sort([("id", -1)]).limit(lim))
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def get_geography_hierarchy(self) -> dict[str, Any]:
        extra = self.list_regions()
        return get_india_geography_hierarchy(extra_regions=extra)

    @staticmethod
    def resolve_hazard_type(slug_or_name: str) -> tuple[str, str]:
        raw = str(slug_or_name or "").strip().lower()
        if raw in HAZARD_SLUG_MAP:
            return raw, HAZARD_SLUG_MAP[raw]
        for slug, display in HAZARD_SLUG_MAP.items():
            if display.lower() == raw:
                return slug, display
        raise NotFoundError(f"Unknown hazard identifier '{slug_or_name}'.")

    # ------------------------------------------------------------------
    # Scheduler Leases, Source Config, Live Stream & System Health (7 methods)
    # ------------------------------------------------------------------

    def acquire_scheduler_lock(self, lock_name: str, owner_id: str, lease_seconds: int = 120) -> bool:
        now_dt = datetime.now(TIMEZONE)
        now_iso = now_dt.isoformat(timespec="seconds")
        exp_iso = (now_dt + timedelta(seconds=max(5, int(lease_seconds)))).isoformat(timespec="seconds")
        locks = self.db["scheduler_locks"]
        try:
            doc = locks.find_one_and_update(
                {
                    "_id": lock_name,
                    "$or": [
                        {"owner_id": owner_id},
                        {"expires_at": {"$lte": now_iso}},
                    ],
                },
                {
                    "$set": {
                        "lock_name": lock_name,
                        "owner_id": owner_id,
                        "expires_at": exp_iso,
                        "last_heartbeat_at": now_iso,
                    },
                    "$setOnInsert": {"acquired_at": now_iso},
                },
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
            return doc is not None
        except DuplicateKeyError:
            return False

    def release_scheduler_lock(self, lock_name: str, owner_id: str) -> None:
        self.db["scheduler_locks"].delete_one({"lock_name": lock_name, "owner_id": owner_id})

    def get_scheduler_lock(self, lock_name: str) -> dict[str, Any] | None:
        doc = self.db["scheduler_locks"].find_one({"lock_name": lock_name})
        return _strip_mongo_id(doc)

    def update_source_config(
        self,
        source_id: str,
        enabled: bool | None = None,
        interval_minutes: int | None = None,
    ) -> dict[str, Any]:
        cleaned_sid = _clean_required_text(source_id, "source_id", min_len=3, max_len=40)
        set_fields: dict[str, Any] = {}
        if enabled is not None:
            set_fields["enabled"] = 1 if bool(enabled) else 0
        if interval_minutes is not None:
            try:
                mins = int(interval_minutes)
            except (TypeError, ValueError) as exc:
                raise ValidationError("retrieval_frequency_minutes must be an integer.") from exc
            if mins < 1 or mins > 1440:
                raise ValidationError("retrieval_frequency_minutes must be between 1 and 1440 minutes.")
            set_fields["retrieval_frequency_minutes"] = mins
        if not set_fields:
            raise ValidationError("Provide enabled or retrieval_frequency_minutes to update.")

        updated = self.db["source_registry"].find_one_and_update(
            {"source_id": cleaned_sid},
            {"$set": set_fields},
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise NotFoundError(f"Source '{cleaned_sid}' not found.")
        return _strip_mongo_id(updated)  # type: ignore[return-value]

    def update_source_schedule_state(
        self,
        source_id: str,
        retry_count: int,
        next_run_at: str | None,
    ) -> None:
        self.db["source_registry"].update_one(
            {"source_id": source_id},
            {"$set": {"retry_count": int(retry_count), "next_run_at": next_run_at}},
        )

    def _max_field(self, coll_name: str, field: str) -> Any:
        doc = self.db[coll_name].find_one({field: {"$ne": None}}, sort=[(field, -1)])
        return doc.get(field) if doc else None

    def get_live_stream_state(self) -> dict[str, Any]:
        now = _now_ist_iso()
        ev_cnt = self.db["hazard_events"].count_documents({})
        ev_max_ing = self._max_field("hazard_events", "ingested_at")
        ev_max_pub = self._max_field("hazard_events", "published_at")

        run_cnt = self.db["ingestion_runs"].count_documents({})
        run_max_fin = self._max_field("ingestion_runs", "finished_at")

        alt_cnt = self.db["alerts"].count_documents({})
        alt_max_upd = self._max_field("alerts", "updated_at")

        inc_cnt = self.db["incidents"].count_documents({})
        inc_max_upd = self._max_field("incidents", "updated_at")

        ntf_cnt = self.db["notifications"].count_documents({})
        ntf_unread = self.db["notifications"].count_documents({"is_read": {"$in": [0, False]}})

        act_cnt = self.db["authority_actions"].count_documents({})
        act_max_upd = self._max_field("authority_actions", "updated_at")

        raw_sig = (
            f"e={ev_cnt}:{ev_max_ing}|"
            f"r={run_cnt}:{run_max_fin}|"
            f"a={alt_cnt}:{alt_max_upd}|"
            f"i={inc_cnt}:{inc_max_upd}|"
            f"n={ntf_cnt}:{ntf_unread}|"
            f"aa={act_cnt}:{act_max_upd}"
        )
        token = hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()[:16]
        return {
            "server_time": now,
            "latest_event_at": ev_max_pub,
            "latest_ingestion_at": run_max_fin,
            "counts": {
                "hazard_events": int(ev_cnt),
                "ingestion_runs": int(run_cnt),
                "alerts": int(alt_cnt),
                "incidents": int(inc_cnt),
                "notifications": int(ntf_cnt),
                "authority_actions": int(act_cnt),
            },
            "change_token": token,
        }

    def get_system_health(self, scheduler: Any | None = None) -> dict[str, Any]:
        """Return live operational health checks for MongoDB, evidence storage, and ingestion."""
        sources_summary: dict[str, int] = {"CONNECTED": 0, "STALE": 0, "DEGRADED": 0, "NOT_CONFIGURED": 0, "FAILED": 0}
        latest_success_at: str | None = None
        mongo_health: dict[str, Any]
        try:
            self.ops.client.admin.command("ping")
            for doc in self.db["source_registry"].find({}):
                st = doc.get("config_status")
                if st:
                    sources_summary[st] = sources_summary.get(st, 0) + 1
            latest_success_at = self._max_field("source_registry", "last_success_at")
            mongo_health = {"status": "HEALTHY", "database": self.ops.db_name}
        except Exception as exc:
            mongo_health = {"status": "UNAVAILABLE", "error": type(exc).__name__}

        storage_health = self.evidence_storage.health_check()
        return {
            "checked_at": _now_ist_iso(),
            "api": {"status": "HEALTHY"},
            "sqlite": {"status": "INACTIVE"},
            "mongodb": mongo_health,
            "evidence_storage": storage_health,
            "ingestion": {
                "latest_success_at": latest_success_at,
                "sources_by_status": sources_summary,
                "scheduler": scheduler.get_status() if scheduler is not None else {"running": False, "mode": "unattached"},
            },
        }

    # ------------------------------------------------------------------
    # Phase 2A: Alert-to-Incident, Resources, Tasks, Field Reports & Evidence
    # ------------------------------------------------------------------

    def convert_alert_to_incident(
        self,
        alert_id: str,
        actor_user: dict[str, Any],
        title: str | None = None,
        description: str | None = None,
        assigned_department: str | None = None,
    ) -> dict[str, Any]:
        if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can convert alerts to incidents.")

        cleaned_dept: str | None = None
        if assigned_department is not None and str(assigned_department).strip():
            cleaned_dept = _clean_required_text(assigned_department, "assigned_department", min_len=2, max_len=80)

        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"
        actor_user_id = actor_user["user_id"]
        now = _now_ist_iso()
        year = datetime.now(TIMEZONE).year
        incidents = self.db["incidents"]
        alerts_coll = self.db["alerts"]
        min_next_num = 1
        max_attempts = 8

        for attempt in range(max_attempts):
            def _tx(session: Any) -> dict[str, Any]:
                alert = alerts_coll.find_one({"alert_id": alert_id}, session=session)
                if alert is None:
                    raise NotFoundError(f"Alert '{alert_id}' not found.")
                if alert.get("officer_review_status") == "Rejected":
                    raise ConflictError("Cannot convert a rejected alert into an operational incident.")

                existing_inc_id = alert.get("converted_incident_id")
                if existing_inc_id:
                    existing_inc = incidents.find_one({"incident_id": existing_inc_id}, session=session)
                    if existing_inc is not None:
                        return _strip_mongo_id(existing_inc)  # type: ignore[return-value]
                existing_linked = incidents.find_one({"linked_alert_id": alert["alert_id"]}, session=session)
                if existing_linked is not None:
                    return _strip_mongo_id(existing_linked)  # type: ignore[return-value]

                cleaned_title = _clean_required_text(title or alert["title"], "title", min_len=3, max_len=160)
                cleaned_location = _clean_required_text(alert["affected_location"], "location", min_len=2, max_len=160)
                cleaned_desc = _clean_required_text(description or alert["description"], "description", min_len=5, max_len=1000)

                next_num = max(min_next_num, int(incidents.count_documents({}, session=session)) + 1)
                while True:
                    inc_id = f"INC-{year}-{next_num:04d}"
                    if incidents.find_one({"incident_id": inc_id}, session=session) is not None:
                        next_num += 1
                        continue
                    break

                claimed_alert = alerts_coll.find_one_and_update(
                    {
                        "alert_id": alert["alert_id"],
                        "officer_review_status": {"$ne": "Rejected"},
                        "converted_incident_id": {"$in": [None, ""]},
                    },
                    {
                        "$set": {
                            "converted_incident_id": inc_id,
                            "converted_at": now,
                            "operational_response_active": 1,
                            "updated_at": now,
                        }
                    },
                    return_document=ReturnDocument.AFTER,
                    session=session,
                )
                if claimed_alert is None:
                    existing_after = incidents.find_one({"linked_alert_id": alert["alert_id"]}, session=session)
                    if existing_after is not None:
                        return _strip_mongo_id(existing_after)  # type: ignore[return-value]
                    raise ConflictError(f"Alert '{alert_id}' cannot be converted in its current state.")

                inc_doc = {
                    "_id": inc_id,
                    "incident_id": inc_id,
                    "hazard_category": alert["hazard_category"],
                    "title": cleaned_title,
                    "location": cleaned_location,
                    "description": cleaned_desc,
                    "severity": alert["severity"],
                    "status": "Reported",
                    "reported_by": actor_label,
                    "reported_by_user_id": actor_user_id,
                    "assigned_department": cleaned_dept,
                    "assigned_user_id": None,
                    "linked_alert_id": alert["alert_id"],
                    "state": alert.get("state"),
                    "district": alert.get("district"),
                    "created_at": now,
                    "updated_at": now,
                }
                try:
                    incidents.insert_one(inc_doc, session=session)
                except DuplicateKeyError as exc:
                    if _is_incident_id_duplicate(exc, inc_id):
                        raise _IncidentConvertCollision(next_num + 1) from None
                    raise

                hist_id = self.ops._next_sequence("incident_history", "incident_history", session=session)
                self.db["incident_history"].insert_one(
                    {
                        "_id": hist_id,
                        "id": hist_id,
                        "incident_id": inc_id,
                        "action": "created",
                        "previous_status": None,
                        "new_status": "Reported",
                        "actor": actor_label,
                        "actor_user_id": actor_user_id,
                        "auth_verified": 1,
                        "update_type": "lifecycle",
                        "note": f"Incident registered ({alert['hazard_category']}, severity {alert['severity']}).",
                        "changed_at": now,
                    },
                    session=session,
                )
                self._insert_notification(
                    notification_type="INCIDENT_CREATED_FROM_ALERT",
                    title=f"Incident {inc_id} created from {alert['alert_id']}",
                    message=f"{cleaned_title} at {cleaned_location}.",
                    recipient_role="DISASTER_MANAGEMENT_OFFICER",
                    recipient_department=cleaned_dept,
                    entity_type="incident",
                    entity_id=inc_id,
                    session=session,
                )
                return _strip_mongo_id(inc_doc)  # type: ignore[return-value]

            try:
                return self.ops._run_in_transaction("Alert-to-incident conversion transaction failed", _tx)
            except _IncidentConvertCollision as collision:
                min_next_num = collision.next_num
                if attempt + 1 >= max_attempts:
                    raise RuntimeError(
                        "Alert-to-incident conversion failed after concurrent ID collision retries (DuplicateKeyError)."
                    ) from None

        raise RuntimeError("Alert-to-incident conversion failed after concurrent retries.")

    @staticmethod
    def _serialize_resource(doc: dict[str, Any], include_contact: bool) -> dict[str, Any]:
        d = _strip_mongo_id(doc)
        assert d is not None
        d["is_demo"] = bool(d.get("is_demo", False))
        if not include_contact:
            d["contact_info"] = "Restricted (Officer/Admin view only)"
        return d

    def list_resources(
        self,
        current_user: dict[str, Any],
        resource_type: str | None = None,
        availability_status: str | None = None,
        state: str | None = None,
        district: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        include_contact = current_user["role"] in (
            "ADMIN",
            "DISASTER_MANAGEMENT_OFFICER",
            "DEPARTMENT_OFFICER",
        )
        and_clauses: list[dict[str, Any]] = []
        if resource_type:
            and_clauses.append({"resource_type": _validate_enum(resource_type, RESOURCE_TYPES, "resource_type")})
        if availability_status:
            and_clauses.append(
                {"availability_status": _validate_enum(availability_status, RESOURCE_STATUSES, "availability_status")}
            )
        if state and state.strip():
            and_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
        if district and district.strip():
            and_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
        if query and query.strip():
            rx = _ci_contains_regex(query)
            and_clauses.append({"$or": [{"resource_name": rx}, {"organization": rx}, {"location": rx}]})

        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        docs = list(
            self.db["resources"].find(filt).sort([("state", 1), ("resource_type", 1), ("resource_id", 1)])
        )
        return [self._serialize_resource(d, include_contact) for d in docs]

    def create_resource(self, data: dict[str, Any], actor_user: dict[str, Any]) -> dict[str, Any]:
        if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can register resources.")

        rtype = _validate_enum(data.get("resource_type"), RESOURCE_TYPES, "resource_type")
        rname = _clean_required_text(data.get("resource_name"), "resource_name", min_len=3, max_len=160)
        org = _clean_required_text(data.get("organization"), "organization", min_len=2, max_len=160)
        state = _clean_required_text(data.get("state"), "state", min_len=2, max_len=80)
        district = (
            _clean_required_text(data.get("district"), "district", min_len=2, max_len=80)
            if data.get("district") and str(data.get("district")).strip()
            else None
        )
        loc = _clean_required_text(data.get("location"), "location", min_len=2, max_len=160)
        status = _validate_enum(data.get("availability_status", "AVAILABLE"), RESOURCE_STATUSES, "availability_status")
        qty = int(data.get("quantity", 1))
        if qty < 0:
            raise ValidationError("'quantity' cannot be negative.")
        unit = _clean_required_text(data.get("unit", "units"), "unit", min_len=1, max_len=30)
        contact = str(data.get("contact_info") or "").strip()[:160] or None
        source_label = _clean_required_text(
            data.get("source_label", "Manual Officer Entry"),
            "source_label",
            min_len=2,
            max_len=120,
        )
        is_demo = 1 if bool(data.get("is_demo", False)) else 0
        ver_status = "DEMO" if is_demo else _validate_enum(
            data.get("verification_status", "VERIFIED"),
            ("VERIFIED", "UNVERIFIED", "DEMO"),
            "verification_status",
        )
        lat = float(data["latitude"]) if data.get("latitude") not in (None, "") else None
        lon = float(data["longitude"]) if data.get("longitude") not in (None, "") else None

        now = _now_ist_iso()
        rid = f"RES-{uuid.uuid4().hex[:10].upper()}"
        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"

        def _tx(session: Any) -> dict[str, Any]:
            doc = {
                "_id": rid,
                "resource_id": rid,
                "resource_type": rtype,
                "resource_name": rname,
                "organization": org,
                "state": state,
                "district": district,
                "location": loc,
                "latitude": lat,
                "longitude": lon,
                "availability_status": status,
                "quantity": qty,
                "unit": unit,
                "contact_info": contact,
                "last_verified_at": now,
                "source_label": source_label,
                "verification_status": ver_status,
                "is_demo": is_demo,
                "created_at": now,
                "updated_at": now,
            }
            self.db["resources"].insert_one(doc, session=session)
            aid = self.ops._next_sequence("resource_assignments", "resource_assignments", session=session)
            self.db["resource_assignments"].insert_one(
                {
                    "_id": aid,
                    "id": aid,
                    "resource_id": rid,
                    "incident_id": None,
                    "action": "registered",
                    "quantity_allocated": qty,
                    "actor_user_id": actor_user["user_id"],
                    "actor_label": actor_label,
                    "note": f"Registered resource ({source_label}).",
                    "created_at": now,
                },
                session=session,
            )
            return doc

        created = self.ops._run_in_transaction("Resource creation transaction failed", _tx)
        return self._serialize_resource(created, include_contact=True)

    def deploy_or_update_resource(
        self,
        resource_id: str,
        action: str,
        actor_user: dict[str, Any],
        note: str,
        incident_id: str | None = None,
        quantity_allocated: int = 1,
        new_status: str | None = None,
    ) -> dict[str, Any]:
        if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can deploy or reassign resources.")

        cleaned_id = _clean_required_text(resource_id, "resource_id", min_len=3, max_len=40)
        cleaned_action = _validate_enum(action, ("assign", "deploy", "return", "status_update"), "action")
        cleaned_note = _clean_required_text(note, "note", min_len=3, max_len=500)
        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"
        now = _now_ist_iso()

        def _tx(session: Any) -> dict[str, Any]:
            res = self.db["resources"].find_one({"resource_id": cleaned_id}, session=session)
            if res is None:
                raise NotFoundError(f"Resource '{cleaned_id}' not found.")

            cleaned_inc_id: str | None = None
            if incident_id and str(incident_id).strip():
                cleaned_inc_id = _clean_required_text(incident_id, "incident_id", min_len=3, max_len=40)
                if self.db["incidents"].find_one({"incident_id": cleaned_inc_id}, session=session) is None:
                    raise NotFoundError(f"Incident '{cleaned_inc_id}' not found.")

            if cleaned_action in ("assign", "deploy"):
                if cleaned_inc_id is None:
                    raise ValidationError("'incident_id' is required for resource assignment/deployment.")
                if res["availability_status"] not in ("AVAILABLE", "DEPLOYED"):
                    raise ConflictError(f"Resource in status '{res['availability_status']}' cannot be deployed.")
                target_status = "DEPLOYED"
                hist_action = "deployed" if cleaned_action == "deploy" else "assigned"
            elif cleaned_action == "return":
                target_status = "AVAILABLE"
                hist_action = "returned"
            else:
                target_status = _validate_enum(new_status, RESOURCE_STATUSES, "availability_status")
                hist_action = "status_updated"

            upd_res = self.db["resources"].find_one_and_update(
                {"resource_id": cleaned_id, "availability_status": res["availability_status"]},
                {"$set": {"availability_status": target_status, "last_verified_at": now, "updated_at": now}},
                return_document=ReturnDocument.AFTER,
                session=session,
            )
            if upd_res is None:
                raise ConflictError(f"Resource '{cleaned_id}' was modified concurrently; please retry.")

            aid = self.ops._next_sequence("resource_assignments", "resource_assignments", session=session)
            self.db["resource_assignments"].insert_one(
                {
                    "_id": aid,
                    "id": aid,
                    "resource_id": cleaned_id,
                    "incident_id": cleaned_inc_id,
                    "action": hist_action,
                    "quantity_allocated": max(1, int(quantity_allocated)),
                    "actor_user_id": actor_user["user_id"],
                    "actor_label": actor_label,
                    "note": cleaned_note,
                    "created_at": now,
                },
                session=session,
            )
            if hist_action == "deployed":
                self._insert_notification(
                    notification_type="RESOURCE_DEPLOYED",
                    title=f"Resource {res['resource_name']} deployed",
                    message=f"Assigned to {cleaned_inc_id}: {cleaned_note}",
                    recipient_role="DISASTER_MANAGEMENT_OFFICER",
                    entity_type="resource",
                    entity_id=cleaned_id,
                    session=session,
                )
            history = [
                _strip_mongo_id(h)
                for h in self.db["resource_assignments"].find(
                    {"resource_id": cleaned_id},
                    session=session,
                ).sort([("id", 1)])
            ]
            out = self._serialize_resource(upd_res, include_contact=True)
            out["history"] = history
            return out

        return self.ops._run_in_transaction("Resource deployment transaction failed", _tx)

    def get_resource_history(self, resource_id: str) -> list[dict[str, Any]]:
        cleaned_id = _clean_required_text(resource_id, "resource_id", min_len=3, max_len=40)
        if self.db["resources"].find_one({"resource_id": cleaned_id}) is None:
            raise NotFoundError(f"Resource '{cleaned_id}' not found.")
        docs = list(self.db["resource_assignments"].find({"resource_id": cleaned_id}).sort([("id", 1)]))
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def list_tasks_for_user(
        self,
        current_user: dict[str, Any],
        department: str | None = None,
        status: str | None = None,
        incident_id: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> list[dict[str, Any]]:
        and_clauses: list[dict[str, Any]] = []
        role = current_user["role"]
        uid = current_user["user_id"]

        if role == "DEPARTMENT_OFFICER":
            dept = (current_user.get("department") or "").strip()
            if dept:
                and_clauses.append(
                    {
                        "$or": [
                            {"assigned_user_id": uid},
                            {"department": {"$regex": f"^{re.escape(dept)}$", "$options": "i"}},
                        ]
                    }
                )
            else:
                and_clauses.append({"assigned_user_id": uid})
        elif role == "FIELD_RESPONDER":
            and_clauses.append({"assigned_user_id": uid})
        elif role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Insufficient permissions to view tasks.")

        if department:
            and_clauses.append({"department": {"$regex": f"^{re.escape(department.strip())}$", "$options": "i"}})
        if status:
            and_clauses.append({"status": _validate_enum(status, TASK_STATUSES, "status")})
        if incident_id:
            and_clauses.append({"incident_id": incident_id.strip()})

        state_cands = set(state_match_candidates(state)) if state and state.strip() else None
        dist_cands = set(district_match_candidates(district)) if district and district.strip() else None

        pre_inc_map: dict[str, dict[str, Any]] | None = None
        if (state_cands is not None or dist_cands is not None) and not incident_id:
            inc_geo_clauses: list[dict[str, Any]] = []
            if state and state.strip():
                inc_geo_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
            if district and district.strip():
                inc_geo_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
            inc_geo_filt: dict[str, Any] = {"$and": inc_geo_clauses} if len(inc_geo_clauses) > 1 else inc_geo_clauses[0]
            matched_incs = list(
                self.db["incidents"].find(inc_geo_filt, {"_id": 0, "incident_id": 1, "state": 1, "district": 1})
            )
            if not matched_incs:
                return []
            pre_inc_map = {i["incident_id"]: i for i in matched_incs}
            and_clauses.append({"incident_id": {"$in": list(pre_inc_map.keys())}})

        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        docs = list(self.db["response_tasks"].find(filt).sort([("created_at", -1), ("task_id", -1)]))

        if pre_inc_map is not None:
            inc_map = pre_inc_map
        else:
            inc_ids = list({d["incident_id"] for d in docs if d.get("incident_id")})
            inc_map = {
                i["incident_id"]: i
                for i in self.db["incidents"].find(
                    {"incident_id": {"$in": inc_ids}},
                    {"_id": 0, "incident_id": 1, "state": 1, "district": 1},
                )
            } if inc_ids else {}

        out: list[dict[str, Any]] = []
        for d in docs:
            inc = inc_map.get(d.get("incident_id")) or {}
            inc_state = inc.get("state")
            inc_dist = inc.get("district")
            if state_cands is not None and (inc_state or "").strip().lower() not in state_cands:
                continue
            if dist_cands is not None and (inc_dist or "").strip().lower() not in dist_cands:
                continue
            item = _strip_mongo_id(d)
            assert item is not None
            item["incident_state"] = inc_state
            item["incident_district"] = inc_dist
            out.append(item)
        return out

    def create_task(self, data: dict[str, Any], actor_user: dict[str, Any]) -> dict[str, Any]:
        if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can create response tasks.")

        inc_id = _clean_required_text(data.get("incident_id"), "incident_id", min_len=3, max_len=40)
        dept = _clean_required_text(data.get("department"), "department", min_len=2, max_len=80)
        title = _clean_required_text(data.get("title"), "title", min_len=3, max_len=160)
        desc = _clean_required_text(data.get("description"), "description", min_len=5, max_len=1000)
        priority = _validate_enum(data.get("priority", "Moderate"), TASK_PRIORITIES, "priority")
        due_at = str(data.get("due_at") or "").strip() or None
        assigned_uid = (
            _clean_required_text(data.get("assigned_user_id"), "assigned_user_id", min_len=3, max_len=40)
            if data.get("assigned_user_id") and str(data.get("assigned_user_id")).strip()
            else None
        )

        now = _now_ist_iso()
        tid = f"TSK-{uuid.uuid4().hex[:10].upper()}"
        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"

        def _tx(session: Any) -> dict[str, Any]:
            if self.db["incidents"].find_one({"incident_id": inc_id}, session=session) is None:
                raise NotFoundError(f"Incident '{inc_id}' not found.")
            if assigned_uid:
                if self.db["users"].find_one({"user_id": assigned_uid, "status": "ACTIVE"}, session=session) is None:
                    raise NotFoundError(f"Active assignee '{assigned_uid}' not found.")

            doc = {
                "_id": tid,
                "task_id": tid,
                "incident_id": inc_id,
                "department": dept,
                "assigned_user_id": assigned_uid,
                "title": title,
                "description": desc,
                "priority": priority,
                "due_at": due_at,
                "status": "PENDING",
                "completion_notes": None,
                "created_by_user_id": actor_user["user_id"],
                "created_at": now,
                "updated_at": now,
            }
            self.db["response_tasks"].insert_one(doc, session=session)
            hid = self.ops._next_sequence("task_history", "task_history", session=session)
            self.db["task_history"].insert_one(
                {
                    "_id": hid,
                    "id": hid,
                    "task_id": tid,
                    "action": "created",
                    "previous_status": None,
                    "new_status": "PENDING",
                    "actor_user_id": actor_user["user_id"],
                    "actor_label": actor_label,
                    "note": f"Task assigned to {dept}.",
                    "changed_at": now,
                },
                session=session,
            )
            self._insert_notification(
                notification_type="TASK_ASSIGNED",
                title=f"Response task {tid} assigned ({dept})",
                message=f"{title} for incident {inc_id} (Priority: {priority}).",
                recipient_user_id=assigned_uid,
                recipient_department=dept,
                entity_type="task",
                entity_id=tid,
                session=session,
            )
            return _strip_mongo_id(doc)  # type: ignore[return-value]

        return self.ops._run_in_transaction("Task creation transaction failed", _tx)

    def update_task_status(
        self,
        task_id: str,
        new_status: str,
        note: str,
        actor_user: dict[str, Any],
    ) -> dict[str, Any]:
        cleaned_tid = _clean_required_text(task_id, "task_id", min_len=3, max_len=40)
        target_status = _validate_enum(new_status, TASK_STATUSES, "status")
        cleaned_note = _clean_required_text(note, "note", min_len=3, max_len=500)
        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"
        now = _now_ist_iso()

        def _tx(session: Any) -> dict[str, Any]:
            task = self.db["response_tasks"].find_one({"task_id": cleaned_tid}, session=session)
            if task is None:
                raise NotFoundError(f"Task '{cleaned_tid}' not found.")

            role = actor_user["role"]
            uid = actor_user["user_id"]
            if role in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
                pass
            elif role == "DEPARTMENT_OFFICER":
                user_dept = (actor_user.get("department") or "").strip().lower()
                if task.get("assigned_user_id") != uid and (not user_dept or task["department"].strip().lower() != user_dept):
                    raise ForbiddenError("You can only update tasks assigned to your department or user ID.")
                if target_status == "CANCELLED":
                    raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can cancel tasks.")
            elif role == "FIELD_RESPONDER":
                if task.get("assigned_user_id") != uid:
                    raise ForbiddenError("Field responders can only update tasks assigned to them.")
                if target_status == "CANCELLED":
                    raise ForbiddenError("Field responders cannot cancel tasks.")
            else:
                raise ForbiddenError("Insufficient permissions.")

            cur_status = task["status"]
            if target_status == cur_status:
                raise ConflictError(f"Task is already in status '{cur_status}'.")
            if target_status not in ALLOWED_TASK_TRANSITIONS.get(cur_status, ()):
                raise ConflictError(f"Invalid task transition from '{cur_status}' to '{target_status}'.")

            comp_notes = cleaned_note if target_status == "COMPLETED" else task.get("completion_notes")
            updated = self.db["response_tasks"].find_one_and_update(
                {"task_id": cleaned_tid, "status": cur_status},
                {"$set": {"status": target_status, "completion_notes": comp_notes, "updated_at": now}},
                return_document=ReturnDocument.AFTER,
                session=session,
            )
            if updated is None:
                raise ConflictError(f"Task '{cleaned_tid}' was modified concurrently; please retry.")

            hid = self.ops._next_sequence("task_history", "task_history", session=session)
            self.db["task_history"].insert_one(
                {
                    "_id": hid,
                    "id": hid,
                    "task_id": cleaned_tid,
                    "action": "status_updated",
                    "previous_status": cur_status,
                    "new_status": target_status,
                    "actor_user_id": actor_user["user_id"],
                    "actor_label": actor_label,
                    "note": cleaned_note,
                    "changed_at": now,
                },
                session=session,
            )
            history = [
                _strip_mongo_id(h)
                for h in self.db["task_history"].find({"task_id": cleaned_tid}, session=session).sort([("id", 1)])
            ]
            out = _strip_mongo_id(updated)
            assert out is not None
            out["history"] = history
            return out

        return self.ops._run_in_transaction("Task status transaction failed", _tx)

    def get_task_history(self, task_id: str, current_user: dict[str, Any]) -> list[dict[str, Any]]:
        cleaned_tid = _clean_required_text(task_id, "task_id", min_len=3, max_len=40)
        task = self.db["response_tasks"].find_one({"task_id": cleaned_tid})
        if task is None:
            raise NotFoundError(f"Task '{cleaned_tid}' not found.")
        role = current_user["role"]
        uid = current_user["user_id"]
        if role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            user_dept = (current_user.get("department") or "").strip().lower()
            allowed = task.get("assigned_user_id") == uid or (
                role == "DEPARTMENT_OFFICER" and bool(user_dept) and task["department"].strip().lower() == user_dept
            )
            if not allowed:
                raise ForbiddenError("Insufficient permissions to view this task history.")
        docs = list(self.db["task_history"].find({"task_id": cleaned_tid}).sort([("id", 1)]))
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def list_field_reports_for_user(
        self,
        current_user: dict[str, Any],
        incident_id: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> list[dict[str, Any]]:
        role = current_user["role"]
        uid = current_user["user_id"]
        if role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER", "DEPARTMENT_OFFICER", "FIELD_RESPONDER"):
            raise ForbiddenError("Insufficient permissions to view field reports.")

        state_cands = set(state_match_candidates(state)) if state and state.strip() else None
        dist_cands = set(district_match_candidates(district)) if district and district.strip() else None

        fr_clauses: list[dict[str, Any]] = []
        if incident_id:
            fr_clauses.append({"incident_id": incident_id.strip()})
        pre_inc_map: dict[str, dict[str, Any]] | None = None
        if (state_cands is not None or dist_cands is not None) and not incident_id:
            inc_geo_clauses: list[dict[str, Any]] = []
            if state and state.strip():
                inc_geo_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
            if district and district.strip():
                inc_geo_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
            inc_geo_filt: dict[str, Any] = {"$and": inc_geo_clauses} if len(inc_geo_clauses) > 1 else inc_geo_clauses[0]
            matched_incs = list(self.db["incidents"].find(inc_geo_filt))
            if not matched_incs:
                return []
            pre_inc_map = {i["incident_id"]: i for i in matched_incs}
            fr_clauses.append({"incident_id": {"$in": list(pre_inc_map.keys())}})

        filt: dict[str, Any] = {"$and": fr_clauses} if len(fr_clauses) > 1 else (fr_clauses[0] if fr_clauses else {})
        docs = list(self.db["field_reports"].find(filt).sort([("created_at", -1)]))

        if pre_inc_map is not None:
            inc_map = pre_inc_map
        else:
            inc_ids = list({d["incident_id"] for d in docs if d.get("incident_id")})
            inc_map = {
                i["incident_id"]: i
                for i in self.db["incidents"].find({"incident_id": {"$in": inc_ids}})
            } if inc_ids else {}

        user_dept = (current_user.get("department") or "").strip().lower()

        filtered_items: list[tuple[dict[str, Any], str | None, str | None]] = []
        for d in docs:
            inc = inc_map.get(d.get("incident_id")) or {}
            if role == "FIELD_RESPONDER":
                if d.get("reporter_user_id") != uid and inc.get("assigned_user_id") != uid:
                    continue
            elif role == "DEPARTMENT_OFFICER":
                inc_dept = (inc.get("assigned_department") or "").strip().lower()
                if inc.get("assigned_user_id") != uid and (not user_dept or inc_dept != user_dept):
                    continue

            inc_state = inc.get("state")
            inc_dist = inc.get("district")
            if state_cands is not None and (inc_state or "").strip().lower() not in state_cands:
                continue
            if dist_cands is not None and (inc_dist or "").strip().lower() not in dist_cands:
                continue

            rep = _strip_mongo_id(d)
            assert rep is not None
            filtered_items.append((rep, inc_state, inc_dist))

        rep_ids = [rep["report_id"] for rep, _, _ in filtered_items]
        ev_by_report: dict[str, list[dict[str, Any]]] = {rid: [] for rid in rep_ids}
        if rep_ids:
            for ev_doc in self.db["evidence_metadata"].find(
                {"report_id": {"$in": rep_ids}},
                {"_id": 0, "report_id": 1, "evidence_id": 1, "original_filename": 1, "mime_type": 1, "size_bytes": 1, "sha256": 1, "created_at": 1},
            ):
                rid_key = ev_doc.pop("report_id", None)
                if rid_key in ev_by_report:
                    ev_by_report[rid_key].append(ev_doc)

        reports: list[dict[str, Any]] = []
        for rep, inc_state, inc_dist in filtered_items:
            rep["incident_state"] = inc_state
            rep["incident_district"] = inc_dist
            rep["evidence"] = ev_by_report.get(rep["report_id"], [])
            reports.append(rep)
        return reports

    def create_field_report(self, data: dict[str, Any], actor_user: dict[str, Any]) -> dict[str, Any]:
        inc_id = _clean_required_text(data.get("incident_id"), "incident_id", min_len=3, max_len=40)
        rep_type = _validate_enum(
            data.get("report_type", "FIELD_OBSERVATION"),
            ("FIELD_OBSERVATION", "STATUS_UPDATE", "RESOURCE_REQUEST", "EVIDENCE"),
            "report_type",
        )
        summary = _clean_required_text(data.get("summary"), "summary", min_len=3, max_len=160)
        obs = _clean_required_text(data.get("observations"), "observations", min_len=5, max_len=1500)
        needs = str(data.get("resource_needs") or "").strip()[:400] or None
        loc_txt = str(data.get("location_text") or "").strip()[:160] or None
        lat = float(data["latitude"]) if data.get("latitude") not in (None, "") else None
        lon = float(data["longitude"]) if data.get("longitude") not in (None, "") else None

        # Verify user has access to the referenced incident
        self.ops.get_incident_for_user(inc_id, actor_user)

        now = _now_ist_iso()
        rid = f"FR-{uuid.uuid4().hex[:10].upper()}"
        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"

        def _tx(session: Any) -> dict[str, Any]:
            doc = {
                "_id": rid,
                "report_id": rid,
                "incident_id": inc_id,
                "reporter_user_id": actor_user["user_id"],
                "reporter_label": actor_label,
                "report_type": rep_type,
                "summary": summary,
                "observations": obs,
                "resource_needs": needs,
                "location_text": loc_txt,
                "latitude": lat,
                "longitude": lon,
                "verification_status": "UNVERIFIED",
                "verified_by_user_id": None,
                "verified_at": None,
                "verification_note": None,
                "created_at": now,
            }
            self.db["field_reports"].insert_one(doc, session=session)
            self._insert_notification(
                notification_type="FIELD_REPORT_RECEIVED",
                title=f"Unverified field report {rid} on {inc_id}",
                message=f"{summary} — submitted by {actor_label}. Requires officer verification.",
                recipient_role="DISASTER_MANAGEMENT_OFFICER",
                entity_type="field_report",
                entity_id=rid,
                session=session,
            )
            out = _strip_mongo_id(doc)
            assert out is not None
            out["evidence"] = []
            return out

        return self.ops._run_in_transaction("Field report creation transaction failed", _tx)

    def verify_field_report(
        self,
        report_id: str,
        status: str,
        note: str,
        actor_user: dict[str, Any],
    ) -> dict[str, Any]:
        if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can verify field reports.")
        cleaned_rid = _clean_required_text(report_id, "report_id", min_len=3, max_len=40)
        target = _validate_enum(status, ("VERIFIED", "REJECTED"), "verification_status")
        cleaned_note = _clean_required_text(note, "note", min_len=3, max_len=500)
        now = _now_ist_iso()

        updated = self.db["field_reports"].find_one_and_update(
            {"report_id": cleaned_rid},
            {
                "$set": {
                    "verification_status": target,
                    "verified_by_user_id": actor_user["user_id"],
                    "verified_at": now,
                    "verification_note": cleaned_note,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise NotFoundError(f"Field report '{cleaned_rid}' not found.")

        out = _strip_mongo_id(updated)
        assert out is not None
        out["evidence"] = list(
            self.db["evidence_metadata"].find(
                {"report_id": cleaned_rid},
                {"_id": 0, "evidence_id": 1, "original_filename": 1, "mime_type": 1, "size_bytes": 1, "sha256": 1, "created_at": 1},
            )
        )
        return out

    def _cleanup_uploaded_blob(
        self,
        stored_name: str,
        evidence_id: str | None = None,
        report_id: str | None = None,
    ) -> None:
        """Best-effort cleanup of a newly uploaded blob after DB metadata failure."""
        safe_key = Path(stored_name).name
        if not safe_key:
            return
        try:
            if self.db["evidence_metadata"].find_one({"stored_filename": safe_key}) is not None:
                logger.warning(
                    "Skipping evidence blob cleanup because metadata record still references key "
                    "(key=%s, evidence_id=%s, report_id=%s).",
                    safe_key,
                    evidence_id,
                    report_id,
                )
                return
        except Exception as check_exc:
            logger.warning(
                "Unable to verify evidence metadata before blob cleanup "
                "(key=%s, evidence_id=%s, report_id=%s, error_type=%s).",
                safe_key,
                evidence_id,
                report_id,
                type(check_exc).__name__,
            )
            return

        provider = getattr(self.evidence_storage, "provider_name", "unknown")
        try:
            self.evidence_storage.delete_object(safe_key)
        except Exception as exc:
            logger.error(
                "Evidence blob cleanup failed after metadata persistence failure "
                "(provider=%s, key=%s, evidence_id=%s, report_id=%s, error_type=%s).",
                provider,
                safe_key,
                evidence_id,
                report_id,
                type(exc).__name__,
            )

    def save_evidence_file(
        self,
        report_id: str,
        filename: str,
        mime_type: str,
        raw_bytes: bytes,
        actor_user: dict[str, Any],
    ) -> dict[str, Any]:
        cleaned_rid = _clean_required_text(report_id, "report_id", min_len=3, max_len=40)
        if not raw_bytes or len(raw_bytes) > MAX_EVIDENCE_BYTES:
            raise ValidationError(f"Evidence file must be between 1 byte and {MAX_EVIDENCE_BYTES} bytes.")

        ext = Path(filename or "").suffix.lower()
        if ext not in ALLOWED_EVIDENCE_EXTENSIONS:
            raise ValidationError(
                f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_EVIDENCE_EXTENSIONS))}."
            )
        verified_mime = validate_evidence_signature(ext, raw_bytes)

        rep = self.db["field_reports"].find_one({"report_id": cleaned_rid})
        if rep is None:
            raise NotFoundError(f"Field report '{cleaned_rid}' not found.")
        if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER") and rep["reporter_user_id"] != actor_user["user_id"]:
            raise ForbiddenError("You can only attach evidence to your own field reports.")

        eid = f"EVD-{uuid.uuid4().hex[:10].upper()}"
        stored_name = f"{eid}{ext}"
        # Upload blob outside retryable MongoDB transaction; clean up only this new key on DB failure
        self.evidence_storage.put_bytes(stored_name, raw_bytes, verified_mime)
        digest = hashlib.sha256(raw_bytes).hexdigest()
        now = _now_ist_iso()

        def _tx(session: Any) -> dict[str, Any]:
            rep_in_tx = self.db["field_reports"].find_one({"report_id": cleaned_rid}, session=session)
            if rep_in_tx is None:
                raise NotFoundError(f"Field report '{cleaned_rid}' not found.")
            doc = {
                "_id": eid,
                "evidence_id": eid,
                "report_id": cleaned_rid,
                "incident_id": rep_in_tx["incident_id"],
                "original_filename": Path(filename).name[:120],
                "stored_filename": stored_name,
                "mime_type": verified_mime[:80],
                "size_bytes": len(raw_bytes),
                "sha256": digest,
                "uploaded_by_user_id": actor_user["user_id"],
                "created_at": now,
            }
            self.db["evidence_metadata"].insert_one(doc, session=session)
            return _strip_mongo_id(doc)  # type: ignore[return-value]

        try:
            return self.ops._run_in_transaction("Evidence metadata transaction failed", _tx)
        except Exception:
            self._cleanup_uploaded_blob(stored_name, evidence_id=eid, report_id=cleaned_rid)
            raise

    def get_evidence_for_user(self, evidence_id: str, current_user: dict[str, Any]) -> tuple[dict[str, Any], EvidenceObject]:
        cleaned_eid = _clean_required_text(evidence_id, "evidence_id", min_len=3, max_len=40)
        ev = self.db["evidence_metadata"].find_one({"evidence_id": cleaned_eid})
        if ev is None:
            raise NotFoundError(f"Evidence '{cleaned_eid}' not found.")
        self.ops.get_incident_for_user(ev["incident_id"], current_user)
        obj = self.evidence_storage.get_object(ev["stored_filename"])
        return _strip_mongo_id(ev), obj  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Phase 2B: Notifications & Preferences
    # ------------------------------------------------------------------

    @staticmethod
    def _notification_scope_filter(current_user: dict[str, Any]) -> dict[str, Any]:
        uid = current_user["user_id"]
        role = current_user["role"]
        if role == "ADMIN":
            return {}
        or_clauses: list[dict[str, Any]] = [
            {"recipient_user_id": uid},
            {"recipient_role": role},
        ]
        dept = (current_user.get("department") or "").strip()
        if role == "DEPARTMENT_OFFICER" and dept:
            or_clauses.append({"recipient_department": {"$regex": f"^{re.escape(dept)}$", "$options": "i"}})
        return {"$or": or_clauses}

    def list_notifications_for_user(
        self,
        current_user: dict[str, Any],
        unread_only: bool = False,
    ) -> dict[str, Any]:
        scope_filt = self._notification_scope_filter(current_user)
        unread_clause = {"is_read": {"$in": [0, False]}}
        if unread_only:
            list_filt: dict[str, Any] = {"$and": [scope_filt, unread_clause]} if scope_filt else unread_clause
        else:
            list_filt = scope_filt
        count_filt: dict[str, Any] = {"$and": [scope_filt, unread_clause]} if scope_filt else unread_clause

        docs = list(self.db["notifications"].find(list_filt).sort([("created_at", -1)]).limit(100))
        unread_count = self.db["notifications"].count_documents(count_filt)
        return {
            "unread_count": int(unread_count),
            "notifications": [_strip_mongo_id(d) for d in docs],
        }

    def mark_notification_read(self, notification_id: str, current_user: dict[str, Any]) -> dict[str, Any]:
        cleaned_nid = _clean_required_text(notification_id, "notification_id", min_len=3, max_len=40)
        row = self.db["notifications"].find_one({"notification_id": cleaned_nid})
        if row is None:
            raise NotFoundError(f"Notification '{cleaned_nid}' not found.")

        role = current_user["role"]
        uid = current_user["user_id"]
        dept = (current_user.get("department") or "").strip().lower()
        allowed = (
            role == "ADMIN"
            or row.get("recipient_user_id") == uid
            or row.get("recipient_role") == role
            or (role == "DEPARTMENT_OFFICER" and bool(dept) and (row.get("recipient_department") or "").lower() == dept)
        )
        if not allowed:
            raise ForbiddenError("Cannot access another user's notification.")

        now = _now_ist_iso()
        updated = self.db["notifications"].find_one_and_update(
            {"notification_id": cleaned_nid},
            {"$set": {"is_read": 1, "read_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return _strip_mongo_id(updated)  # type: ignore[return-value]

    def get_notification_preferences(self, user_id: str) -> dict[str, Any]:
        row = self.db["notification_preferences"].find_one({"user_id": user_id})
        if row is None:
            return {
                "user_id": user_id,
                "in_app_enabled": True,
                "email_enabled": False,
                "sms_enabled": False,
                "push_enabled": False,
                "external_dispatch_note": "Email/SMS/Push channels are disabled (no external provider configured).",
            }
        return {
            "user_id": row["user_id"],
            "in_app_enabled": bool(row.get("in_app_enabled", True)),
            "email_enabled": bool(row.get("email_enabled", False)),
            "sms_enabled": bool(row.get("sms_enabled", False)),
            "push_enabled": bool(row.get("push_enabled", False)),
            "external_dispatch_note": "Email/SMS/Push channels require configured provider credentials; in-app active.",
        }

    def update_notification_preferences(self, user_id: str, data: dict[str, Any]) -> dict[str, Any]:
        now = _now_ist_iso()
        in_app = 1 if bool(data.get("in_app_enabled", True)) else 0
        email = 1 if bool(data.get("email_enabled", False)) else 0
        sms = 1 if bool(data.get("sms_enabled", False)) else 0
        push = 1 if bool(data.get("push_enabled", False)) else 0
        self.db["notification_preferences"].update_one(
            {"user_id": user_id},
            {
                "$set": {
                    "_id": user_id,
                    "user_id": user_id,
                    "in_app_enabled": in_app,
                    "email_enabled": email,
                    "sms_enabled": sms,
                    "push_enabled": push,
                    "updated_at": now,
                }
            },
            upsert=True,
        )
        return self.get_notification_preferences(user_id)

    def dispatch_notification_to_user(
        self,
        title: str,
        message: str,
        target_user: dict[str, Any],
        notification_type: str = "SYSTEM_ALERT",
        channels: list[str] | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Persist notification & PENDING outbox deliveries atomically, then deliver outside TX."""
        cleaned_title = _clean_required_text(title, "title", min_len=3, max_len=160)
        cleaned_msg = _clean_required_text(message, "message", min_len=3, max_len=500)
        user_id = str(target_user["user_id"])
        prefs = self.get_notification_preferences(user_id)
        requested = channels or ["IN_APP", "EMAIL", "SMS", "PUSH"]

        providers = {
            "IN_APP": InAppDeliveryProvider(),
            "EMAIL": SMTPMailDeliveryProvider(),
            "SMS": UnconfiguredExternalProvider("SMS", "AAROH_SMS_PROVIDER_URL"),
            "PUSH": UnconfiguredExternalProvider("PUSH", "AAROH_PUSH_PROVIDER_URL"),
        }
        pref_map = {
            "IN_APP": prefs["in_app_enabled"],
            "EMAIL": prefs["email_enabled"],
            "SMS": prefs["sms_enabled"],
            "PUSH": prefs["push_enabled"],
        }

        clean_explicit_idem = (
            str(idempotency_key).strip()
            if idempotency_key is not None and str(idempotency_key).strip()
            else None
        )
        if clean_explicit_idem is not None:
            if len(clean_explicit_idem) > 256:
                raise ValidationError("idempotency_key exceeds maximum length of 256 characters.")
            idem_seed = f"{user_id}|EXPLICIT|{notification_type}|{clean_explicit_idem}"
        else:
            idem_seed = f"{user_id}|{notification_type}|{cleaned_title}|{cleaned_msg}|{entity_type or ''}|{entity_id or ''}"
        idem_key = hashlib.sha256(idem_seed.encode("utf-8")).hexdigest()[:32]
        nid = f"NTF-{idem_key[:12].upper()}"

        channel_specs: list[tuple[str, str, str, bool]] = []
        seen_channels: set[str] = set()
        for ch in requested:
            ch_upper = str(ch).strip().upper()
            if ch_upper not in providers or ch_upper in seen_channels:
                continue
            seen_channels.add(ch_upper)
            ch_idem = hashlib.sha256(f"{idem_key}|{ch_upper}".encode("utf-8")).hexdigest()[:32]
            did = f"DLV-{ch_idem[:12].upper()}"
            channel_specs.append((ch_upper, did, ch_idem, bool(pref_map.get(ch_upper, False))))

        expected_dids = {did for _, did, _, _ in channel_specs}
        now = _now_ist_iso()

        def _tx(session: Any) -> str:
            existing_ntf = self.db["notifications"].find_one({"_id": nid}, session=session)
            if existing_ntf is None:
                try:
                    self._insert_notification(
                        notification_type=notification_type,
                        title=cleaned_title,
                        message=cleaned_msg,
                        recipient_user_id=user_id,
                        entity_type=entity_type,
                        entity_id=entity_id,
                        session=session,
                        notification_id=nid,
                        idempotency_key=idem_key,
                    )
                except DuplicateKeyError as exc:
                    if _is_expected_outbox_duplicate(exc, nid, set()):
                        raise _OutboxDuplicateKeyConflict("notification") from None
                    raise

            dlv_coll = self.db["notification_deliveries"]
            for ch_upper, did, ch_idem, opted_in in channel_specs:
                if dlv_coll.find_one({"_id": did}, session=session) is not None:
                    continue
                addr = target_user.get("email") if ch_upper == "EMAIL" else target_user.get("username")
                doc = {
                    "_id": did,
                    "delivery_id": did,
                    "notification_id": nid,
                    "idempotency_key": ch_idem,
                    "user_id": user_id,
                    "channel": ch_upper,
                    "recipient_address": addr,
                    "status": "PENDING" if opted_in else "SKIPPED_PREF",
                    "attempts": 0,
                    "max_attempts": 3,
                    "last_error": None,
                    "provider_response": (
                        "Queued in transactional outbox." if opted_in else "Skipped due to user preference."
                    ),
                    "dispatch_lease_token": None,
                    "dispatch_lease_until": None,
                    "created_at": now,
                    "updated_at": now,
                    "delivered_at": None,
                }
                try:
                    dlv_coll.insert_one(doc, session=session)
                except DuplicateKeyError as exc:
                    if _is_expected_outbox_duplicate(exc, nid, expected_dids):
                        raise _OutboxDuplicateKeyConflict("delivery") from None
                    raise
            return nid

        max_attempts = 4
        for attempt in range(max_attempts):
            try:
                self.ops._run_in_transaction("Notification dispatch transaction failed", _tx)
                break
            except _OutboxDuplicateKeyConflict:
                if attempt + 1 >= max_attempts:
                    raise RuntimeError(
                        "Notification dispatch failed after concurrent idempotency retries (DuplicateKeyError)."
                    ) from None

        # 180s lease safely exceeds bounded SMTPMailDeliveryProvider (3 attempts x 10s socket timeout)
        lease_seconds = 180
        deliveries_out: list[dict[str, Any]] = []
        dlv_coll = self.db["notification_deliveries"]
        for ch_upper, did, _, _ in channel_specs:
            claim_token = uuid.uuid4().hex
            claim_now_dt = datetime.now(TIMEZONE)
            claim_now_iso = claim_now_dt.isoformat(timespec="seconds")
            lease_until_iso = (claim_now_dt + timedelta(seconds=lease_seconds)).isoformat(timespec="seconds")

            try:
                claimed = dlv_coll.find_one_and_update(
                    {
                        "_id": did,
                        "status": "PENDING",
                        "$or": [
                            {"dispatch_lease_until": None},
                            {"dispatch_lease_until": {"$lte": claim_now_iso}},
                        ],
                    },
                    {
                        "$set": {
                            "dispatch_lease_token": claim_token,
                            "dispatch_lease_until": lease_until_iso,
                            "updated_at": claim_now_iso,
                        }
                    },
                    return_document=ReturnDocument.AFTER,
                )
            except PyMongoError as exc:
                raise RuntimeError(f"Notification delivery claim failed ({type(exc).__name__}).") from None

            if claimed is None:
                existing_doc = dlv_coll.find_one({"_id": did})
                if existing_doc is not None:
                    deliveries_out.append(_strip_mongo_id(existing_doc))  # type: ignore[arg-type]
                continue

            try:
                outcome = providers[ch_upper].send(target_user, cleaned_title, cleaned_msg)
                out_status = outcome.status
                out_attempts = outcome.attempts
                out_error = str(outcome.last_error)[:300] if outcome.last_error else None
                out_resp = str(outcome.provider_response)[:300] if outcome.provider_response else ""
            except Exception as exc:
                out_status = "FAILED"
                out_attempts = int(claimed.get("attempts") or 0) + 1
                out_error = f"ProviderError: {type(exc).__name__}"
                out_resp = "Delivery provider raised an unexpected error."

            done_now = _now_ist_iso()
            dlv_at = done_now if out_status == "DELIVERED" else None
            try:
                updated = dlv_coll.find_one_and_update(
                    {"_id": did, "dispatch_lease_token": claim_token},
                    {
                        "$set": {
                            "status": out_status,
                            "attempts": out_attempts,
                            "last_error": out_error,
                            "provider_response": out_resp,
                            "dispatch_lease_token": None,
                            "dispatch_lease_until": None,
                            "updated_at": done_now,
                            "delivered_at": dlv_at,
                        }
                    },
                    return_document=ReturnDocument.AFTER,
                )
            except PyMongoError as exc:
                raise RuntimeError(f"Notification delivery status update failed ({type(exc).__name__}).") from None

            if updated is not None:
                deliveries_out.append(_strip_mongo_id(updated))  # type: ignore[arg-type]
            else:
                fallback_doc = dlv_coll.find_one({"_id": did})
                if fallback_doc is not None:
                    deliveries_out.append(_strip_mongo_id(fallback_doc))  # type: ignore[arg-type]

        return {"notification_id": nid, "deliveries": deliveries_out}

    def list_notification_deliveries(
        self,
        current_user: dict[str, Any],
        notification_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        and_clauses: list[dict[str, Any]] = []
        if current_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            and_clauses.append({"user_id": current_user["user_id"]})
        if notification_id:
            and_clauses.append({"notification_id": notification_id.strip()})
        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        lim = max(1, min(int(limit), 200))
        docs = list(self.db["notification_deliveries"].find(filt).sort([("created_at", -1)]).limit(lim))
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    # ------------------------------------------------------------------
    # Phase 3A: Hazards Overview, Detail, Locations & Models
    # ------------------------------------------------------------------

    @staticmethod
    def _hazard_sources_for(sources: list[dict[str, Any]], hazard_type: str) -> list[dict[str, Any]]:
        target = hazard_type.lower()
        matched: list[dict[str, Any]] = []
        for s in sources:
            cats = [c.strip().lower() for c in str(s.get("hazard_categories") or "").split(",") if c.strip()]
            if target in cats:
                matched.append(s)
        return matched

    @staticmethod
    def _matches_geo(
        row_state: str | None,
        row_district: str | None,
        state_cands: set[str],
        district_cands: set[str],
    ) -> bool:
        if state_cands:
            st = str(row_state or "").strip().lower()
            if not st or st not in state_cands:
                return False
        if district_cands:
            dt = str(row_district or "").strip().lower()
            if not dt or dt not in district_cands:
                return False
        return True

    @staticmethod
    def _derive_hazard_state(
        hazard_type: str,
        covering_sources: list[dict[str, Any]],
        events_for_hazard: list[dict[str, Any]],
        active_verified_alerts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        live_active = [
            e for e in events_for_hazard if e.get("data_classification") in ("LIVE", "UNVERIFIED")
        ]
        stale_events = [
            e for e in events_for_hazard if e.get("data_classification") == "STALE"
        ]
        connected_enabled = [
            s for s in covering_sources if int(s.get("enabled", 1)) == 1 and s.get("config_status") == "CONNECTED"
        ]
        degraded_enabled = [
            s for s in covering_sources
            if int(s.get("enabled", 1)) == 1 and s.get("config_status") in ("DEGRADED", "FAILED")
        ]
        verified_warnings = active_verified_alerts or [
            e
            for e in live_active
            if e.get("verification_status") in ("OFFICIAL_SOURCE", "OPEN_AUTHORITATIVE")
            and e.get("data_classification") == "LIVE"
        ]

        highest_severity: str | None = None
        for ev in live_active:
            sev = ev.get("severity")
            if sev in _SEVERITY_RANK:
                if highest_severity is None or _SEVERITY_RANK[sev] > _SEVERITY_RANK[highest_severity]:
                    highest_severity = sev
        for al in active_verified_alerts or []:
            sev = al.get("severity")
            if sev in _SEVERITY_RANK:
                if highest_severity is None or _SEVERITY_RANK[sev] > _SEVERITY_RANK[highest_severity]:
                    highest_severity = sev

        if active_verified_alerts:
            data_state = "LIVE"
            condition_status = "VERIFIED_WARNING"
            condition_label = "Verified Active Warning"
            monitoring_label = f"{len(active_verified_alerts)} Verified Warning{'s' if len(active_verified_alerts) != 1 else ''}"
        elif live_active:
            data_state = "LIVE"
            condition_status = "LIVE_OBSERVATIONS"
            condition_label = "Available Live Observations"
            monitoring_label = f"{len(live_active)} Live Observation{'s' if len(live_active) != 1 else ''}"
        elif stale_events:
            data_state = "STALE DATA"
            condition_status = "STALE"
            condition_label = "Stale Information"
            monitoring_label = f"Stale Information ({len(stale_events)})"
        elif connected_enabled:
            data_state = "LIVE"
            condition_status = "NO_CURRENT_EVENT"
            condition_label = "No Current Event Found"
            monitoring_label = "No Current Event Found"
        elif degraded_enabled:
            data_state = "DATA UNAVAILABLE"
            condition_status = "STALE"
            condition_label = "Data Unavailable (Source Degraded)"
            monitoring_label = "Data Unavailable (Source Degraded)"
        elif covering_sources:
            data_state = "SOURCE NOT CONFIGURED"
            condition_status = "SOURCE_NOT_CONFIGURED"
            condition_label = "Source Not Configured"
            monitoring_label = "Source Not Configured"
        else:
            data_state = "NOT CURRENTLY MONITORED"
            condition_status = "NOT_MONITORED"
            condition_label = "Not Currently Monitored"
            monitoring_label = "Not Currently Monitored"

        affected_states = sorted(
            {str(e.get("state")).strip() for e in live_active if e.get("state") and str(e.get("state")).strip()}
        )
        affected_districts = sorted(
            {str(e.get("district")).strip() for e in live_active if e.get("district") and str(e.get("district")).strip()}
        )
        latest_event_at = None
        for e in events_for_hazard:
            ts = e.get("published_at") or e.get("ingested_at")
            if ts and (latest_event_at is None or str(ts) > str(latest_event_at)):
                latest_event_at = ts

        last_source_sync = None
        for s in covering_sources:
            ts = s.get("last_success_at") or s.get("last_attempted_at")
            if ts and (last_source_sync is None or str(ts) > str(last_source_sync)):
                last_source_sync = ts

        return {
            "data_state": data_state,
            "condition_status": condition_status,
            "condition_label": condition_label,
            "monitoring_label": monitoring_label,
            "highest_severity": highest_severity,
            "verified_warnings_count": len(verified_warnings),
            "live_events_count": len(live_active),
            "stale_events_count": len(stale_events),
            "total_events_count": len(events_for_hazard),
            "affected_states": affected_states,
            "affected_districts": affected_districts,
            "latest_event_at": latest_event_at,
            "last_source_sync": last_source_sync,
            "connected_sources_count": len(connected_enabled),
            "configured_sources_count": len(covering_sources),
        }

    @staticmethod
    def _build_readiness_breakdown(resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        buckets = (
            ("Hospitals & Medical", ("Hospital", "Medical Team")),
            ("Ambulances", ("Ambulance",)),
            ("Shelters", ("Shelter",)),
            ("Rescue Teams", ("Fire & Rescue Team", "SDRF Squad", "Police Patrol")),
            ("Boats & Rescue Vehicles", ("Boats",)),
            ("Emergency Supplies & Equipment", ("Pumps / Generators", "Emergency Supplies", "Other Emergency Unit")),
        )
        out: list[dict[str, Any]] = []
        for label, types in buckets:
            matched = [r for r in resources if r.get("resource_type") in types]
            avail = [r for r in matched if r.get("availability_status") == "AVAILABLE"]
            verified_real = [
                r for r in matched
                if int(r.get("is_demo") or 0) == 0 and r.get("verification_status") == "VERIFIED"
            ]
            demo_rows = [r for r in matched if int(r.get("is_demo") or 0) == 1]
            out.append({
                "category": label,
                "resource_types": list(types),
                "registered_records": len(matched),
                "registered_units": sum(int(r.get("quantity") or 0) for r in matched),
                "available_records": len(avail),
                "available_units": sum(int(r.get("quantity") or 0) for r in avail),
                "verified_non_demo_records": len(verified_real),
                "demo_records": len(demo_rows),
            })
        return out

    def get_hazards_overview(
        self,
        state: str | None = None,
        district: str | None = None,
    ) -> dict[str, Any]:
        self.refresh_staleness_and_expiry()
        sources = self.list_sources()

        clean_state = state.strip() if state and state.strip() else None
        clean_district = district.strip() if district and district.strip() else None
        state_cands = set(state_match_candidates(clean_state))
        district_cands = set(district_match_candidates(clean_district))

        geo_clauses: list[dict[str, Any]] = []
        if clean_state:
            geo_clauses.append({"state": _ci_in_regex(state_match_candidates(clean_state))})
        if clean_district:
            geo_clauses.append({"district": _ci_in_regex(district_match_candidates(clean_district))})
        geo_filt: dict[str, Any] = {"$and": geo_clauses} if len(geo_clauses) > 1 else (geo_clauses[0] if geo_clauses else {})

        ev_filt: dict[str, Any] = (
            {"$and": [{"data_classification": {"$ne": "DEMO"}}, *geo_clauses]}
            if geo_clauses
            else {"data_classification": {"$ne": "DEMO"}}
        )
        event_rows = list(
            self.db["hazard_events"].find(
                ev_filt,
                {
                    "_id": 0, "event_id": 1, "source_id": 1, "hazard_type": 1, "title": 1,
                    "severity": 1, "data_classification": 1, "verification_status": 1,
                    "state": 1, "district": 1, "published_at": 1, "ingested_at": 1,
                },
            )
        )
        event_rows.sort(key=lambda d: d.get("published_at") or d.get("ingested_at") or "", reverse=True)

        alert_rows = []
        for a in self.db["alerts"].find(geo_filt):
            is_demo = bool(a.get("is_demo"))
            raw_cls = str(a.get("data_classification") or "").strip().upper()
            is_exp = bool(a.get("is_expired"))
            if is_demo or raw_cls == "DEMO":
                dtype = "DEMO"
            elif raw_cls == "HISTORICAL":
                dtype = "HISTORICAL"
            elif raw_cls == "STALE" or is_exp or a.get("alert_status") == "Expired":
                dtype = "STALE"
            else:
                dtype = "LIVE"
            alert_rows.append({
                "alert_id": a["alert_id"],
                "hazard_type": a.get("hazard_category"),
                "severity": a.get("severity"),
                "status": a.get("alert_status"),
                "review_status": a.get("officer_review_status"),
                "data_source_type": dtype,
                "region_name": a.get("affected_location"),
                "state": a.get("state"),
                "district": a.get("district"),
            })

        incident_rows = [
            {
                "incident_id": i["incident_id"],
                "hazard_category": i.get("hazard_category"),
                "title": i.get("title"),
                "severity": i.get("severity"),
                "status": i.get("status"),
                "region_name": i.get("location"),
                "state": i.get("state"),
                "district": i.get("district"),
                "updated_at": i.get("updated_at"),
            }
            for i in self.db["incidents"].find(geo_filt)
        ]
        inc_geo = {i["incident_id"]: (i.get("state"), i.get("district")) for i in incident_rows}

        action_rows = list(
            self.db["authority_actions"].find(
                geo_filt,
                {"_id": 0, "hazard_type": 1, "implementation_status": 1, "verification_badge": 1, "state": 1, "district": 1},
            )
        )
        resource_rows = list(
            self.db["resources"].find(
                geo_filt,
                {
                    "_id": 0, "resource_id": 1, "resource_type": 1, "availability_status": 1,
                    "quantity": 1, "verification_status": 1, "is_demo": 1, "state": 1,
                    "district": 1, "last_verified_at": 1,
                },
            )
        )
        inc_filter_for_children: dict[str, Any] = {"incident_id": {"$in": list(inc_geo.keys())}} if geo_clauses else {}
        if geo_clauses and not inc_geo:
            task_rows: list[dict[str, Any]] = []
            report_rows: list[dict[str, Any]] = []
        else:
            task_rows = [
                {
                    "task_id": t["task_id"],
                    "status": t.get("status"),
                    "state": inc_geo.get(t.get("incident_id"), (None, None))[0],
                    "district": inc_geo.get(t.get("incident_id"), (None, None))[1],
                }
                for t in self.db["response_tasks"].find(inc_filter_for_children)
            ]
            report_rows = [
                {
                    "report_id": fr["report_id"],
                    "verification_status": fr.get("verification_status"),
                    "state": inc_geo.get(fr.get("incident_id"), (None, None))[0],
                    "district": inc_geo.get(fr.get("incident_id"), (None, None))[1],
                }
                for fr in self.db["field_reports"].find(inc_filter_for_children)
            ]

        unattr_or: list[dict[str, Any]] = []
        if state_cands:
            unattr_or.append({"state": {"$in": [None, ""]}})
        if district_cands:
            unattr_or.append({"district": {"$in": [None, ""]}})
        if unattr_or:
            unattributed = {
                "events": int(self.db["hazard_events"].count_documents({"$and": [{"data_classification": {"$ne": "DEMO"}}, {"$or": unattr_or}]})),
                "alerts": int(self.db["alerts"].count_documents({"$or": unattr_or})),
                "incidents": int(self.db["incidents"].count_documents({"$or": unattr_or})),
            }
        else:
            unattributed = {"events": 0, "alerts": 0, "incidents": 0}

        hazards_out: list[dict[str, Any]] = []
        for slug, htype in HAZARD_SLUG_MAP.items():
            covering = self._hazard_sources_for(sources, htype)
            h_events = [e for e in event_rows if e.get("hazard_type") == htype]
            h_alerts_verified = [
                a for a in alert_rows
                if a.get("hazard_type") == htype and a.get("data_source_type") != "DEMO" and a.get("status") in ("Approved", "Active")
            ]
            derived = self._derive_hazard_state(htype, covering, h_events, active_verified_alerts=h_alerts_verified)
            h_alerts_active = [
                a for a in alert_rows
                if a.get("hazard_type") == htype and a.get("status") in ("New", "Under Review", "Approved", "Active")
            ]
            h_actions = [a for a in action_rows if a.get("hazard_type") == htype]
            hazards_out.append({
                "slug": slug,
                "hazard_type": htype,
                **derived,
                "active_alerts_count": len(h_alerts_active),
                "authority_actions_summary": {
                    "total": len(h_actions),
                    "not_started": sum(1 for a in h_actions if a["implementation_status"] == "Not Started"),
                    "completed": sum(1 for a in h_actions if a["implementation_status"] == "Completed"),
                    "verified": sum(1 for a in h_actions if a["implementation_status"] == "Verified"),
                    "pending_verification": sum(1 for a in h_actions if a["implementation_status"] == "Pending Verification"),
                    "in_progress": sum(1 for a in h_actions if a["implementation_status"] == "In Progress"),
                    "delayed": sum(1 for a in h_actions if a["implementation_status"] == "Delayed"),
                },
                "sources": [
                    {
                        "source_id": s["source_id"],
                        "source_name": s["source_name"],
                        "authority": s["authority"],
                        "config_status": s["config_status"],
                        "is_enabled": bool(s.get("enabled", 1)),
                        "last_success_at": s.get("last_success_at"),
                        "freshness_threshold_minutes": s["freshness_threshold_minutes"],
                    }
                    for s in covering
                ],
            })

        live_official_alerts = [a for a in alert_rows if a.get("data_source_type") == "LIVE" and a.get("status") in ("Approved", "Active")]
        pending_reviews = [a for a in alert_rows if a.get("data_source_type") == "LIVE" and a.get("review_status") in ("Pending Review", "Under Review")]
        active_incidents = [i for i in incident_rows if i.get("status") in ("Reported", "Verified", "Response Initiated", "In Progress")]
        available_resources = [r for r in resource_rows if r.get("availability_status") == "AVAILABLE"]
        open_tasks = [t for t in task_rows if t.get("status") in ("PENDING", "ACCEPTED", "IN_PROGRESS", "BLOCKED")]
        pending_field_reports = [fr for fr in report_rows if fr.get("verification_status") == "UNVERIFIED"]
        attention_events = [e for e in event_rows if e.get("data_classification") in ("LIVE", "UNVERIFIED")]

        action_status_counts = {st: 0 for st in AUTHORITY_ACTION_STATUSES}
        for act in action_rows:
            st = act.get("implementation_status")
            if st in action_status_counts:
                action_status_counts[st] += 1

        scope_level = "DISTRICT" if clean_district else ("STATE" if clean_state else "NATIONAL")
        return {
            "scope": {
                "level": scope_level,
                "country": "India",
                "state": clean_state,
                "district": clean_district,
                "label": (
                    f"{clean_district}, {clean_state}"
                    if clean_district and clean_state
                    else (clean_state if clean_state else "All India (National View)")
                ),
            },
            "unattributed_counts": unattributed,
            "summary_counts": {
                "hazards_total": len(hazards_out),
                "hazards_with_live_events": sum(1 for h in hazards_out if h["live_events_count"] > 0),
                "hazards_connected": sum(1 for h in hazards_out if h["connected_sources_count"] > 0),
                "hazards_unconfigured": sum(1 for h in hazards_out if h["data_state"] == "SOURCE NOT CONFIGURED"),
                "active_verified_warnings": len(live_official_alerts),
                "hazard_events_attention": len(attention_events),
                "pending_alert_reviews": len(pending_reviews),
                "active_incidents": len(active_incidents),
                "total_resources": len(resource_rows),
                "available_registered_resources": len(available_resources),
                "available_resource_units": sum(int(r.get("quantity") or 0) for r in available_resources),
                "open_tasks": len(open_tasks),
                "pending_field_reports": len(pending_field_reports),
                "total_field_reports": len(report_rows),
                "authority_actions_total": len(action_rows),
                "authority_actions_by_status": action_status_counts,
            },
            "readiness_breakdown": self._build_readiness_breakdown(resource_rows),
            "hazards": hazards_out,
        }

    def list_locations(
        self,
        state: str | None = None,
        district: str | None = None,
        location_type: str | None = None,
        include_nearby: bool = False,
    ) -> list[dict[str, Any]]:
        clean_state = canonical_state_name(state)
        clean_district = canonical_district_name(district)
        state_cands = set(state_match_candidates(clean_state))
        dist_cands = set(district_match_candidates(clean_district))

        ref_centroid = get_adm_centroid(clean_state, clean_district) if clean_state else None
        ref_lat, ref_lon = (ref_centroid[0], ref_centroid[1]) if ref_centroid else (None, None)

        rows = [
            _strip_mongo_id(d)
            for d in self.db["location_registry"].find({}).sort(
                [("location_type", 1), ("state", 1), ("district", 1), ("canonical_name", 1)]
            )
        ]

        matched: list[dict[str, Any]] = []
        for r in rows:
            assert r is not None
            if location_type and str(r.get("location_type") or "").upper() != location_type.strip().upper():
                continue
            r_state_low = str(r.get("state") or "").strip().lower()
            r_dist_low = str(r.get("district") or "").strip().lower()
            if state_cands and r_state_low not in state_cands:
                continue

            dist_km: float | None = None
            if ref_lat is not None and ref_lon is not None and r.get("latitude") is not None and r.get("longitude") is not None:
                dist_km = round(haversine_km(ref_lat, ref_lon, float(r["latitude"]), float(r["longitude"])), 1)
            r["distance_km"] = dist_km

            if dist_cands:
                if r_dist_low in dist_cands:
                    r["matches_selected_district"] = True
                    r["coverage_relation"] = "IN_SELECTED_DISTRICT"
                    matched.append(r)
                elif include_nearby and r.get("location_type") in ("WEATHER_STATION", "RIVER_GAUGE", "COASTAL_POINT") and r_state_low in state_cands:
                    r["matches_selected_district"] = False
                    r["coverage_relation"] = (
                        f"NEARBY_SAME_STATE_STATION ({r.get('district') or r.get('state')}, ~{dist_km} km from {clean_district})"
                        if dist_km is not None
                        else f"NEARBY_SAME_STATE_STATION ({r.get('district') or r.get('state')})"
                    )
                    matched.append(r)
            else:
                r["matches_selected_district"] = True
                r["coverage_relation"] = "IN_SELECTED_SCOPE"
                matched.append(r)

        if clean_state and clean_district:
            has_direct_district_weather = any(
                m.get("matches_selected_district")
                and m.get("location_type") in ("CITY_TOWN", "WEATHER_STATION", "MONITORING_STATION")
                for m in matched
            )
            if not has_direct_district_weather:
                cent = get_adm_centroid(clean_state, clean_district)
                if cent:
                    matched.insert(
                        0,
                        {
                            "location_id": f"dist::{clean_state}::{cent[2]}",
                            "location_type": "DISTRICT",
                            "canonical_name": f"{cent[2]} District Grid, {clean_state}",
                            "state": clean_state,
                            "district": cent[2],
                            "latitude": cent[0],
                            "longitude": cent[1],
                            "geographic_precision": "DISTRICT_GRID",
                            "source_provider": "Open-Meteo NWP Grid + GeoBoundaries ADM2",
                            "is_verified_boundary": 1,
                            "matches_selected_district": True,
                            "distance_km": 0.0,
                            "coverage_relation": "IN_SELECTED_DISTRICT",
                            "notes": "Verified ADM2 district centroid grid point; outside Yamnampet local ML training coverage.",
                        },
                    )
        matched.sort(
            key=lambda x: (
                0 if x.get("matches_selected_district") else 1,
                0 if x.get("location_type") in ("CITY_TOWN", "DISTRICT", "WEATHER_STATION") else 1,
                x.get("distance_km") if x.get("distance_km") is not None else 9999.0,
            )
        )
        return matched

    def list_model_registry(self, hazard_type: str | None = None) -> list[dict[str, Any]]:
        filt: dict[str, Any] = {}
        if hazard_type:
            _, resolved = self.resolve_hazard_type(hazard_type)
            filt["hazard_type"] = resolved
        docs = list(self.db["model_registry"].find(filt).sort([("hazard_type", 1), ("model_id", 1)]))
        out: list[dict[str, Any]] = []
        for d in docs:
            item = _strip_mongo_id(d)
            assert item is not None
            raw_locs = item.get("validated_location_ids")
            if isinstance(raw_locs, list):
                item["validated_location_ids"] = raw_locs
            else:
                try:
                    item["validated_location_ids"] = json.loads(raw_locs)
                except Exception:
                    item["validated_location_ids"] = []
            raw_metrics = item.get("evaluation_metrics_json")
            if isinstance(raw_metrics, dict):
                item["evaluation_metrics"] = raw_metrics
            else:
                try:
                    item["evaluation_metrics"] = json.loads(raw_metrics)
                except Exception:
                    item["evaluation_metrics"] = {}
            out.append(item)
        return out

    def is_model_validated_for_location(self, model_id: str, location_id: str | None) -> bool:
        if not location_id:
            return False
        doc = self.db["model_registry"].find_one({"model_id": model_id})
        if doc is None or doc.get("deployment_status") != "DEPLOYED_LOCAL_ONLY":
            return False
        raw_locs = doc.get("validated_location_ids")
        if isinstance(raw_locs, list):
            allowed = raw_locs
        else:
            try:
                allowed = json.loads(raw_locs)
            except Exception:
                return False
        return str(location_id).strip().lower() in [str(x).lower() for x in allowed]

    # ------------------------------------------------------------------
    # Phase 3B: Historical Weather Archive & Dataset Versioning
    # ------------------------------------------------------------------

    def list_weather_archival_locations(self) -> list[dict[str, Any]]:
        """Return verified Indian meteorological monitoring locations for historical weather archival."""
        docs = list(
            self.db["location_registry"].find(
                {
                    "location_type": {"$in": ["WEATHER_STATION", "CITY_TOWN", "COASTAL_POINT", "DISTRICT"]},
                    "latitude": {"$ne": None},
                    "longitude": {"$ne": None},
                }
            ).sort([("location_id", 1)])
        )
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def get_latest_weather_dates(self, source_id: str = "SRC-OPENMETEO-WEATHER") -> dict[str, str]:
        """Return {location_id: max_observed_date} for incremental weather archival resume."""
        pipeline = [
            {"$match": {"source_id": source_id}},
            {"$group": {"_id": "$location_id", "max_date": {"$max": "$observed_date"}}},
        ]
        rows = list(self.db["historical_weather_observations"].aggregate(pipeline))
        return {str(r["_id"]): str(r["max_date"]) for r in rows if r.get("_id") and r.get("max_date")}

    def list_historical_weather_observations(
        self,
        location_id: str | None = None,
        state: str | None = None,
        district: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        and_clauses: list[dict[str, Any]] = []
        if location_id and location_id.strip():
            and_clauses.append({"location_id": location_id.strip()})
        if state and state.strip():
            and_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
        if district and district.strip():
            and_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        lim = max(1, min(int(limit), 500))
        docs = list(
            self.db["historical_weather_observations"].find(filt).sort(
                [("observed_date", -1), ("location_id", 1)]
            ).limit(lim)
        )
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def register_and_archive_historical_dataset(
        self,
        dataset_name: str,
        hazard_type: str,
        version_tag: str,
        collection_method: str,
        geographic_coverage: str,
        raw_records: list[dict[str, Any]],
        source_id: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Validate, version, and persist historical multi-hazard records transactionally."""
        clean_name = _clean_required_text(dataset_name, "dataset_name", min_len=2, max_len=120)
        clean_tag = _clean_required_text(version_tag, "version_tag", min_len=1, max_len=64)
        clean_method = _clean_required_text(collection_method, "collection_method", min_len=2, max_len=200)
        clean_cov = _clean_required_text(geographic_coverage, "geographic_coverage", min_len=2, max_len=200)

        now_iso = _now_ist_iso()
        valid_rows: list[dict[str, Any]] = []
        rejected_reasons: list[str] = []

        for idx, raw in enumerate(raw_records):
            try:
                norm = validate_and_normalize_historical_record(raw)
                if not isinstance(norm.get("dedup_key"), str) or not norm["dedup_key"].strip():
                    raise ValueError("Missing or empty dedup_key.")
                valid_rows.append(norm)
            except ValueError as exc:
                rejected_reasons.append(f"row[{idx}]: {exc}")

        dates = sorted(r["observed_date"] for r in valid_rows)
        date_start = dates[0] if dates else None
        date_end = dates[-1] if dates else None

        if valid_rows and not rejected_reasons:
            val_status = "VALIDATED"
        elif valid_rows and rejected_reasons:
            val_status = "PARTIAL"
        else:
            val_status = "FAILED"

        payload_digest = hashlib.sha256(
            json.dumps(
                [
                    {
                        "dedup_key": r["dedup_key"],
                        "observed_at": r["observed_at"],
                        "measurements": r["measurements"],
                    }
                    for r in valid_rows
                ],
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        ds_id = f"HDS-{hashlib.sha256(f'{clean_name}|{clean_tag}'.encode('utf-8')).hexdigest()[:12].upper()}"
        expected_dedup_keys = {r["dedup_key"] for r in valid_rows}
        expected_record_ids = {r["record_id"] for r in valid_rows}

        def _tx(session: Any) -> tuple[int, int]:
            try:
                vres = self.db["historical_dataset_versions"].update_one(
                    {"_id": ds_id},
                    {
                        "$set": {
                            "collected_at": now_iso,
                            "date_start": date_start,
                            "date_end": date_end,
                            "valid_record_count": len(valid_rows),
                            "rejected_record_count": len(rejected_reasons),
                            "validation_status": val_status,
                            "checksum_sha256": payload_digest,
                            "notes": notes,
                        },
                        "$setOnInsert": {
                            "_id": ds_id,
                            "dataset_version_id": ds_id,
                            "dataset_name": clean_name,
                            "hazard_type": hazard_type,
                            "version_tag": clean_tag,
                            "schema_version": HISTORICAL_SCHEMA_VERSION,
                            "source_id": source_id,
                            "collection_method": clean_method,
                            "geographic_coverage": clean_cov,
                            "created_at": now_iso,
                        },
                    },
                    upsert=True,
                    session=session,
                )
            except DuplicateKeyError as exc:
                if _is_expected_archive_duplicate(exc, ds_id, set(), set()):
                    raise _ArchiveDuplicateKeyConflict("dataset_version") from None
                raise

            if getattr(vres, "matched_count", 0) > 0:
                existing_ds = self.db["historical_dataset_versions"].find_one({"_id": ds_id}, session=session)
                if existing_ds is not None and (
                    existing_ds.get("dataset_name") != clean_name or existing_ds.get("version_tag") != clean_tag
                ):
                    raise ConflictError(f"Dataset version '{ds_id}' conflicts with existing dataset metadata.")

            inserted = 0
            duplicates = 0
            rec_coll = self.db["historical_hazard_records"]
            for rec in valid_rows:
                rdoc = {
                    "_id": rec["record_id"],
                    "record_id": rec["record_id"],
                    "dataset_version_id": ds_id,
                    "hazard_type": rec["hazard_type"],
                    "source_id": rec["source_id"],
                    "source_record_id": rec["source_record_id"],
                    "location_id": rec.get("location_id"),
                    "state": rec.get("state"),
                    "district": rec.get("district"),
                    "latitude": rec["latitude"],
                    "longitude": rec["longitude"],
                    "geo_verification_status": rec["geo_verification_status"],
                    "observed_at": rec["observed_at"],
                    "observed_date": rec["observed_date"],
                    "timezone": rec["timezone"],
                    "data_classification": rec["data_classification"],
                    "quality_status": rec["quality_status"],
                    "is_forecast": rec["is_forecast"],
                    "measurements_json": rec["measurements_json"],
                    "attributes_json": rec["attributes_json"],
                    "dedup_key": rec["dedup_key"],
                    "retrieved_at": rec["retrieved_at"],
                    "created_at": now_iso,
                }
                try:
                    rres = rec_coll.update_one(
                        {"dedup_key": rec["dedup_key"]},
                        {"$setOnInsert": rdoc},
                        upsert=True,
                        session=session,
                    )
                except DuplicateKeyError as exc:
                    if _is_expected_archive_duplicate(exc, ds_id, expected_dedup_keys, expected_record_ids):
                        raise _ArchiveDuplicateKeyConflict("record_dedup") from None
                    raise
                if getattr(rres, "upserted_id", None) is not None or getattr(rres, "matched_count", 0) == 0:
                    inserted += 1
                else:
                    duplicates += 1
            return inserted, duplicates

        max_attempts = 4
        retried = False
        inserted = 0
        duplicates = 0
        for attempt in range(max_attempts):
            try:
                inserted, duplicates = self.ops._run_in_transaction("Historical dataset archival transaction failed", _tx)
                break
            except _ArchiveDuplicateKeyConflict:
                retried = True
                if attempt + 1 >= max_attempts:
                    raise RuntimeError(
                        "Historical dataset archival failed after concurrent duplicate-key retries (DuplicateKeyError)."
                    ) from None

        if retried:
            verified_ds = self.db["historical_dataset_versions"].find_one({"_id": ds_id})
            if verified_ds is None or verified_ds.get("dataset_name") != clean_name or verified_ds.get("version_tag") != clean_tag:
                raise RuntimeError("Historical dataset archival state verification failed after retry.")
        return {
            "dataset_version_id": ds_id,
            "validation_status": val_status,
            "valid_count": len(valid_rows),
            "rejected_count": len(rejected_reasons),
            "rejected_reasons": rejected_reasons[:10],
            "inserted": inserted,
            "duplicates": duplicates,
            "date_start": date_start,
            "date_end": date_end,
            "checksum_sha256": payload_digest,
        }

    def list_historical_dataset_versions(self, hazard_type: str | None = None) -> list[dict[str, Any]]:
        filt: dict[str, Any] = {"hazard_type": hazard_type} if hazard_type else {}
        docs = list(self.db["historical_dataset_versions"].find(filt).sort([("collected_at", -1)]))
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def list_historical_hazard_records(
        self,
        hazard_type: str | None = None,
        state: str | None = None,
        district: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        and_clauses: list[dict[str, Any]] = []
        if hazard_type:
            _, resolved = self.resolve_hazard_type(hazard_type)
            and_clauses.append({"hazard_type": resolved})
        if state and state.strip():
            and_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
        if district and district.strip():
            and_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        lim = max(1, min(int(limit), 500))
        docs = list(
            self.db["historical_hazard_records"].find(filt).sort([("observed_date", -1), ("record_id", 1)]).limit(lim)
        )
        out: list[dict[str, Any]] = []
        for d in docs:
            item = _strip_mongo_id(d)
            assert item is not None
            item["measurements"] = json.loads(item["measurements_json"])
            item["attributes"] = json.loads(item["attributes_json"])
            out.append(item)
        return out

    def build_heatwave_pilot_dataset_from_archive(
        self,
        location_id: str = "yamnampet-tg",
        limit_days: int = 120,
    ) -> dict[str, Any]:
        """Build 30-feature ML evaluation/training matrix in memory from historical_weather_observations."""
        rows = self.list_historical_weather_observations(location_id=location_id, limit=limit_days)
        X, y, target_dates = build_heatwave_ml_features_from_rows(rows)
        return {
            "location_id": location_id,
            "source_rows": len(rows),
            "feature_rows": int(len(X)),
            "feature_columns": list(X.columns),
            "date_start": str(target_dates.iloc[0]),
            "date_end": str(target_dates.iloc[-1]),
            "X": X,
            "y": y,
            "target_dates": target_dates,
        }

    def get_hazard_detail(
        self,
        slug: str,
        state: str | None = None,
        district: str | None = None,
    ) -> dict[str, Any]:
        canonical_slug, hazard_type = self.resolve_hazard_type(slug)
        overview = self.get_hazards_overview(state=state, district=district)
        hazard_entry = next(h for h in overview["hazards"] if h["slug"] == canonical_slug)

        ev_clauses: list[dict[str, Any]] = [
            {"hazard_type": hazard_type},
            {"data_classification": {"$ne": "DEMO"}},
        ]
        al_clauses: list[dict[str, Any]] = [{"hazard_category": hazard_type}]
        if state and state.strip():
            rx_s = _ci_in_regex(state_match_candidates(state))
            ev_clauses.append({"state": rx_s})
            al_clauses.append({"state": rx_s})
        if district and district.strip():
            rx_d = _ci_in_regex(district_match_candidates(district))
            ev_clauses.append({"district": rx_d})
            al_clauses.append({"district": rx_d})

        ev_proj = {
            "_id": 0, "event_id": 1, "source_id": 1, "source_name": 1, "issuing_authority": 1,
            "title": 1, "description": 1, "severity": 1, "original_severity": 1,
            "data_classification": 1, "verification_status": 1, "state": 1, "district": 1,
            "location_description": 1, "latitude": 1, "longitude": 1, "published_at": 1,
            "valid_from": 1, "valid_until": 1, "ingested_at": 1, "source_url": 1,
            "geo_verification_status": 1, "geographic_precision": 1, "source_confidence": 1,
            "correlation_group_id": 1, "correlation_note": 1,
        }
        events = list(self.db["hazard_events"].find({"$and": ev_clauses}, ev_proj))
        events.sort(key=lambda d: d.get("published_at") or d.get("ingested_at") or "", reverse=True)
        events = events[:50]

        alerts = []
        for a in self.db["alerts"].find({"$and": al_clauses}).sort([("updated_at", -1)]).limit(30):
            alerts.append({
                "alert_id": a["alert_id"],
                "hazard_type": a.get("hazard_category"),
                "title": a.get("title"),
                "region_name": a.get("affected_location"),
                "severity": a.get("severity"),
                "status": a.get("alert_status"),
                "review_status": a.get("officer_review_status"),
                "data_source_type": "DEMO" if bool(a.get("is_demo")) else "LIVE",
                "source_name": a.get("source"),
                "state": a.get("state"),
                "district": a.get("district"),
                "updated_at": a.get("updated_at"),
            })

        all_sources = self.list_sources()
        hazard_sources = self._hazard_sources_for(all_sources, hazard_type)
        observations = self.list_hazard_observations(hazard_type=hazard_type, state=state, district=district, limit=30)
        official_warnings = [
            e for e in events
            if e.get("verification_status") == "OFFICIAL_SOURCE" and e.get("data_classification") == "LIVE"
        ]
        historical_events = [e for e in events if e.get("data_classification") == "HISTORICAL"]
        current_events = [e for e in events if e.get("data_classification") in ("LIVE", "UNVERIFIED", "STALE")]

        return {
            "scope": overview["scope"],
            "unattributed_counts": overview["unattributed_counts"],
            "hazard": hazard_entry,
            "events": events,
            "current_events": current_events,
            "official_warnings": official_warnings,
            "historical_events": historical_events,
            "observations": observations,
            "alerts": alerts,
            "available_locations": self.list_locations(state=state, district=district, include_nearby=bool(state)),
            "models": self.list_model_registry(hazard_type=hazard_type),
            "sources_methodology": hazard_sources,
            "freshness": self.get_live_stream_state(),
        }

    # ------------------------------------------------------------------
    # Phase 3C: Authority Action Plan Implementation Tracker
    # ------------------------------------------------------------------

    @staticmethod
    def _clean_optional_text(raw: Any, max_len: int = 1000) -> str | None:
        if raw is None:
            return None
        val = str(raw).strip()
        if not val:
            return None
        if len(val) > max_len:
            raise ValidationError(f"Field exceeds maximum length of {max_len} characters.")
        return val

    def list_authority_actions(
        self,
        hazard_type: str | None = None,
        status: str | None = None,
        department: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> list[dict[str, Any]]:
        and_clauses: list[dict[str, Any]] = []
        if hazard_type:
            _, resolved = self.resolve_hazard_type(hazard_type)
            and_clauses.append({"hazard_type": resolved})
        if status:
            st = _validate_enum(status, AUTHORITY_ACTION_STATUSES, "implementation_status")
            and_clauses.append({"implementation_status": st})
        if department:
            and_clauses.append(
                {"responsible_department": {"$regex": f"^{re.escape(department.strip())}$", "$options": "i"}}
            )
        if state and state.strip():
            and_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
        if district and district.strip():
            and_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        docs = list(self.db["authority_actions"].find(filt).sort([("updated_at", -1)]))
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]

    def create_authority_action(
        self,
        payload: dict[str, Any],
        actor_user: dict[str, Any],
    ) -> dict[str, Any]:
        if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER may create authority action records.")

        _, hazard_type = self.resolve_hazard_type(str(payload.get("hazard_type") or ""))
        title = _clean_required_text(payload.get("action_title"), "action_title", max_len=240)
        purpose = _clean_required_text(payload.get("purpose"), "purpose", max_len=1200)
        dept = _clean_required_text(payload.get("responsible_department"), "responsible_department", max_len=140)
        priority = _validate_enum(payload.get("priority") or "Moderate", TASK_PRIORITIES, "priority")

        req_status = payload.get("implementation_status") or "Not Started"
        impl_status = _validate_enum(req_status, AUTHORITY_ACTION_STATUSES, "implementation_status")
        if impl_status == "Verified":
            raise ValidationError(
                "Actions cannot be created directly as Verified. Record progress first, then verify separately."
            )

        rec_code = self._clean_optional_text(payload.get("recommended_action_code"), max_len=80)
        state = self._clean_optional_text(payload.get("state"), max_len=100)
        district = self._clean_optional_text(payload.get("district"), max_len=100)
        due_date = self._clean_optional_text(payload.get("due_date"), max_len=40)
        remarks = self._clean_optional_text(payload.get("progress_remarks"), max_len=1500)
        evidence = self._clean_optional_text(payload.get("supporting_evidence"), max_len=1500)
        assigned_uid = self._clean_optional_text(payload.get("assigned_officer_user_id"), max_len=80)
        assigned_label = self._clean_optional_text(payload.get("assigned_officer_label"), max_len=140)
        badge = "Evidence Submitted" if evidence else "Administrator Recorded"

        action_id = f"ACT-{uuid.uuid4().hex[:10].upper()}"
        now = _now_ist_iso()
        actor_label = f"{actor_user['full_name']} ({actor_user['role']})"

        def _tx(session: Any) -> dict[str, Any]:
            resolved_label = assigned_label
            if assigned_uid:
                u_row = self.db["users"].find_one({"user_id": assigned_uid}, session=session)
                if u_row is None:
                    raise NotFoundError(f"Assigned officer '{assigned_uid}' not found.")
                resolved_label = resolved_label or f"{u_row['full_name']} ({u_row['role']})"

            doc = {
                "_id": action_id,
                "action_id": action_id,
                "hazard_type": hazard_type,
                "recommended_action_code": rec_code,
                "action_title": title,
                "purpose": purpose,
                "state": state,
                "district": district,
                "responsible_department": dept,
                "assigned_officer_user_id": assigned_uid,
                "assigned_officer_label": resolved_label,
                "priority": priority,
                "due_date": due_date,
                "implementation_status": impl_status,
                "verification_badge": badge,
                "progress_remarks": remarks,
                "supporting_evidence": evidence,
                "created_by_user_id": actor_user["user_id"],
                "created_by_label": actor_label,
                "last_modified_by_user_id": actor_user["user_id"],
                "last_modified_by_label": actor_label,
                "version": 1,
                "created_at": now,
                "updated_at": now,
            }
            self.db["authority_actions"].insert_one(doc, session=session)
            hid = self.ops._next_sequence("authority_action_history", "authority_action_history", session=session)
            self.db["authority_action_history"].insert_one(
                {
                    "_id": hid,
                    "id": hid,
                    "action_id": action_id,
                    "event_action": "CREATED",
                    "previous_status": None,
                    "new_status": impl_status,
                    "verification_badge": badge,
                    "actor_user_id": actor_user["user_id"],
                    "actor_label": actor_label,
                    "remarks": remarks,
                    "supporting_evidence": evidence,
                    "changed_at": now,
                },
                session=session,
            )
            return _strip_mongo_id(doc)  # type: ignore[return-value]

        return self.ops._run_in_transaction("Authority action creation transaction failed", _tx)

    def update_authority_action(
        self,
        action_id: str,
        payload: dict[str, Any],
        actor_user: dict[str, Any],
    ) -> dict[str, Any]:
        role = actor_user["role"]
        if role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER", "DEPARTMENT_OFFICER"):
            raise ForbiddenError("Your role cannot modify authority implementation records.")

        now = _now_ist_iso()
        actor_label = f"{actor_user['full_name']} ({role})"

        def _tx(session: Any) -> dict[str, Any]:
            current = self.db["authority_actions"].find_one({"action_id": action_id}, session=session)
            if current is None:
                raise NotFoundError(f"Authority action '{action_id}' not found.")

            if role == "DEPARTMENT_OFFICER":
                actor_dept = str(actor_user.get("department") or "").strip().lower()
                rec_dept = str(current.get("responsible_department") or "").strip().lower()
                if not actor_dept or actor_dept != rec_dept:
                    raise ForbiddenError(
                        "Department officers may only update actions assigned to their own department."
                    )

            new_status = current["implementation_status"]
            if "implementation_status" in payload and payload["implementation_status"] is not None:
                new_status = _validate_enum(
                    payload["implementation_status"],
                    AUTHORITY_ACTION_STATUSES,
                    "implementation_status",
                )
            if new_status == "Verified" and role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
                raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER may mark an action Verified.")

            new_evidence = (
                self._clean_optional_text(payload["supporting_evidence"], max_len=1500)
                if "supporting_evidence" in payload
                else current.get("supporting_evidence")
            )
            new_remarks = (
                self._clean_optional_text(payload["progress_remarks"], max_len=1500)
                if "progress_remarks" in payload
                else current.get("progress_remarks")
            )

            req_badge = payload.get("verification_badge")
            new_badge = current["verification_badge"]
            if req_badge is not None:
                validated_badge = _validate_enum(req_badge, AUTHORITY_VERIFICATION_BADGES, "verification_badge")
                if validated_badge in ("Officer Verified", "Official Source Confirmed"):
                    if role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
                        raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER may assign verification badges.")
                    if validated_badge == "Official Source Confirmed" and not new_evidence:
                        raise ValidationError(
                            "Official Source Confirmed requires supporting_evidence citing an official order or bulletin."
                        )
                new_badge = validated_badge
            elif new_status == "Verified":
                if not new_evidence:
                    raise ValidationError("Marking an action Verified requires supporting_evidence or reference details.")
                new_badge = "Officer Verified"
            elif new_status == "Completed" and current["verification_badge"] not in (
                "Officer Verified",
                "Official Source Confirmed",
            ):
                new_badge = "Evidence Submitted" if new_evidence else "Administrator Recorded"
            elif new_evidence and new_badge == "Administrator Recorded":
                new_badge = "Evidence Submitted"

            new_dept = current["responsible_department"]
            new_priority = current["priority"]
            new_due = current.get("due_date")
            new_assigned_uid = current.get("assigned_officer_user_id")
            new_assigned_label = current.get("assigned_officer_label")
            new_state = current.get("state")
            new_district = current.get("district")

            if role in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
                if "responsible_department" in payload and payload["responsible_department"] is not None:
                    new_dept = _clean_required_text(payload["responsible_department"], "responsible_department", max_len=140)
                if "priority" in payload and payload["priority"] is not None:
                    new_priority = _validate_enum(payload["priority"], TASK_PRIORITIES, "priority")
                if "due_date" in payload:
                    new_due = self._clean_optional_text(payload["due_date"], max_len=40)
                if "state" in payload:
                    new_state = self._clean_optional_text(payload["state"], max_len=100)
                if "district" in payload:
                    new_district = self._clean_optional_text(payload["district"], max_len=100)
                if "assigned_officer_user_id" in payload:
                    new_assigned_uid = self._clean_optional_text(payload["assigned_officer_user_id"], max_len=80)
                    if new_assigned_uid:
                        u_row = self.db["users"].find_one({"user_id": new_assigned_uid}, session=session)
                        if u_row is None:
                            raise NotFoundError(f"Assigned officer '{new_assigned_uid}' not found.")
                        new_assigned_label = (
                            self._clean_optional_text(payload.get("assigned_officer_label"), max_len=140)
                            or f"{u_row['full_name']} ({u_row['role']})"
                        )
                    else:
                        new_assigned_label = self._clean_optional_text(payload.get("assigned_officer_label"), max_len=140)
                elif "assigned_officer_label" in payload:
                    new_assigned_label = self._clean_optional_text(payload["assigned_officer_label"], max_len=140)

            event_action = (
                "VERIFIED"
                if new_status == "Verified" and current["implementation_status"] != "Verified"
                else ("STATUS_CHANGED" if new_status != current["implementation_status"] else "UPDATED")
            )

            aa_filter: dict[str, Any] = {
                "action_id": action_id,
                "implementation_status": current["implementation_status"],
                "updated_at": current["updated_at"],
            }
            if current.get("version") is not None:
                aa_filter["version"] = current["version"]
            else:
                aa_filter["version"] = None

            updated = self.db["authority_actions"].find_one_and_update(
                aa_filter,
                {
                    "$set": {
                        "state": new_state,
                        "district": new_district,
                        "responsible_department": new_dept,
                        "assigned_officer_user_id": new_assigned_uid,
                        "assigned_officer_label": new_assigned_label,
                        "priority": new_priority,
                        "due_date": new_due,
                        "implementation_status": new_status,
                        "verification_badge": new_badge,
                        "progress_remarks": new_remarks,
                        "supporting_evidence": new_evidence,
                        "last_modified_by_user_id": actor_user["user_id"],
                        "last_modified_by_label": actor_label,
                        "updated_at": now,
                    },
                    "$inc": {"version": 1},
                },
                return_document=ReturnDocument.AFTER,
                session=session,
            )
            if updated is None:
                raise ConflictError(f"Authority action '{action_id}' was modified concurrently; please retry.")

            hid = self.ops._next_sequence("authority_action_history", "authority_action_history", session=session)
            self.db["authority_action_history"].insert_one(
                {
                    "_id": hid,
                    "id": hid,
                    "action_id": action_id,
                    "event_action": event_action,
                    "previous_status": current["implementation_status"],
                    "new_status": new_status,
                    "verification_badge": new_badge,
                    "actor_user_id": actor_user["user_id"],
                    "actor_label": actor_label,
                    "remarks": new_remarks,
                    "supporting_evidence": new_evidence,
                    "changed_at": now,
                },
                session=session,
            )
            return _strip_mongo_id(updated)  # type: ignore[return-value]

        return self.ops._run_in_transaction("Authority action update transaction failed", _tx)

    def get_authority_action_history(self, action_id: str) -> list[dict[str, Any]]:
        if self.db["authority_actions"].find_one({"action_id": action_id}) is None:
            raise NotFoundError(f"Authority action '{action_id}' not found.")
        docs = list(self.db["authority_action_history"].find({"action_id": action_id}).sort([("id", -1)]))
        return [_strip_mongo_id(d) for d in docs]  # type: ignore[misc]
