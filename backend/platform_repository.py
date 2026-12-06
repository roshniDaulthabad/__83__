"""Extended platform repository for hazard ingestion, GIS regions, resources, tasks, field reports, and notifications."""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any
import uuid
from zoneinfo import ZoneInfo

try:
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
    from .evidence_storage import (
        EvidenceObject,
        EvidenceStorageBackend,
        build_evidence_storage,
        validate_evidence_signature,
    )
    from .ingestion.models import AdapterResult, ALL_HAZARD_TYPES, DATA_CLASSIFICATIONS, STANDARD_SEVERITIES
    from .notification_providers import (
        InAppDeliveryProvider,
        SMTPMailDeliveryProvider,
        UnconfiguredExternalProvider,
    )
    from .operations_repository import (
        ConflictError,
        ForbiddenError,
        NotFoundError,
        SQLiteOperationsRepository,
        ValidationError,
        _clean_required_text,
        _now_ist_iso,
        _validate_enum,
    )
except ImportError:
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
    from evidence_storage import (
        EvidenceObject,
        EvidenceStorageBackend,
        build_evidence_storage,
        validate_evidence_signature,
    )
    from ingestion.models import AdapterResult, ALL_HAZARD_TYPES, DATA_CLASSIFICATIONS, STANDARD_SEVERITIES
    from notification_providers import (
        InAppDeliveryProvider,
        SMTPMailDeliveryProvider,
        UnconfiguredExternalProvider,
    )
    from operations_repository import (
        ConflictError,
        ForbiddenError,
        NotFoundError,
        SQLiteOperationsRepository,
        ValidationError,
        _clean_required_text,
        _now_ist_iso,
        _validate_enum,
    )

BASE_DIR = Path(__file__).resolve().parent
_ENV_EV_DIR = os.getenv("AAROH_EVIDENCE_DIR", "").strip()
EVIDENCE_DIR = Path(_ENV_EV_DIR) if _ENV_EV_DIR else BASE_DIR / "data" / "evidence"
TIMEZONE = ZoneInfo("Asia/Kolkata")

RESOURCE_TYPES = (
    "Ambulance",
    "Hospital",
    "Medical Team",
    "Fire & Rescue Team",
    "NDRF/SDRF Team",
    "Shelter",
    "Food Supplies",
    "Drinking Water",
    "Rescue Vehicle",
    "Boats",
    "Emergency Equipment",
    "Other",
)

RESOURCE_STATUSES = ("AVAILABLE", "DEPLOYED", "UNAVAILABLE", "MAINTENANCE", "UNKNOWN")

DEPARTMENTS = (
    "District Administration",
    "Police",
    "Fire and Emergency Services",
    "Health",
    "Public Works",
    "Water Resources",
    "Power",
    "Transport",
    "Revenue Department",
    "Other",
)

TASK_STATUSES = ("PENDING", "ACCEPTED", "IN_PROGRESS", "BLOCKED", "COMPLETED", "CANCELLED")
TASK_PRIORITIES = ("Low", "Moderate", "High", "Critical")
ALLOWED_TASK_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "PENDING": ("ACCEPTED", "IN_PROGRESS", "BLOCKED", "CANCELLED"),
    "ACCEPTED": ("IN_PROGRESS", "BLOCKED", "COMPLETED", "CANCELLED"),
    "IN_PROGRESS": ("BLOCKED", "COMPLETED", "CANCELLED"),
    "BLOCKED": ("IN_PROGRESS", "CANCELLED"),
    "COMPLETED": (),
    "CANCELLED": (),
}

AUTHORITY_ACTION_STATUSES = (
    "Not Started",
    "In Progress",
    "Completed",
    "Pending Verification",
    "Verified",
    "Delayed",
)
AUTHORITY_VERIFICATION_BADGES = (
    "Administrator Recorded",
    "Evidence Submitted",
    "Officer Verified",
    "Official Source Confirmed",
)

HAZARD_SLUG_MAP: dict[str, str] = {
    "heatwave": "Heatwave",
    "flood": "Flood",
    "cyclone": "Cyclone",
    "earthquake": "Earthquake",
    "landslide": "Landslide",
    "drought": "Drought",
    "forest-fire": "Forest Fire",
    "severe-storm": "Severe Storm",
    "tsunami": "Tsunami",
}
HAZARD_DISPLAY_TO_SLUG: dict[str, str] = {v: k for k, v in HAZARD_SLUG_MAP.items()}
_SEVERITY_RANK: dict[str, int] = {"Low": 1, "Moderate": 2, "High": 3, "Critical": 4}

ALLOWED_EVIDENCE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".pdf", ".txt"}
MAX_EVIDENCE_BYTES = 2 * 1024 * 1024  # 2 MB


class PlatformRepository:
    """Composes over SQLiteOperationsRepository for all Master AAROH platform modules."""

    def __init__(
        self,
        ops_repo: SQLiteOperationsRepository,
        evidence_dir: Path | None = None,
        evidence_storage: EvidenceStorageBackend | None = None,
    ) -> None:
        self.ops = ops_repo
        self.evidence_dir = Path(evidence_dir) if evidence_dir is not None else EVIDENCE_DIR
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.evidence_storage: EvidenceStorageBackend = (
            evidence_storage
            if evidence_storage is not None
            else build_evidence_storage(self.evidence_dir, force_local=(evidence_dir is not None))
        )

    # ------------------------------------------------------------------
    # Regions, Ingestion, Hazard Events & Source Health
    # ------------------------------------------------------------------

    def list_regions(self, level: str | None = None, state: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if level:
            clauses.append("level = ?")
            params.append(level.strip().upper())
        if state:
            clauses.append("LOWER(state) = ?")
            params.append(state.strip().lower())
        sql = "SELECT * FROM geographic_regions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY level ASC, state ASC, name ASC"
        with self.ops._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def list_sources(self) -> list[dict[str, Any]]:
        self.refresh_staleness_and_expiry()
        with self.ops._connect() as conn:
            rows = conn.execute("SELECT * FROM source_registry ORDER BY source_id ASC").fetchall()
        return [dict(r) for r in rows]

    def list_ingestion_runs(self, source_id: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ingestion_runs"
        params: list[Any] = []
        if source_id:
            sql += " WHERE source_id = ?"
            params.append(source_id)
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(max(1, min(int(limit), 100)))
        with self.ops._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    _CORRELATION_FAMILIES = (
        frozenset(("Earthquake", "Tsunami")),
        frozenset(("Flood", "Severe Storm", "Cyclone", "Landslide")),
        frozenset(("Heatwave", "Drought")),
        frozenset(("Forest Fire",)),
    )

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

    def _correlate_event(
        self,
        conn: sqlite3.Connection,
        event_id: str,
        hazard_type: str,
        source_id: str,
        published_at: str | None,
        latitude: float | None,
        longitude: float | None,
        state: str | None,
    ) -> None:
        """Link independent cross-source bulletins spatially/temporally without merging records."""
        ev_dt = self._parse_iso_dt(published_at)
        candidates = conn.execute(
            """
            SELECT event_id, source_id, source_name, hazard_type, published_at,
                   latitude, longitude, state, correlation_group_id
            FROM hazard_events
            WHERE event_id != ? AND source_id != ? AND data_classification != 'DEMO'
            ORDER BY COALESCE(published_at, ingested_at) DESC
            LIMIT 120
            """,
            (event_id, source_id),
        ).fetchall()

        matched_ids: list[str] = []
        matched_sources: set[str] = {source_id}
        chosen_group_id: str | None = None

        for cand in candidates:
            if not self._hazards_correlate(hazard_type, cand["hazard_type"]):
                continue
            cand_dt = self._parse_iso_dt(cand["published_at"])
            if ev_dt and cand_dt and abs((ev_dt - cand_dt).total_seconds()) > 24 * 3600:
                continue

            spatial_match = False
            if (
                latitude is not None
                and longitude is not None
                and cand["latitude"] is not None
                and cand["longitude"] is not None
            ):
                if haversine_km(latitude, longitude, float(cand["latitude"]), float(cand["longitude"])) <= 150.0:
                    spatial_match = True
            elif state and cand["state"] and state.strip().lower() == cand["state"].strip().lower():
                spatial_match = True

            if spatial_match:
                matched_ids.append(cand["event_id"])
                matched_sources.add(cand["source_id"])
                if not chosen_group_id and cand["correlation_group_id"]:
                    chosen_group_id = cand["correlation_group_id"]

        if not matched_ids:
            return

        group_id = chosen_group_id or f"COR-{uuid.uuid4().hex[:10].upper()}"
        note = (
            f"Correlated across {len(matched_sources)} sources "
            f"({', '.join(sorted(matched_sources))}) within <=150 km / <=24h window. Records kept distinct."
        )
        all_group = [event_id, *matched_ids]
        placeholders = ",".join("?" for _ in all_group)
        conn.execute(
            f"UPDATE hazard_events SET correlation_group_id = ?, correlation_note = ? WHERE event_id IN ({placeholders})",
            [group_id, note, *all_group],
        )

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
        inserted = 0
        updated = 0
        duplicates = 0
        alerts_created = 0
        now_dt = datetime.now(TIMEZONE)
        now = now_dt.isoformat(timespec="seconds")

        with self.ops._connect() as conn:
            src_row = conn.execute(
                "SELECT * FROM source_registry WHERE source_id = ?",
                (result.source_id,),
            ).fetchone()
            if src_row is None:
                raise NotFoundError(f"Source '{result.source_id}' not found in registry.")

            for ev in result.events:
                effective_class = self._classify_ingested_event_freshness(
                    ev.data_classification,
                    ev.published_at,
                    ev.valid_until,
                    now_dt,
                )
                geo_prec = getattr(ev, "geographic_precision", "COORDINATE_POINT") or "COORDINATE_POINT"
                dkey = ev.dedup_key
                existing = conn.execute(
                    "SELECT event_id, title, description, severity, valid_until, linked_alert_id, geo_verification_status, data_classification FROM hazard_events WHERE dedup_key = ?",
                    (dkey,),
                ).fetchone()

                if existing is not None:
                    changed = (
                        existing["title"] != ev.title
                        or existing["description"] != ev.description
                        or existing["severity"] != ev.severity
                        or existing["valid_until"] != ev.valid_until
                        or existing["geo_verification_status"] != ev.geo_verification_status
                        or existing["data_classification"] != effective_class
                    )
                    if changed:
                        conn.execute(
                            """
                            UPDATE hazard_events
                            SET title = ?, description = ?, severity = ?, original_severity = ?,
                                valid_until = ?, latitude = ?, longitude = ?, state = ?, district = ?,
                                geo_verification_status = ?, geographic_precision = ?,
                                source_confidence = ?, raw_payload_excerpt = ?,
                                updated_at = ?, ingested_at = ?, data_classification = ?
                            WHERE event_id = ?
                            """,
                            (
                                ev.title,
                                ev.description,
                                ev.severity,
                                ev.original_severity,
                                ev.valid_until,
                                ev.latitude,
                                ev.longitude,
                                ev.state,
                                ev.district,
                                ev.geo_verification_status,
                                geo_prec,
                                ev.source_confidence,
                                ev.raw_payload_excerpt,
                                now,
                                now,
                                effective_class,
                                existing["event_id"],
                            ),
                        )
                        if existing["linked_alert_id"]:
                            conn.execute(
                                """
                                UPDATE alerts
                                SET title = ?, description = ?, severity = ?, original_severity = ?,
                                    valid_until = ?, state = ?, district = ?, latitude = ?, longitude = ?,
                                    data_classification = ?, updated_at = ?
                                WHERE alert_id = ?
                                """,
                                (
                                    ev.title,
                                    ev.description,
                                    ev.severity,
                                    ev.original_severity,
                                    ev.valid_until,
                                    ev.state,
                                    ev.district,
                                    ev.latitude,
                                    ev.longitude,
                                    effective_class,
                                    now,
                                    existing["linked_alert_id"],
                                ),
                            )
                        updated += 1
                    else:
                        conn.execute(
                            "UPDATE hazard_events SET ingested_at = ? WHERE event_id = ?",
                            (now, existing["event_id"]),
                        )
                        duplicates += 1
                    continue

                event_id = f"EVT-{uuid.uuid4().hex[:12].upper()}"
                alert_id = f"ALT-{uuid.uuid4().hex[:10].upper()}"
                is_demo = 1 if effective_class == "DEMO" else 0

                conn.execute(
                    """
                    INSERT INTO hazard_events (
                        event_id, hazard_type, title, description, severity, original_severity,
                        issuing_authority, source_id, source_name, source_url, source_event_id,
                        published_at, updated_at, valid_from, valid_until, latitude, longitude,
                        state, district, location_description, data_classification,
                        verification_status, ingested_at, raw_reference, dedup_key, linked_alert_id,
                        geo_verification_status, geographic_precision, source_confidence, raw_payload_excerpt
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)
                    """,
                    (
                        event_id,
                        ev.hazard_type,
                        ev.title,
                        ev.description,
                        ev.severity,
                        ev.original_severity,
                        ev.issuing_authority,
                        ev.source_id,
                        ev.source_name,
                        ev.source_url,
                        ev.source_event_id,
                        ev.published_at,
                        now,
                        ev.valid_from,
                        ev.valid_until,
                        ev.latitude,
                        ev.longitude,
                        ev.state,
                        ev.district,
                        ev.location_description,
                        effective_class,
                        ev.verification_status,
                        now,
                        ev.raw_reference,
                        dkey,
                        ev.geo_verification_status,
                        geo_prec,
                        ev.source_confidence,
                        ev.raw_payload_excerpt,
                    ),
                )

                if ev.state is None and ev.geo_verification_status in (
                    "COORDINATES_MISSING",
                    "UNATTRIBUTED",
                    "UNVERIFIED_CENTROID",
                ):
                    conn.execute(
                        """
                        INSERT INTO unresolved_locations_queue (
                            source_id, source_event_id, source_location_text,
                            latitude, longitude, hazard_type, reason, recorded_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ev.source_id,
                            ev.source_event_id,
                            ev.location_description,
                            ev.latitude,
                            ev.longitude,
                            ev.hazard_type,
                            f"Geographic status {ev.geo_verification_status}: no reliable State/District match.",
                            now,
                        ),
                    )

                should_emit_alert = bool(getattr(ev, "emit_alert", True)) and effective_class != "HISTORICAL"
                if should_emit_alert and ev.source_id == "SRC-NASA-FIRMS":
                    ev_day = (ev.published_at or now)[:10]
                    existing_alert = conn.execute(
                        """
                        SELECT alert_id FROM alerts
                        WHERE source = ? AND hazard_category = ?
                          AND COALESCE(state, '') = COALESCE(?, '')
                          AND COALESCE(district, '') = COALESCE(?, '')
                          AND substr(created_at, 1, 10) = ?
                          AND alert_status NOT IN ('Resolved', 'Expired')
                        LIMIT 1
                        """,
                        (ev.source_name, ev.hazard_type, ev.state, ev.district, ev_day),
                    ).fetchone()
                    if existing_alert is not None:
                        conn.execute(
                            "UPDATE hazard_events SET linked_alert_id = ? WHERE event_id = ?",
                            (existing_alert["alert_id"], event_id),
                        )
                        should_emit_alert = False

                if should_emit_alert:
                    # Connect incoming LIVE/external event to Unified Alert Centre in Pending Review
                    conn.execute(
                        """
                        INSERT INTO alerts (
                            alert_id, hazard_category, title, description, affected_location,
                            severity, source, is_demo, created_at, alert_status,
                            officer_review_status, reviewed_by, reviewed_at, review_reason,
                            operational_response_active, updated_at, review_auth_verified,
                            event_id, state, district, latitude, longitude,
                            original_severity, issuing_authority, valid_until, is_expired, data_classification
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'New', 'Pending Review', NULL, NULL, NULL, 0, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                        """,
                        (
                            alert_id,
                            ev.hazard_type,
                            ev.title,
                            ev.description,
                            ev.location_description,
                            ev.severity,
                            ev.source_name,
                            is_demo,
                            ev.published_at or now,
                            now,
                            event_id,
                            ev.state,
                            ev.district,
                            ev.latitude,
                            ev.longitude,
                            ev.original_severity,
                            ev.issuing_authority,
                            ev.valid_until,
                            effective_class,
                        ),
                    )
                    conn.execute(
                        "UPDATE hazard_events SET linked_alert_id = ? WHERE event_id = ?",
                        (alert_id, event_id),
                    )
                    self._insert_notification(
                        conn,
                        notification_type="NEW_ALERT_AWAITING_REVIEW",
                        title=f"New {ev.hazard_type} alert awaiting officer review",
                        message=f"{ev.title} ({ev.location_description}) from {ev.issuing_authority}.",
                        recipient_role="DISASTER_MANAGEMENT_OFFICER",
                        entity_type="alert",
                        entity_id=alert_id,
                    )
                    alerts_created += 1

                self._correlate_event(
                    conn,
                    event_id=event_id,
                    hazard_type=ev.hazard_type,
                    source_id=ev.source_id,
                    published_at=ev.published_at or now,
                    latitude=ev.latitude,
                    longitude=ev.longitude,
                    state=ev.state,
                )
                inserted += 1

            # Persist structured observations emitted by adapters (e.g. GloFAS discharge)
            obs_list = getattr(result, "observations", None) or []
            for obs in obs_list:
                existing_obs = conn.execute(
                    """
                    SELECT observation_id, metric_value, metric_text, valid_until, data_classification
                    FROM hazard_observations
                    WHERE observation_id = ?
                    """,
                    (obs["observation_id"],),
                ).fetchone()
                if existing_obs is not None:
                    obs_changed = (
                        existing_obs["metric_value"] != obs.get("metric_value")
                        or existing_obs["metric_text"] != obs.get("metric_text")
                        or existing_obs["valid_until"] != obs.get("valid_until")
                        or existing_obs["data_classification"] != obs.get("data_classification", "LIVE")
                    )
                    if obs_changed:
                        conn.execute(
                            """
                            UPDATE hazard_observations
                            SET metric_value = ?, metric_text = ?, unit = ?,
                                retrieved_at = ?, valid_from = ?, valid_until = ?,
                                data_classification = ?, quality_status = ?, methodology_note = ?
                            WHERE observation_id = ?
                            """,
                            (
                                obs.get("metric_value"),
                                obs.get("metric_text"),
                                obs.get("unit"),
                                now,
                                obs.get("valid_from"),
                                obs.get("valid_until"),
                                obs.get("data_classification", "LIVE"),
                                obs.get("quality_status", "VERIFIED"),
                                obs.get("methodology_note"),
                                obs["observation_id"],
                            ),
                        )
                        updated += 1
                    else:
                        conn.execute(
                            "UPDATE hazard_observations SET retrieved_at = ? WHERE observation_id = ?",
                            (now, obs["observation_id"]),
                        )
                        duplicates += 1
                else:
                    conn.execute(
                        """
                        INSERT INTO hazard_observations (
                            observation_id, source_id, hazard_type, observation_type,
                            canonical_location_id, source_location_name, state, district,
                            latitude, longitude, distance_km, geographic_precision,
                            metric_name, metric_value, metric_text, unit,
                            observed_at, retrieved_at, valid_from, valid_until,
                            data_classification, quality_status, methodology_note, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            obs["observation_id"],
                            result.source_id,
                            obs["hazard_type"],
                            obs["observation_type"],
                            obs.get("canonical_location_id"),
                            obs["source_location_name"],
                            obs.get("state"),
                            obs.get("district"),
                            obs.get("latitude"),
                            obs.get("longitude"),
                            obs.get("geographic_precision", "BASIN_NODE"),
                            obs["metric_name"],
                            obs.get("metric_value"),
                            obs.get("metric_text"),
                            obs.get("unit"),
                            obs["observed_at"],
                            now,
                            obs.get("valid_from"),
                            obs.get("valid_until"),
                            obs.get("data_classification", "LIVE"),
                            obs.get("quality_status", "VERIFIED"),
                            obs.get("methodology_note"),
                            now,
                        ),
                    )
                    inserted += 1

            events_inserted = inserted
            weather_obs_list = getattr(result, "weather_observations", None) or []
            weather_inserted = 0
            weather_duplicates = 0
            for wobs in weather_obs_list:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO historical_weather_observations (
                        weather_obs_id, source_id, location_id, location_name,
                        state, district, latitude, longitude,
                        observed_date, timezone,
                        temperature_2m_max, temperature_2m_min, temperature_2m_mean,
                        relative_humidity_2m_mean, wind_speed_10m_max, shortwave_radiation_sum,
                        precipitation_sum,
                        temperature_unit, humidity_unit, wind_speed_unit, radiation_unit,
                        precipitation_unit,
                        data_classification, quality_status, provider_name, api_endpoint,
                        is_forecast, retrieved_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        wobs["weather_obs_id"],
                        result.source_id,
                        wobs["location_id"],
                        wobs["location_name"],
                        wobs.get("state"),
                        wobs.get("district"),
                        float(wobs["latitude"]),
                        float(wobs["longitude"]),
                        wobs["observed_date"],
                        wobs.get("timezone", "Asia/Kolkata"),
                        float(wobs["temperature_2m_max"]),
                        float(wobs["temperature_2m_min"]),
                        float(wobs["temperature_2m_mean"]),
                        float(wobs["relative_humidity_2m_mean"]),
                        float(wobs["wind_speed_10m_max"]),
                        float(wobs["shortwave_radiation_sum"]),
                        float(wobs["precipitation_sum"]) if wobs.get("precipitation_sum") is not None else None,
                        wobs.get("temperature_unit", "°C"),
                        wobs.get("humidity_unit", "%"),
                        wobs.get("wind_speed_unit", "km/h"),
                        wobs.get("radiation_unit", "MJ/m²"),
                        wobs.get("precipitation_unit", "mm"),
                        wobs.get("data_classification", "HISTORICAL"),
                        wobs.get("quality_status", "VERIFIED"),
                        wobs.get("provider_name", "Open-Meteo Historical Weather API (ERA5)"),
                        wobs["api_endpoint"],
                        int(wobs.get("is_forecast", 0)),
                        wobs.get("retrieved_at", now),
                        now,
                    ),
                )
                if cur.rowcount == 1:
                    weather_inserted += 1
                else:
                    weather_duplicates += 1

            inserted += weather_inserted
            duplicates += weather_duplicates

            if weather_obs_list or result.source_id == "SRC-OPENMETEO-WEATHER":
                total_records = conn.execute(
                    "SELECT COUNT(*) FROM historical_weather_observations WHERE source_id = ?",
                    (result.source_id,),
                ).fetchone()[0]
            else:
                events_total = conn.execute(
                    "SELECT COUNT(*) FROM hazard_events WHERE source_id = ?",
                    (result.source_id,),
                ).fetchone()[0]
                obs_total = conn.execute(
                    "SELECT COUNT(*) FROM hazard_observations WHERE source_id = ?",
                    (result.source_id,),
                ).fetchone()[0]
                total_records = events_total + obs_total
            last_success = now if result.status in ("CONNECTED", "DEGRADED") else src_row["last_success_at"]
            last_err_at = now if result.status in ("FAILED", "DEGRADED") else src_row["last_error_at"]
            latest_ev = result.latest_event_at or src_row["latest_event_at"]

            conn.execute(
                """
                UPDATE source_registry
                SET config_status = ?,
                    last_attempted_at = ?,
                    last_success_at = ?,
                    last_error_at = ?,
                    latest_event_at = ?,
                    records_ingested = ?,
                    last_error = ?,
                    last_duration_ms = ?
                WHERE source_id = ?
                """,
                (
                    result.status,
                    finished_at,
                    last_success,
                    last_err_at,
                    latest_ev,
                    int(total_records),
                    result.error_message,
                    duration_ms,
                    result.source_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO ingestion_runs (
                    run_id, source_id, started_at, finished_at, status,
                    fetched_count, inserted_count, updated_count, duplicate_count,
                    error_message, attempts, duration_ms, trigger_mode
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    result.source_id,
                    started_at,
                    finished_at,
                    result.status,
                    len(result.events) + len(obs_list) + len(weather_obs_list),
                    inserted,
                    updated,
                    duplicates,
                    result.error_message,
                    int(attempts),
                    duration_ms,
                    trigger_mode,
                ),
            )

        return {
            "inserted": inserted,
            "updated": updated,
            "duplicates": duplicates,
            "alerts_created": alerts_created,
        }

    def refresh_staleness_and_expiry(self) -> None:
        now_dt = datetime.now(TIMEZONE)
        now_iso = now_dt.isoformat(timespec="seconds")
        with self.ops._connect() as conn:
            sources = conn.execute("SELECT * FROM source_registry").fetchall()
            for src in sources:
                if src["config_status"] == "CONNECTED" and src["last_success_at"]:
                    try:
                        last_ok = datetime.fromisoformat(src["last_success_at"])
                        age_min = (now_dt - last_ok).total_seconds() / 60.0
                        if age_min > src["freshness_threshold_minutes"]:
                            conn.execute(
                                "UPDATE source_registry SET config_status = 'STALE' WHERE source_id = ?",
                                (src["source_id"],),
                            )
                            conn.execute(
                                """
                                UPDATE hazard_events
                                SET data_classification = 'STALE'
                                WHERE source_id = ? AND data_classification = 'LIVE'
                                """,
                                (src["source_id"],),
                            )
                    except ValueError:
                        pass

            # Expire alerts and mark expired hazard_events STALE when valid_until has elapsed
            open_alerts = conn.execute(
                "SELECT alert_id, valid_until FROM alerts WHERE valid_until IS NOT NULL AND alert_status != 'Resolved' AND alert_status != 'Expired'"
            ).fetchall()
            for row in open_alerts:
                try:
                    exp_dt = datetime.fromisoformat(row["valid_until"])
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=TIMEZONE)
                    if exp_dt < now_dt:
                        conn.execute(
                            "UPDATE alerts SET alert_status = 'Expired', is_expired = 1, updated_at = ? WHERE alert_id = ?",
                            (now_iso, row["alert_id"]),
                        )
                except ValueError:
                    pass

            live_events_with_exp = conn.execute(
                "SELECT event_id, valid_until, published_at FROM hazard_events WHERE data_classification = 'LIVE'"
            ).fetchall()
            for row in live_events_with_exp:
                try:
                    if row["valid_until"]:
                        exp_dt = datetime.fromisoformat(row["valid_until"])
                        if exp_dt.tzinfo is None:
                            exp_dt = exp_dt.replace(tzinfo=TIMEZONE)
                        if exp_dt < now_dt:
                            conn.execute(
                                "UPDATE hazard_events SET data_classification = 'STALE' WHERE event_id = ?",
                                (row["event_id"],),
                            )
                            conn.execute(
                                "UPDATE alerts SET data_classification = 'STALE' WHERE event_id = ? AND is_demo = 0",
                                (row["event_id"],),
                            )
                            continue
                    if row["published_at"]:
                        pub_dt = self._parse_iso_dt(row["published_at"])
                        if pub_dt is not None and (now_dt - pub_dt) > timedelta(days=14):
                            conn.execute(
                                "UPDATE hazard_events SET data_classification = 'HISTORICAL' WHERE event_id = ?",
                                (row["event_id"],),
                            )
                            conn.execute(
                                "UPDATE alerts SET data_classification = 'HISTORICAL' WHERE event_id = ? AND is_demo = 0",
                                (row["event_id"],),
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
        clauses: list[str] = []
        params: list[Any] = []

        if hazard_type:
            clauses.append("hazard_type = ?")
            params.append(_validate_enum(hazard_type, ALL_HAZARD_TYPES, "hazard_type"))
        if severity:
            clauses.append("severity = ?")
            params.append(_validate_enum(severity, STANDARD_SEVERITIES, "severity"))
        if classification:
            clauses.append("data_classification = ?")
            params.append(_validate_enum(classification, DATA_CLASSIFICATIONS, "classification"))
        if geo_verification_status:
            clauses.append("geo_verification_status = ?")
            params.append(geo_verification_status.strip().upper())
        if inside_india_only:
            clauses.append("COALESCE(geo_verification_status, 'UNVERIFIED') != 'OUTSIDE_INDIA'")
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)
        if source_id:
            clauses.append("source_id = ?")
            params.append(source_id.strip())
        if hours is not None and hours > 0:
            cutoff = (datetime.now(TIMEZONE) - timedelta(hours=int(hours))).isoformat(timespec="seconds")
            clauses.append("COALESCE(published_at, ingested_at) >= ?")
            params.append(cutoff)
        if query and query.strip():
            q = f"%{query.strip().lower()}%"
            clauses.append(
                "(LOWER(title) LIKE ? OR LOWER(description) LIKE ? OR LOWER(location_description) LIKE ?)"
            )
            params.extend([q, q, q])

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        page_num = max(1, int(page))
        size_num = max(1, min(int(page_size), 200))
        offset = (page_num - 1) * size_num

        with self.ops._connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM hazard_events{where_sql}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM hazard_events{where_sql} ORDER BY COALESCE(published_at, ingested_at) DESC, event_id ASC LIMIT ? OFFSET ?",
                [*params, size_num, offset],
            ).fetchall()

        return {
            "total": int(total),
            "page": page_num,
            "page_size": size_num,
            "events": [dict(r) for r in rows],
        }

    def get_hazard_event(self, event_id: str) -> dict[str, Any]:
        cleaned_id = _clean_required_text(event_id, "event_id", min_len=3, max_len=40)
        with self.ops._connect() as conn:
            row = conn.execute("SELECT * FROM hazard_events WHERE event_id = ?", (cleaned_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Hazard event '{cleaned_id}' not found.")
            event = dict(row)
            related_incidents: list[dict[str, Any]] = []
            if event.get("linked_alert_id"):
                inc_rows = conn.execute(
                    "SELECT incident_id, title, hazard_category, severity, status, location FROM incidents WHERE linked_alert_id = ?",
                    (event["linked_alert_id"],),
                ).fetchall()
                related_incidents = [dict(r) for r in inc_rows]
            event["related_incidents"] = related_incidents

            correlated: list[dict[str, Any]] = []
            if event.get("correlation_group_id"):
                c_rows = conn.execute(
                    """
                    SELECT event_id, source_id, source_name, hazard_type, title,
                           severity, original_severity, published_at, state, district
                    FROM hazard_events
                    WHERE correlation_group_id = ? AND event_id != ?
                    ORDER BY COALESCE(published_at, ingested_at) DESC
                    """,
                    (event["correlation_group_id"], cleaned_id),
                ).fetchall()
                correlated = [dict(r) for r in c_rows]
            event["correlated_events"] = correlated
        return event

    def get_geographic_summary(
        self,
        classification: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if classification:
            clauses.append("data_classification = ?")
            params.append(_validate_enum(classification, DATA_CLASSIFICATIONS, "classification"))
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""

        with self.ops._connect() as conn:
            by_class = {
                r["data_classification"]: r["cnt"]
                for r in conn.execute(
                    "SELECT data_classification, COUNT(*) AS cnt FROM hazard_events GROUP BY data_classification"
                ).fetchall()
            }
            by_hazard = [
                {"hazard_type": r["hazard_type"], "count": r["cnt"]}
                for r in conn.execute(
                    f"SELECT hazard_type, COUNT(*) AS cnt FROM hazard_events{where_sql} GROUP BY hazard_type ORDER BY cnt DESC",
                    params,
                ).fetchall()
            ]
            by_severity = [
                {"severity": r["severity"], "count": r["cnt"]}
                for r in conn.execute(
                    f"SELECT severity, COUNT(*) AS cnt FROM hazard_events{where_sql} GROUP BY severity",
                    params,
                ).fetchall()
            ]
            by_state = [
                {"state": r["state"] or "Unmapped / All-India", "count": r["cnt"]}
                for r in conn.execute(
                    f"SELECT state, COUNT(*) AS cnt FROM hazard_events{where_sql} GROUP BY state ORDER BY cnt DESC",
                    params,
                ).fetchall()
            ]
            pending_reviews = conn.execute(
                "SELECT COUNT(*) FROM alerts WHERE officer_review_status IN ('Pending Review', 'Under Review')"
            ).fetchone()[0]
            active_incidents = conn.execute(
                "SELECT COUNT(*) FROM incidents WHERE status NOT IN ('Resolved', 'Closed')"
            ).fetchone()[0]
            demo_alert_count = conn.execute(
                "SELECT COUNT(*) FROM alerts WHERE is_demo = 1"
            ).fetchone()[0]
            live_alert_count = conn.execute(
                "SELECT COUNT(*) FROM alerts WHERE is_demo = 0"
            ).fetchone()[0]
            sources = [
                dict(r)
                for r in conn.execute(
                    "SELECT source_id, source_name, config_status, last_success_at, records_ingested FROM source_registry ORDER BY source_id"
                ).fetchall()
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
        alert = self.ops.get_alert(alert_id)
        if alert["officer_review_status"] == "Rejected":
            raise ConflictError("Cannot convert a rejected alert into an operational incident.")

        incident = self.ops.create_incident(
            hazard_category=alert["hazard_category"],
            title=title or alert["title"],
            location=alert["affected_location"],
            description=description or alert["description"],
            severity=alert["severity"],
            actor_user=actor_user,
            linked_alert_id=alert["alert_id"],
            assigned_department=assigned_department,
        )
        with self.ops._connect() as conn:
            self._insert_notification(
                conn,
                notification_type="INCIDENT_CREATED_FROM_ALERT",
                title=f"Incident {incident['incident_id']} created from {alert['alert_id']}",
                message=f"{incident['title']} at {incident['location']}.",
                recipient_role="DISASTER_MANAGEMENT_OFFICER",
                recipient_department=assigned_department,
                entity_type="incident",
                entity_id=incident["incident_id"],
            )
        return incident

    # ------------------------------------------------------------------
    # Resource Management
    # ------------------------------------------------------------------

    @staticmethod
    def _serialize_resource(row: sqlite3.Row, include_contact: bool) -> dict[str, Any]:
        d = dict(row)
        d["is_demo"] = bool(d["is_demo"])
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
        clauses: list[str] = []
        params: list[Any] = []
        if resource_type:
            clauses.append("resource_type = ?")
            params.append(_validate_enum(resource_type, RESOURCE_TYPES, "resource_type"))
        if availability_status:
            clauses.append("availability_status = ?")
            params.append(_validate_enum(availability_status, RESOURCE_STATUSES, "availability_status"))
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)
        if query and query.strip():
            q = f"%{query.strip().lower()}%"
            clauses.append(
                "(LOWER(resource_name) LIKE ? OR LOWER(organization) LIKE ? OR LOWER(location) LIKE ?)"
            )
            params.extend([q, q, q])

        sql = "SELECT * FROM resources"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY state ASC, resource_type ASC, resource_id ASC"
        with self.ops._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._serialize_resource(r, include_contact) for r in rows]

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

        with self.ops._connect() as conn:
            conn.execute(
                """
                INSERT INTO resources (
                    resource_id, resource_type, resource_name, organization,
                    state, district, location, latitude, longitude,
                    availability_status, quantity, unit, contact_info,
                    last_verified_at, source_label, verification_status,
                    is_demo, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid, rtype, rname, org, state, district, loc, lat, lon,
                    status, qty, unit, contact, now, source_label, ver_status, is_demo, now, now,
                ),
            )
            conn.execute(
                """
                INSERT INTO resource_assignments (
                    resource_id, incident_id, action, quantity_allocated,
                    actor_user_id, actor_label, note, created_at
                ) VALUES (?, NULL, 'registered', ?, ?, ?, ?, ?)
                """,
                (rid, qty, actor_user["user_id"], actor_label, f"Registered resource ({source_label}).", now),
            )
            row = conn.execute("SELECT * FROM resources WHERE resource_id = ?", (rid,)).fetchone()
        return self._serialize_resource(row, include_contact=True)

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

        with self.ops._connect() as conn:
            res = conn.execute("SELECT * FROM resources WHERE resource_id = ?", (cleaned_id,)).fetchone()
            if res is None:
                raise NotFoundError(f"Resource '{cleaned_id}' not found.")

            cleaned_inc_id: str | None = None
            if incident_id and str(incident_id).strip():
                cleaned_inc_id = _clean_required_text(incident_id, "incident_id", min_len=3, max_len=40)
                if conn.execute("SELECT 1 FROM incidents WHERE incident_id = ?", (cleaned_inc_id,)).fetchone() is None:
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

            conn.execute(
                "UPDATE resources SET availability_status = ?, last_verified_at = ?, updated_at = ? WHERE resource_id = ?",
                (target_status, now, now, cleaned_id),
            )
            conn.execute(
                """
                INSERT INTO resource_assignments (
                    resource_id, incident_id, action, quantity_allocated,
                    actor_user_id, actor_label, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cleaned_id,
                    cleaned_inc_id,
                    hist_action,
                    max(1, int(quantity_allocated)),
                    actor_user["user_id"],
                    actor_label,
                    cleaned_note,
                    now,
                ),
            )
            if hist_action == "deployed":
                self._insert_notification(
                    conn,
                    notification_type="RESOURCE_DEPLOYED",
                    title=f"Resource {res['resource_name']} deployed",
                    message=f"Assigned to {cleaned_inc_id}: {cleaned_note}",
                    recipient_role="DISASTER_MANAGEMENT_OFFICER",
                    entity_type="resource",
                    entity_id=cleaned_id,
                )
            updated = conn.execute("SELECT * FROM resources WHERE resource_id = ?", (cleaned_id,)).fetchone()
            history = [
                dict(h)
                for h in conn.execute(
                    "SELECT * FROM resource_assignments WHERE resource_id = ? ORDER BY id ASC",
                    (cleaned_id,),
                ).fetchall()
            ]
        out = self._serialize_resource(updated, include_contact=True)
        out["history"] = history
        return out

    def get_resource_history(self, resource_id: str) -> list[dict[str, Any]]:
        cleaned_id = _clean_required_text(resource_id, "resource_id", min_len=3, max_len=40)
        with self.ops._connect() as conn:
            if conn.execute("SELECT 1 FROM resources WHERE resource_id = ?", (cleaned_id,)).fetchone() is None:
                raise NotFoundError(f"Resource '{cleaned_id}' not found.")
            rows = conn.execute(
                "SELECT * FROM resource_assignments WHERE resource_id = ? ORDER BY id ASC",
                (cleaned_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Department Coordination & Response Tasks
    # ------------------------------------------------------------------

    def list_tasks_for_user(
        self,
        current_user: dict[str, Any],
        department: str | None = None,
        status: str | None = None,
        incident_id: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        role = current_user["role"]
        uid = current_user["user_id"]

        if role == "DEPARTMENT_OFFICER":
            dept = (current_user.get("department") or "").strip().lower()
            if dept:
                clauses.append("(t.assigned_user_id = ? OR LOWER(t.department) = ?)")
                params.extend([uid, dept])
            else:
                clauses.append("t.assigned_user_id = ?")
                params.append(uid)
        elif role == "FIELD_RESPONDER":
            clauses.append("t.assigned_user_id = ?")
            params.append(uid)
        elif role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Insufficient permissions to view tasks.")

        if department:
            clauses.append("LOWER(t.department) = ?")
            params.append(department.strip().lower())
        if status:
            clauses.append("t.status = ?")
            params.append(_validate_enum(status, TASK_STATUSES, "status"))
        if incident_id:
            clauses.append("t.incident_id = ?")
            params.append(incident_id.strip())
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(i.state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(i.district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)

        sql = (
            "SELECT t.*, i.state AS incident_state, i.district AS incident_district "
            "FROM response_tasks t LEFT JOIN incidents i ON i.incident_id = t.incident_id"
        )
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY t.created_at DESC, t.task_id DESC"
        with self.ops._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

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

        with self.ops._connect() as conn:
            if conn.execute("SELECT 1 FROM incidents WHERE incident_id = ?", (inc_id,)).fetchone() is None:
                raise NotFoundError(f"Incident '{inc_id}' not found.")
            if assigned_uid:
                if conn.execute("SELECT 1 FROM users WHERE user_id = ? AND status = 'ACTIVE'", (assigned_uid,)).fetchone() is None:
                    raise NotFoundError(f"Active assignee '{assigned_uid}' not found.")

            conn.execute(
                """
                INSERT INTO response_tasks (
                    task_id, incident_id, department, assigned_user_id, title,
                    description, priority, due_at, status, completion_notes,
                    created_by_user_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', NULL, ?, ?, ?)
                """,
                (tid, inc_id, dept, assigned_uid, title, desc, priority, due_at, actor_user["user_id"], now, now),
            )
            conn.execute(
                """
                INSERT INTO task_history (
                    task_id, action, previous_status, new_status,
                    actor_user_id, actor_label, note, changed_at
                ) VALUES (?, 'created', NULL, 'PENDING', ?, ?, ?, ?)
                """,
                (tid, actor_user["user_id"], actor_label, f"Task assigned to {dept}.", now),
            )
            self._insert_notification(
                conn,
                notification_type="TASK_ASSIGNED",
                title=f"Response task {tid} assigned ({dept})",
                message=f"{title} for incident {inc_id} (Priority: {priority}).",
                recipient_user_id=assigned_uid,
                recipient_department=dept,
                entity_type="task",
                entity_id=tid,
            )
            row = conn.execute("SELECT * FROM response_tasks WHERE task_id = ?", (tid,)).fetchone()
        return dict(row)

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

        with self.ops._connect() as conn:
            task = conn.execute("SELECT * FROM response_tasks WHERE task_id = ?", (cleaned_tid,)).fetchone()
            if task is None:
                raise NotFoundError(f"Task '{cleaned_tid}' not found.")

            role = actor_user["role"]
            uid = actor_user["user_id"]
            if role == "ADMIN" or role == "DISASTER_MANAGEMENT_OFFICER":
                pass
            elif role == "DEPARTMENT_OFFICER":
                user_dept = (actor_user.get("department") or "").strip().lower()
                if task["assigned_user_id"] != uid and (not user_dept or task["department"].strip().lower() != user_dept):
                    raise ForbiddenError("You can only update tasks assigned to your department or user ID.")
                if target_status == "CANCELLED":
                    raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can cancel tasks.")
            elif role == "FIELD_RESPONDER":
                if task["assigned_user_id"] != uid:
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

            comp_notes = cleaned_note if target_status == "COMPLETED" else task["completion_notes"]
            conn.execute(
                "UPDATE response_tasks SET status = ?, completion_notes = ?, updated_at = ? WHERE task_id = ?",
                (target_status, comp_notes, now, cleaned_tid),
            )
            conn.execute(
                """
                INSERT INTO task_history (
                    task_id, action, previous_status, new_status,
                    actor_user_id, actor_label, note, changed_at
                ) VALUES (?, 'status_updated', ?, ?, ?, ?, ?, ?)
                """,
                (cleaned_tid, cur_status, target_status, actor_user["user_id"], actor_label, cleaned_note, now),
            )
            updated = conn.execute("SELECT * FROM response_tasks WHERE task_id = ?", (cleaned_tid,)).fetchone()
            history = [
                dict(h)
                for h in conn.execute("SELECT * FROM task_history WHERE task_id = ? ORDER BY id ASC", (cleaned_tid,)).fetchall()
            ]
        out = dict(updated)
        out["history"] = history
        return out

    def get_task_history(self, task_id: str, current_user: dict[str, Any]) -> list[dict[str, Any]]:
        cleaned_tid = _clean_required_text(task_id, "task_id", min_len=3, max_len=40)
        with self.ops._connect() as conn:
            task = conn.execute("SELECT * FROM response_tasks WHERE task_id = ?", (cleaned_tid,)).fetchone()
            if task is None:
                raise NotFoundError(f"Task '{cleaned_tid}' not found.")
            role = current_user["role"]
            uid = current_user["user_id"]
            if role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
                user_dept = (current_user.get("department") or "").strip().lower()
                allowed = task["assigned_user_id"] == uid or (
                    role == "DEPARTMENT_OFFICER" and bool(user_dept) and task["department"].strip().lower() == user_dept
                )
                if not allowed:
                    raise ForbiddenError("Insufficient permissions to view this task history.")
            rows = conn.execute(
                "SELECT * FROM task_history WHERE task_id = ? ORDER BY id ASC",
                (cleaned_tid,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Field Reporting, Verification & Secure Evidence
    # ------------------------------------------------------------------

    def list_field_reports_for_user(
        self,
        current_user: dict[str, Any],
        incident_id: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> list[dict[str, Any]]:
        role = current_user["role"]
        uid = current_user["user_id"]
        clauses: list[str] = []
        params: list[Any] = []

        if role == "FIELD_RESPONDER":
            clauses.append(
                "(fr.reporter_user_id = ? OR EXISTS (SELECT 1 FROM incidents i WHERE i.incident_id = fr.incident_id AND i.assigned_user_id = ?))"
            )
            params.extend([uid, uid])
        elif role == "DEPARTMENT_OFFICER":
            dept = (current_user.get("department") or "").strip().lower()
            if dept:
                clauses.append(
                    "EXISTS (SELECT 1 FROM incidents i WHERE i.incident_id = fr.incident_id AND (i.assigned_user_id = ? OR LOWER(COALESCE(i.assigned_department, '')) = ?))"
                )
                params.extend([uid, dept])
            else:
                clauses.append(
                    "EXISTS (SELECT 1 FROM incidents i WHERE i.incident_id = fr.incident_id AND i.assigned_user_id = ?)"
                )
                params.append(uid)
        elif role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Insufficient permissions to view field reports.")

        if incident_id:
            clauses.append("fr.incident_id = ?")
            params.append(incident_id.strip())
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(inc.state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(inc.district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.ops._connect() as conn:
            rows = conn.execute(
                f"SELECT fr.*, inc.state AS incident_state, inc.district AS incident_district "
                f"FROM field_reports fr LEFT JOIN incidents inc ON inc.incident_id = fr.incident_id"
                f"{where_sql} ORDER BY fr.created_at DESC",
                params,
            ).fetchall()
            reports = []
            for r in rows:
                rep = dict(r)
                ev_rows = conn.execute(
                    "SELECT evidence_id, original_filename, mime_type, size_bytes, sha256, created_at FROM evidence_metadata WHERE report_id = ?",
                    (rep["report_id"],),
                ).fetchall()
                rep["evidence"] = [dict(e) for e in ev_rows]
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

        with self.ops._connect() as conn:
            conn.execute(
                """
                INSERT INTO field_reports (
                    report_id, incident_id, reporter_user_id, reporter_label,
                    report_type, summary, observations, resource_needs,
                    location_text, latitude, longitude, verification_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'UNVERIFIED', ?)
                """,
                (rid, inc_id, actor_user["user_id"], actor_label, rep_type, summary, obs, needs, loc_txt, lat, lon, now),
            )
            self._insert_notification(
                conn,
                notification_type="FIELD_REPORT_RECEIVED",
                title=f"Unverified field report {rid} on {inc_id}",
                message=f"{summary} — submitted by {actor_label}. Requires officer verification.",
                recipient_role="DISASTER_MANAGEMENT_OFFICER",
                entity_type="field_report",
                entity_id=rid,
            )
            row = conn.execute("SELECT * FROM field_reports WHERE report_id = ?", (rid,)).fetchone()
        out = dict(row)
        out["evidence"] = []
        return out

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

        with self.ops._connect() as conn:
            row = conn.execute("SELECT * FROM field_reports WHERE report_id = ?", (cleaned_rid,)).fetchone()
            if row is None:
                raise NotFoundError(f"Field report '{cleaned_rid}' not found.")
            conn.execute(
                """
                UPDATE field_reports
                SET verification_status = ?, verified_by_user_id = ?, verified_at = ?, verification_note = ?
                WHERE report_id = ?
                """,
                (target, actor_user["user_id"], now, cleaned_note, cleaned_rid),
            )
            updated = conn.execute("SELECT * FROM field_reports WHERE report_id = ?", (cleaned_rid,)).fetchone()
            ev_rows = conn.execute(
                "SELECT evidence_id, original_filename, mime_type, size_bytes, sha256, created_at FROM evidence_metadata WHERE report_id = ?",
                (cleaned_rid,),
            ).fetchall()
        out = dict(updated)
        out["evidence"] = [dict(e) for e in ev_rows]
        return out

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

        with self.ops._connect() as conn:
            rep = conn.execute("SELECT * FROM field_reports WHERE report_id = ?", (cleaned_rid,)).fetchone()
            if rep is None:
                raise NotFoundError(f"Field report '{cleaned_rid}' not found.")
            if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER") and rep["reporter_user_id"] != actor_user["user_id"]:
                raise ForbiddenError("You can only attach evidence to your own field reports.")

            eid = f"EVD-{uuid.uuid4().hex[:10].upper()}"
            stored_name = f"{eid}{ext}"
            self.evidence_storage.put_bytes(stored_name, raw_bytes, verified_mime)
            digest = hashlib.sha256(raw_bytes).hexdigest()
            now = _now_ist_iso()

            conn.execute(
                """
                INSERT INTO evidence_metadata (
                    evidence_id, report_id, incident_id, original_filename,
                    stored_filename, mime_type, size_bytes, sha256, uploaded_by_user_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    cleaned_rid,
                    rep["incident_id"],
                    Path(filename).name[:120],
                    stored_name,
                    verified_mime[:80],
                    len(raw_bytes),
                    digest,
                    actor_user["user_id"],
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM evidence_metadata WHERE evidence_id = ?", (eid,)).fetchone()
        return dict(row)

    def get_evidence_for_user(self, evidence_id: str, current_user: dict[str, Any]) -> tuple[dict[str, Any], EvidenceObject]:
        cleaned_eid = _clean_required_text(evidence_id, "evidence_id", min_len=3, max_len=40)
        with self.ops._connect() as conn:
            ev = conn.execute("SELECT * FROM evidence_metadata WHERE evidence_id = ?", (cleaned_eid,)).fetchone()
            if ev is None:
                raise NotFoundError(f"Evidence '{cleaned_eid}' not found.")
            # Enforce incident-level RBAC before returning evidence object
            self.ops.get_incident_for_user(ev["incident_id"], current_user)
        obj = self.evidence_storage.get_object(ev["stored_filename"])
        return dict(ev), obj

    def get_system_health(self, scheduler: Any | None = None) -> dict[str, Any]:
        """Return live operational health checks for DB, evidence storage, MongoDB, and ingestion."""
        sqlite_ok = False
        sqlite_error: str | None = None
        sources_summary: dict[str, int] = {"CONNECTED": 0, "STALE": 0, "DEGRADED": 0, "NOT_CONFIGURED": 0, "FAILED": 0}
        latest_success_at: str | None = None
        try:
            with self.ops._connect() as conn:
                conn.execute("SELECT 1").fetchone()
                sqlite_ok = True
                for row in conn.execute("SELECT config_status, COUNT(*) AS cnt FROM source_registry GROUP BY config_status"):
                    sources_summary[row["config_status"]] = int(row["cnt"])
                latest_row = conn.execute("SELECT MAX(last_success_at) AS ts FROM source_registry").fetchone()
                latest_success_at = latest_row["ts"] if latest_row else None
        except Exception as exc:
            sqlite_error = str(exc)

        storage_health = self.evidence_storage.health_check()

        mongo_uri = os.getenv("KAVACH_MONGODB_URI", "").strip()
        if not mongo_uri:
            mongo_health: dict[str, Any] = {"status": "NOT_CONFIGURED"}
        else:
            try:
                from pymongo import MongoClient  # type: ignore[import-not-found]
                client = MongoClient(mongo_uri, serverSelectionTimeoutMS=3000)
                client.admin.command("ping")
                client.close()
                mongo_health = {"status": "HEALTHY", "database": os.getenv("KAVACH_MONGODB_DB", "kavach_ops")}
            except Exception as exc:
                mongo_health = {"status": "UNAVAILABLE", "error": str(exc)}

        return {
            "checked_at": _now_ist_iso(),
            "api": {"status": "HEALTHY"},
            "sqlite": {"status": "HEALTHY" if sqlite_ok else "UNAVAILABLE", "error": sqlite_error},
            "mongodb": mongo_health,
            "evidence_storage": storage_health,
            "ingestion": {
                "latest_success_at": latest_success_at,
                "sources_by_status": sources_summary,
                "scheduler": scheduler.get_status() if scheduler is not None else {"running": False, "mode": "unattached"},
            },
        }

    # ------------------------------------------------------------------
    # In-App Notifications & Preferences
    # ------------------------------------------------------------------

    @staticmethod
    def _insert_notification(
        conn: sqlite3.Connection,
        notification_type: str,
        title: str,
        message: str,
        recipient_user_id: str | None = None,
        recipient_role: str | None = None,
        recipient_department: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
    ) -> str:
        nid = f"NTF-{uuid.uuid4().hex[:10].upper()}"
        now = _now_ist_iso()
        conn.execute(
            """
            INSERT INTO notifications (
                notification_id, notification_type, title, message,
                recipient_user_id, recipient_role, recipient_department,
                entity_type, entity_id, is_read, read_at, channel, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, 'IN_APP', ?)
            """,
            (
                nid,
                notification_type,
                title[:160],
                message[:500],
                recipient_user_id,
                recipient_role,
                recipient_department,
                entity_type,
                entity_id,
                now,
            ),
        )
        return nid

    def list_notifications_for_user(
        self,
        current_user: dict[str, Any],
        unread_only: bool = False,
    ) -> dict[str, Any]:
        uid = current_user["user_id"]
        role = current_user["role"]
        dept = (current_user.get("department") or "").strip().lower()

        if role == "ADMIN":
            scope_sql = "1=1"
            params: list[Any] = []
        else:
            scope_parts = ["recipient_user_id = ?", "recipient_role = ?"]
            params = [uid, role]
            if role == "DEPARTMENT_OFFICER" and dept:
                scope_parts.append("LOWER(COALESCE(recipient_department, '')) = ?")
                params.append(dept)
            scope_sql = "(" + " OR ".join(scope_parts) + ")"

        unread_filter = " AND is_read = 0" if unread_only else ""
        with self.ops._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM notifications WHERE {scope_sql}{unread_filter} ORDER BY created_at DESC LIMIT 100",
                params,
            ).fetchall()
            unread_count = conn.execute(
                f"SELECT COUNT(*) FROM notifications WHERE {scope_sql} AND is_read = 0",
                params,
            ).fetchone()[0]
        return {
            "unread_count": int(unread_count),
            "notifications": [dict(r) for r in rows],
        }

    def mark_notification_read(self, notification_id: str, current_user: dict[str, Any]) -> dict[str, Any]:
        cleaned_nid = _clean_required_text(notification_id, "notification_id", min_len=3, max_len=40)
        now = _now_ist_iso()
        with self.ops._connect() as conn:
            row = conn.execute(
                "SELECT * FROM notifications WHERE notification_id = ?",
                (cleaned_nid,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Notification '{cleaned_nid}' not found.")

            role = current_user["role"]
            uid = current_user["user_id"]
            dept = (current_user.get("department") or "").strip().lower()
            allowed = (
                role == "ADMIN"
                or row["recipient_user_id"] == uid
                or row["recipient_role"] == role
                or (role == "DEPARTMENT_OFFICER" and bool(dept) and (row["recipient_department"] or "").lower() == dept)
            )
            if not allowed:
                raise ForbiddenError("Cannot access another user's notification.")

            conn.execute(
                "UPDATE notifications SET is_read = 1, read_at = ? WHERE notification_id = ?",
                (now, cleaned_nid),
            )
            updated = conn.execute(
                "SELECT * FROM notifications WHERE notification_id = ?",
                (cleaned_nid,),
            ).fetchone()
        return dict(updated)

    def get_notification_preferences(self, user_id: str) -> dict[str, Any]:
        with self.ops._connect() as conn:
            row = conn.execute(
                "SELECT * FROM notification_preferences WHERE user_id = ?",
                (user_id,),
            ).fetchone()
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
            "in_app_enabled": bool(row["in_app_enabled"]),
            "email_enabled": bool(row["email_enabled"]),
            "sms_enabled": bool(row["sms_enabled"]),
            "push_enabled": bool(row["push_enabled"]),
            "external_dispatch_note": "Email/SMS/Push channels require configured provider credentials; in-app active.",
        }

    def update_notification_preferences(self, user_id: str, data: dict[str, Any]) -> dict[str, Any]:
        now = _now_ist_iso()
        in_app = 1 if bool(data.get("in_app_enabled", True)) else 0
        # External channels stay opt-in preference only (no real dispatch without provider keys)
        email = 1 if bool(data.get("email_enabled", False)) else 0
        sms = 1 if bool(data.get("sms_enabled", False)) else 0
        push = 1 if bool(data.get("push_enabled", False)) else 0
        with self.ops._connect() as conn:
            conn.execute(
                """
                INSERT INTO notification_preferences (user_id, in_app_enabled, email_enabled, sms_enabled, push_enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    in_app_enabled = excluded.in_app_enabled,
                    email_enabled = excluded.email_enabled,
                    sms_enabled = excluded.sms_enabled,
                    push_enabled = excluded.push_enabled,
                    updated_at = excluded.updated_at
                """,
                (user_id, in_app, email, sms, push, now),
            )
        return self.get_notification_preferences(user_id)

    # ------------------------------------------------------------------
    # Scheduler Leases, Source Configuration & Live Change Tokens
    # ------------------------------------------------------------------

    def acquire_scheduler_lock(self, lock_name: str, owner_id: str, lease_seconds: int = 120) -> bool:
        now_dt = datetime.now(TIMEZONE)
        now_iso = now_dt.isoformat(timespec="seconds")
        exp_iso = (now_dt + timedelta(seconds=max(5, int(lease_seconds)))).isoformat(timespec="seconds")
        with self.ops._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT * FROM scheduler_locks WHERE lock_name = ?",
                (lock_name,),
            ).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO scheduler_locks (lock_name, owner_id, acquired_at, expires_at, last_heartbeat_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (lock_name, owner_id, now_iso, exp_iso, now_iso),
                )
                return True
            if row["owner_id"] == owner_id or row["expires_at"] <= now_iso:
                conn.execute(
                    """
                    UPDATE scheduler_locks
                    SET owner_id = ?, expires_at = ?, last_heartbeat_at = ?
                    WHERE lock_name = ?
                    """,
                    (owner_id, exp_iso, now_iso, lock_name),
                )
                return True
            return False

    def release_scheduler_lock(self, lock_name: str, owner_id: str) -> None:
        with self.ops._connect() as conn:
            conn.execute(
                "DELETE FROM scheduler_locks WHERE lock_name = ? AND owner_id = ?",
                (lock_name, owner_id),
            )

    def get_scheduler_lock(self, lock_name: str) -> dict[str, Any] | None:
        with self.ops._connect() as conn:
            row = conn.execute("SELECT * FROM scheduler_locks WHERE lock_name = ?", (lock_name,)).fetchone()
        return dict(row) if row is not None else None

    def update_source_config(
        self,
        source_id: str,
        enabled: bool | None = None,
        interval_minutes: int | None = None,
    ) -> dict[str, Any]:
        cleaned_sid = _clean_required_text(source_id, "source_id", min_len=3, max_len=40)
        updates: list[str] = []
        params: list[Any] = []
        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if bool(enabled) else 0)
        if interval_minutes is not None:
            try:
                mins = int(interval_minutes)
            except (TypeError, ValueError) as exc:
                raise ValidationError("retrieval_frequency_minutes must be an integer.") from exc
            if mins < 1 or mins > 1440:
                raise ValidationError("retrieval_frequency_minutes must be between 1 and 1440 minutes.")
            updates.append("retrieval_frequency_minutes = ?")
            params.append(mins)
        if not updates:
            raise ValidationError("Provide enabled or retrieval_frequency_minutes to update.")

        with self.ops._connect() as conn:
            if conn.execute("SELECT 1 FROM source_registry WHERE source_id = ?", (cleaned_sid,)).fetchone() is None:
                raise NotFoundError(f"Source '{cleaned_sid}' not found.")
            params.append(cleaned_sid)
            conn.execute(f"UPDATE source_registry SET {', '.join(updates)} WHERE source_id = ?", params)
            row = conn.execute("SELECT * FROM source_registry WHERE source_id = ?", (cleaned_sid,)).fetchone()
        return dict(row)

    def update_source_schedule_state(
        self,
        source_id: str,
        retry_count: int,
        next_run_at: str | None,
    ) -> None:
        with self.ops._connect() as conn:
            conn.execute(
                "UPDATE source_registry SET retry_count = ?, next_run_at = ? WHERE source_id = ?",
                (int(retry_count), next_run_at, source_id),
            )

    def get_live_stream_state(self) -> dict[str, Any]:
        now = _now_ist_iso()
        with self.ops._connect() as conn:
            ev_row = conn.execute(
                "SELECT COUNT(*) AS cnt, MAX(ingested_at) AS max_ing, MAX(published_at) AS max_pub FROM hazard_events"
            ).fetchone()
            run_row = conn.execute(
                "SELECT COUNT(*) AS cnt, MAX(finished_at) AS max_fin FROM ingestion_runs"
            ).fetchone()
            alt_row = conn.execute(
                "SELECT COUNT(*) AS cnt, MAX(updated_at) AS max_upd FROM alerts"
            ).fetchone()
            inc_row = conn.execute(
                "SELECT COUNT(*) AS cnt, MAX(updated_at) AS max_upd FROM incidents"
            ).fetchone()
            ntf_row = conn.execute(
                "SELECT COUNT(*) AS cnt, SUM(CASE WHEN is_read=0 THEN 1 ELSE 0 END) AS unread FROM notifications"
            ).fetchone()
            act_row = conn.execute(
                "SELECT COUNT(*) AS cnt, MAX(updated_at) AS max_upd FROM authority_actions"
            ).fetchone()

        raw_sig = (
            f"e={ev_row['cnt']}:{ev_row['max_ing']}|"
            f"r={run_row['cnt']}:{run_row['max_fin']}|"
            f"a={alt_row['cnt']}:{alt_row['max_upd']}|"
            f"i={inc_row['cnt']}:{inc_row['max_upd']}|"
            f"n={ntf_row['cnt']}:{ntf_row['unread']}|"
            f"aa={act_row['cnt']}:{act_row['max_upd']}"
        )
        token = hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()[:16]
        return {
            "server_time": now,
            "latest_event_at": ev_row["max_pub"],
            "latest_ingestion_at": run_row["max_fin"],
            "counts": {
                "hazard_events": int(ev_row["cnt"]),
                "ingestion_runs": int(run_row["cnt"]),
                "alerts": int(alt_row["cnt"]),
                "incidents": int(inc_row["cnt"]),
                "notifications": int(ntf_row["cnt"]),
                "authority_actions": int(act_row["cnt"]),
            },
            "change_token": token,
        }

    # ------------------------------------------------------------------
    # Multi-Channel Notification Dispatch & Delivery Audit
    # ------------------------------------------------------------------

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
        """Create an in-app notification and dispatch opted-in channels honestly with delivery tracking."""
        _ = idempotency_key
        cleaned_title = _clean_required_text(title, "title", min_len=3, max_len=160)
        cleaned_msg = _clean_required_text(message, "message", min_len=3, max_len=500)
        prefs = self.get_notification_preferences(target_user["user_id"])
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

        now = _now_ist_iso()
        deliveries: list[dict[str, Any]] = []
        with self.ops._connect() as conn:
            nid = self._insert_notification(
                conn,
                notification_type=notification_type,
                title=cleaned_title,
                message=cleaned_msg,
                recipient_user_id=target_user["user_id"],
                entity_type=entity_type,
                entity_id=entity_id,
            )
            for ch in requested:
                ch_upper = str(ch).strip().upper()
                if ch_upper not in providers:
                    continue
                did = f"DLV-{uuid.uuid4().hex[:10].upper()}"
                addr = target_user.get("email") if ch_upper == "EMAIL" else target_user.get("username")
                if not pref_map.get(ch_upper, False):
                    conn.execute(
                        """
                        INSERT INTO notification_deliveries (
                            delivery_id, notification_id, user_id, channel, recipient_address,
                            status, attempts, max_attempts, last_error, provider_response,
                            created_at, updated_at, delivered_at
                        ) VALUES (?, ?, ?, ?, ?, 'SKIPPED_PREF', 0, 3, NULL, 'Skipped due to user preference.', ?, ?, NULL)
                        """,
                        (did, nid, target_user["user_id"], ch_upper, addr, now, now),
                    )
                else:
                    outcome = providers[ch_upper].send(target_user, cleaned_title, cleaned_msg)
                    dlv_at = now if outcome.status == "DELIVERED" else None
                    conn.execute(
                        """
                        INSERT INTO notification_deliveries (
                            delivery_id, notification_id, user_id, channel, recipient_address,
                            status, attempts, max_attempts, last_error, provider_response,
                            created_at, updated_at, delivered_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 3, ?, ?, ?, ?, ?)
                        """,
                        (
                            did,
                            nid,
                            target_user["user_id"],
                            ch_upper,
                            addr,
                            outcome.status,
                            outcome.attempts,
                            outcome.last_error,
                            outcome.provider_response,
                            now,
                            now,
                            dlv_at,
                        ),
                    )
                row = conn.execute(
                    "SELECT * FROM notification_deliveries WHERE delivery_id = ?",
                    (did,),
                ).fetchone()
                deliveries.append(dict(row))

        return {"notification_id": nid, "deliveries": deliveries}

    def list_notification_deliveries(
        self,
        current_user: dict[str, Any],
        notification_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if current_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            clauses.append("user_id = ?")
            params.append(current_user["user_id"])
        if notification_id:
            clauses.append("notification_id = ?")
            params.append(notification_id.strip())
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(int(limit), 200))
        with self.ops._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM notification_deliveries{where_sql} ORDER BY created_at DESC LIMIT ?",
                [*params, lim],
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # KAVACH National Hazard Overview & Detail Intelligence
    # ------------------------------------------------------------------

    @staticmethod
    def resolve_hazard_type(slug_or_name: str) -> tuple[str, str]:
        raw = str(slug_or_name or "").strip().lower()
        if raw in HAZARD_SLUG_MAP:
            return raw, HAZARD_SLUG_MAP[raw]
        for slug, display in HAZARD_SLUG_MAP.items():
            if display.lower() == raw:
                return slug, display
        raise NotFoundError(f"Unknown hazard identifier '{slug_or_name}'.")

    @staticmethod
    def _hazard_sources_for(sources: list[dict[str, Any]], hazard_type: str) -> list[dict[str, Any]]:
        target = hazard_type.lower()
        matched: list[dict[str, Any]] = []
        for s in sources:
            cats = [c.strip().lower() for c in str(s.get("hazard_categories") or "").split(",") if c.strip()]
            if target in cats:
                matched.append(s)
        return matched

    def get_geography_hierarchy(self) -> dict[str, Any]:
        extra = self.list_regions()
        return get_india_geography_hierarchy(extra_regions=extra)

    @staticmethod
    def _derive_hazard_state(
        hazard_type: str,
        covering_sources: list[dict[str, Any]],
        events_for_hazard: list[dict[str, Any]],
        active_verified_alerts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        live_active = [
            e
            for e in events_for_hazard
            if e.get("data_classification") in ("LIVE", "UNVERIFIED")
        ]
        stale_events = [
            e for e in events_for_hazard if e.get("data_classification") == "STALE"
        ]
        connected_enabled = [
            s for s in covering_sources if int(s.get("enabled", 1)) == 1 and s.get("config_status") == "CONNECTED"
        ]
        degraded_enabled = [
            s
            for s in covering_sources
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
            {
                str(e.get("state")).strip()
                for e in live_active
                if e.get("state") and str(e.get("state")).strip()
            }
        )
        affected_districts = sorted(
            {
                str(e.get("district")).strip()
                for e in live_active
                if e.get("district") and str(e.get("district")).strip()
            }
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
                r
                for r in matched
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

        with self.ops._connect() as conn:
            all_events = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT event_id, source_id, hazard_type, title, severity, data_classification,
                           verification_status, state, district, published_at, ingested_at
                    FROM hazard_events
                    WHERE data_classification != 'DEMO'
                    ORDER BY COALESCE(published_at, ingested_at) DESC
                    """
                ).fetchall()
            ]
            all_alerts = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT alert_id, hazard_category AS hazard_type, severity,
                           alert_status AS status, officer_review_status AS review_status,
                           CASE
                               WHEN is_demo = 1 OR UPPER(COALESCE(data_classification, '')) = 'DEMO' THEN 'DEMO'
                               WHEN UPPER(COALESCE(data_classification, '')) = 'HISTORICAL' THEN 'HISTORICAL'
                               WHEN UPPER(COALESCE(data_classification, '')) = 'STALE' OR COALESCE(is_expired, 0) = 1 OR alert_status = 'Expired' THEN 'STALE'
                               ELSE 'LIVE'
                           END AS data_source_type,
                           affected_location AS region_name, state, district
                    FROM alerts
                    """
                ).fetchall()
            ]
            all_incidents = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT incident_id, hazard_category, title, severity, status,
                           location AS region_name, state, district, updated_at
                    FROM incidents
                    """
                ).fetchall()
            ]
            all_actions = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT hazard_type, implementation_status, verification_badge, state, district
                    FROM authority_actions
                    """
                ).fetchall()
            ]
            all_resources = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT resource_id, resource_type, availability_status, quantity,
                           verification_status, is_demo, state, district, last_verified_at
                    FROM resources
                    """
                ).fetchall()
            ]
            all_tasks = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT t.task_id, t.status, i.state, i.district
                    FROM response_tasks t
                    LEFT JOIN incidents i ON i.incident_id = t.incident_id
                    """
                ).fetchall()
            ]
            all_reports = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT fr.report_id, fr.verification_status, i.state, i.district
                    FROM field_reports fr
                    LEFT JOIN incidents i ON i.incident_id = fr.incident_id
                    """
                ).fetchall()
            ]

        event_rows = [
            e for e in all_events if self._matches_geo(e.get("state"), e.get("district"), state_cands, district_cands)
        ]
        alert_rows = [
            a for a in all_alerts if self._matches_geo(a.get("state"), a.get("district"), state_cands, district_cands)
        ]
        incident_rows = [
            i for i in all_incidents if self._matches_geo(i.get("state"), i.get("district"), state_cands, district_cands)
        ]
        action_rows = [
            a for a in all_actions if self._matches_geo(a.get("state"), a.get("district"), state_cands, district_cands)
        ]
        resource_rows = [
            r for r in all_resources if self._matches_geo(r.get("state"), r.get("district"), state_cands, district_cands)
        ]
        task_rows = [
            t for t in all_tasks if self._matches_geo(t.get("state"), t.get("district"), state_cands, district_cands)
        ]
        report_rows = [
            fr for fr in all_reports if self._matches_geo(fr.get("state"), fr.get("district"), state_cands, district_cands)
        ]

        unattributed = {
            "events": sum(
                1
                for e in all_events
                if (state_cands and not e.get("state")) or (district_cands and not e.get("district"))
            ),
            "alerts": sum(
                1
                for a in all_alerts
                if (state_cands and not a.get("state")) or (district_cands and not a.get("district"))
            ),
            "incidents": sum(
                1
                for i in all_incidents
                if (state_cands and not i.get("state")) or (district_cands and not i.get("district"))
            ),
        }

        hazards_out: list[dict[str, Any]] = []
        for slug, htype in HAZARD_SLUG_MAP.items():
            covering = self._hazard_sources_for(sources, htype)
            h_events = [e for e in event_rows if e.get("hazard_type") == htype]
            h_alerts_verified = [
                a
                for a in alert_rows
                if a.get("hazard_type") == htype
                and a.get("data_source_type") != "DEMO"
                and a.get("status") in ("Approved", "Active")
            ]
            derived = self._derive_hazard_state(
                htype,
                covering,
                h_events,
                active_verified_alerts=h_alerts_verified,
            )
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
                        "last_success_at": s["last_success_at"],
                        "freshness_threshold_minutes": s["freshness_threshold_minutes"],
                    }
                    for s in covering
                ],
            })

        live_official_alerts = [
            a
            for a in alert_rows
            if a.get("data_source_type") == "LIVE" and a.get("status") in ("Approved", "Active")
        ]
        pending_reviews = [
            a
            for a in alert_rows
            if a.get("data_source_type") == "LIVE"
            and a.get("review_status") in ("Pending Review", "Under Review")
        ]
        active_incidents = [
            i for i in incident_rows if i.get("status") in ("Reported", "Verified", "Response Initiated", "In Progress")
        ]
        available_resources = [r for r in resource_rows if r.get("availability_status") == "AVAILABLE"]
        open_tasks = [
            t for t in task_rows if t.get("status") in ("PENDING", "ACCEPTED", "IN_PROGRESS", "BLOCKED")
        ]
        pending_field_reports = [
            fr for fr in report_rows if fr.get("verification_status") == "UNVERIFIED"
        ]
        attention_events = [
            e for e in event_rows if e.get("data_classification") in ("LIVE", "UNVERIFIED")
        ]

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

        with self.ops._connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM location_registry ORDER BY location_type ASC, state ASC, district ASC, canonical_name ASC"
                ).fetchall()
            ]

        matched: list[dict[str, Any]] = []
        for r in rows:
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

        # Ensure an exact ADM2 grid entry exists for the selected district when no dedicated station matches directly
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
        clauses: list[str] = []
        params: list[Any] = []
        if hazard_type:
            _, resolved = self.resolve_hazard_type(hazard_type)
            clauses.append("hazard_type = ?")
            params.append(resolved)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.ops._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM model_registry{where_sql} ORDER BY hazard_type ASC, model_id ASC",
                params,
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["validated_location_ids"] = json.loads(d["validated_location_ids"])
            except Exception:
                d["validated_location_ids"] = []
            try:
                d["evaluation_metrics"] = json.loads(d["evaluation_metrics_json"])
            except Exception:
                d["evaluation_metrics"] = {}
            out.append(d)
        return out

    def is_model_validated_for_location(self, model_id: str, location_id: str | None) -> bool:
        if not location_id:
            return False
        with self.ops._connect() as conn:
            row = conn.execute(
                "SELECT validated_location_ids, deployment_status FROM model_registry WHERE model_id = ?",
                (model_id,),
            ).fetchone()
        if row is None or row["deployment_status"] != "DEPLOYED_LOCAL_ONLY":
            return False
        try:
            allowed = json.loads(row["validated_location_ids"])
        except Exception:
            return False
        return str(location_id).strip().lower() in [str(x).lower() for x in allowed]

    def list_unresolved_locations(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.ops._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM unresolved_locations_queue ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_weather_archival_locations(self) -> list[dict[str, Any]]:
        """Return verified Indian meteorological monitoring locations for historical weather archival."""
        with self.ops._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM location_registry
                WHERE location_type IN ('WEATHER_STATION', 'CITY_TOWN', 'COASTAL_POINT', 'DISTRICT')
                  AND latitude IS NOT NULL
                  AND longitude IS NOT NULL
                ORDER BY location_id ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_latest_weather_dates(self, source_id: str = "SRC-OPENMETEO-WEATHER") -> dict[str, str]:
        """Return {location_id: max_observed_date} for incremental weather archival resume."""
        with self.ops._connect() as conn:
            rows = conn.execute(
                """
                SELECT location_id, MAX(observed_date) AS max_date
                FROM historical_weather_observations
                WHERE source_id = ?
                GROUP BY location_id
                """,
                (source_id,),
            ).fetchall()
        return {str(r["location_id"]): str(r["max_date"]) for r in rows if r["max_date"]}

    def list_historical_weather_observations(
        self,
        location_id: str | None = None,
        state: str | None = None,
        district: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if location_id and location_id.strip():
            clauses.append("location_id = ?")
            params.append(location_id.strip())
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(int(limit), 500))
        with self.ops._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM historical_weather_observations{where_sql} "
                f"ORDER BY observed_date DESC, location_id ASC LIMIT ?",
                [*params, lim],
            ).fetchall()
        return [dict(r) for r in rows]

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
        """Validate, version, and persist historical multi-hazard records with full provenance."""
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
        inserted = 0
        duplicates = 0

        with self.ops._connect() as conn:
            conn.execute(
                """
                INSERT INTO historical_dataset_versions (
                    dataset_version_id, dataset_name, hazard_type, version_tag,
                    schema_version, source_id, collection_method, collected_at,
                    geographic_coverage, date_start, date_end,
                    valid_record_count, rejected_record_count, validation_status,
                    checksum_sha256, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dataset_version_id) DO UPDATE SET
                    collected_at = excluded.collected_at,
                    date_start = excluded.date_start,
                    date_end = excluded.date_end,
                    valid_record_count = excluded.valid_record_count,
                    rejected_record_count = excluded.rejected_record_count,
                    validation_status = excluded.validation_status,
                    checksum_sha256 = excluded.checksum_sha256,
                    notes = excluded.notes
                """,
                (
                    ds_id,
                    clean_name,
                    hazard_type,
                    clean_tag,
                    HISTORICAL_SCHEMA_VERSION,
                    source_id,
                    clean_method,
                    now_iso,
                    clean_cov,
                    date_start,
                    date_end,
                    len(valid_rows),
                    len(rejected_reasons),
                    val_status,
                    payload_digest,
                    notes,
                    now_iso,
                ),
            )

            for rec in valid_rows:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO historical_hazard_records (
                        record_id, dataset_version_id, hazard_type, source_id,
                        source_record_id, location_id, state, district,
                        latitude, longitude, geo_verification_status,
                        observed_at, observed_date, timezone,
                        data_classification, quality_status, is_forecast,
                        measurements_json, attributes_json, dedup_key,
                        retrieved_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec["record_id"],
                        ds_id,
                        rec["hazard_type"],
                        rec["source_id"],
                        rec["source_record_id"],
                        rec.get("location_id"),
                        rec.get("state"),
                        rec.get("district"),
                        rec["latitude"],
                        rec["longitude"],
                        rec["geo_verification_status"],
                        rec["observed_at"],
                        rec["observed_date"],
                        rec["timezone"],
                        rec["data_classification"],
                        rec["quality_status"],
                        rec["is_forecast"],
                        rec["measurements_json"],
                        rec["attributes_json"],
                        rec["dedup_key"],
                        rec["retrieved_at"],
                        now_iso,
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    duplicates += 1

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
        with self.ops._connect() as conn:
            if hazard_type:
                rows = conn.execute(
                    "SELECT * FROM historical_dataset_versions WHERE hazard_type = ? ORDER BY collected_at DESC",
                    (hazard_type,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM historical_dataset_versions ORDER BY collected_at DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    def list_historical_hazard_records(
        self,
        hazard_type: str | None = None,
        state: str | None = None,
        district: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if hazard_type:
            _, resolved = self.resolve_hazard_type(hazard_type)
            clauses.append("hazard_type = ?")
            params.append(resolved)
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(int(limit), 500))
        with self.ops._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM historical_hazard_records{where_sql} "
                f"ORDER BY observed_date DESC, record_id ASC LIMIT ?",
                [*params, lim],
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["measurements"] = json.loads(d["measurements_json"])
            d["attributes"] = json.loads(d["attributes_json"])
            out.append(d)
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

    def list_hazard_observations(
        self,
        hazard_type: str | None = None,
        state: str | None = None,
        district: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if hazard_type:
            _, resolved = self.resolve_hazard_type(hazard_type)
            clauses.append("hazard_type = ?")
            params.append(resolved)
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(int(limit), 100))
        with self.ops._connect() as conn:
            rows = conn.execute(
                f"SELECT o.*, s.source_name, s.authority, s.source_url FROM hazard_observations o "
                f"JOIN source_registry s ON s.source_id = o.source_id"
                f"{where_sql} ORDER BY o.observed_at DESC, o.retrieved_at DESC LIMIT ?",
                [*params, lim],
            ).fetchall()
        return [dict(r) for r in rows]

    def get_hazard_detail(
        self,
        slug: str,
        state: str | None = None,
        district: str | None = None,
    ) -> dict[str, Any]:
        canonical_slug, hazard_type = self.resolve_hazard_type(slug)
        overview = self.get_hazards_overview(state=state, district=district)
        hazard_entry = next(h for h in overview["hazards"] if h["slug"] == canonical_slug)

        ev_clauses = ["hazard_type = ?", "data_classification != 'DEMO'"]
        ev_params: list[Any] = [hazard_type]
        al_clauses = ["hazard_category = ?"]
        al_params: list[Any] = [hazard_type]

        if state and state.strip():
            scands = state_match_candidates(state)
            in_sql = ",".join("?" for _ in scands)
            ev_clauses.append(f"LOWER(COALESCE(state, '')) IN ({in_sql})")
            ev_params.extend(scands)
            al_clauses.append(f"LOWER(COALESCE(state, '')) IN ({in_sql})")
            al_params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            in_sql = ",".join("?" for _ in dcands)
            ev_clauses.append(f"LOWER(COALESCE(district, '')) IN ({in_sql})")
            ev_params.extend(dcands)
            al_clauses.append(f"LOWER(COALESCE(district, '')) IN ({in_sql})")
            al_params.extend(dcands)

        with self.ops._connect() as conn:
            events = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT event_id, source_id, source_name, issuing_authority, title, description,
                           severity, original_severity, data_classification, verification_status,
                           state, district, location_description, latitude, longitude,
                           published_at, valid_from, valid_until, ingested_at, source_url,
                           geo_verification_status, geographic_precision, source_confidence,
                           correlation_group_id, correlation_note
                    FROM hazard_events
                    WHERE {' AND '.join(ev_clauses)}
                    ORDER BY COALESCE(published_at, ingested_at) DESC
                    LIMIT 50
                    """,
                    ev_params,
                ).fetchall()
            ]
            alerts = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT alert_id, hazard_category AS hazard_type, title,
                           affected_location AS region_name, severity, alert_status AS status,
                           officer_review_status AS review_status,
                           CASE WHEN is_demo = 1 THEN 'DEMO' ELSE 'LIVE' END AS data_source_type,
                           source AS source_name, state, district, updated_at
                    FROM alerts
                    WHERE {' AND '.join(al_clauses)}
                    ORDER BY updated_at DESC
                    LIMIT 30
                    """,
                    al_params,
                ).fetchall()
            ]

        all_sources = self.list_sources()
        hazard_sources = self._hazard_sources_for(all_sources, hazard_type)
        observations = self.list_hazard_observations(
            hazard_type=hazard_type, state=state, district=district, limit=30
        )
        official_warnings = [
            e
            for e in events
            if e.get("verification_status") == "OFFICIAL_SOURCE"
            and e.get("data_classification") == "LIVE"
        ]
        historical_events = [e for e in events if e.get("data_classification") == "HISTORICAL"]
        current_events = [
            e for e in events if e.get("data_classification") in ("LIVE", "UNVERIFIED", "STALE")
        ]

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
            "available_locations": self.list_locations(
                state=state,
                district=district,
                include_nearby=bool(state),
            ),
            "models": self.list_model_registry(hazard_type=hazard_type),
            "sources_methodology": hazard_sources,
            "freshness": self.get_live_stream_state(),
        }

    # ------------------------------------------------------------------
    # KAVACH Authority Action Plan Implementation Tracker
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

    def _get_authority_action_row(self, conn: sqlite3.Connection, action_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM authority_actions WHERE action_id = ?", (action_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Authority action '{action_id}' not found.")
        return row

    def list_authority_actions(
        self,
        hazard_type: str | None = None,
        status: str | None = None,
        department: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if hazard_type:
            _, resolved = self.resolve_hazard_type(hazard_type)
            clauses.append("hazard_type = ?")
            params.append(resolved)
        if status:
            st = _validate_enum(status, AUTHORITY_ACTION_STATUSES, "implementation_status")
            clauses.append("implementation_status = ?")
            params.append(st)
        if department:
            clauses.append("LOWER(responsible_department) = LOWER(?)")
            params.append(department.strip())
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.ops._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM authority_actions{where_sql} ORDER BY updated_at DESC",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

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

        # Truthfulness guarantee: never mark Official Source Confirmed or Officer Verified at creation,
        # even if implementation_status starts as Completed.
        badge = "Evidence Submitted" if evidence else "Administrator Recorded"

        action_id = f"ACT-{uuid.uuid4().hex[:10].upper()}"
        now = _now_ist_iso()
        actor_label = f"{actor_user['full_name']} ({actor_user['role']})"

        with self.ops._connect() as conn:
            if assigned_uid:
                u_row = conn.execute(
                    "SELECT user_id, full_name, role FROM users WHERE user_id = ?",
                    (assigned_uid,),
                ).fetchone()
                if u_row is None:
                    raise NotFoundError(f"Assigned officer '{assigned_uid}' not found.")
                assigned_label = assigned_label or f"{u_row['full_name']} ({u_row['role']})"

            conn.execute(
                """
                INSERT INTO authority_actions (
                    action_id, hazard_type, recommended_action_code, action_title, purpose,
                    state, district, responsible_department, assigned_officer_user_id, assigned_officer_label,
                    priority, due_date, implementation_status, verification_badge,
                    progress_remarks, supporting_evidence,
                    created_by_user_id, created_by_label,
                    last_modified_by_user_id, last_modified_by_label,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    hazard_type,
                    rec_code,
                    title,
                    purpose,
                    state,
                    district,
                    dept,
                    assigned_uid,
                    assigned_label,
                    priority,
                    due_date,
                    impl_status,
                    badge,
                    remarks,
                    evidence,
                    actor_user["user_id"],
                    actor_label,
                    actor_user["user_id"],
                    actor_label,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO authority_action_history (
                    action_id, event_action, previous_status, new_status, verification_badge,
                    actor_user_id, actor_label, remarks, supporting_evidence, changed_at
                ) VALUES (?, 'CREATED', NULL, ?, ?, ?, ?, ?, ?, ?)
                """,
                (action_id, impl_status, badge, actor_user["user_id"], actor_label, remarks, evidence, now),
            )
            row = self._get_authority_action_row(conn, action_id)
        return dict(row)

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

        with self.ops._connect() as conn:
            current = self._get_authority_action_row(conn, action_id)
            if role == "DEPARTMENT_OFFICER":
                actor_dept = str(actor_user.get("department") or "").strip().lower()
                rec_dept = str(current["responsible_department"] or "").strip().lower()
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
                else current["supporting_evidence"]
            )
            new_remarks = (
                self._clean_optional_text(payload["progress_remarks"], max_len=1500)
                if "progress_remarks" in payload
                else current["progress_remarks"]
            )

            # Determine honest verification_badge.
            # Critical rule: ADMIN entering Completed MUST NOT auto-promote to Officer Verified or Official Source Confirmed.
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

            # Optional metadata updates allowed for ADMIN / DMO only
            new_dept = current["responsible_department"]
            new_priority = current["priority"]
            new_due = current["due_date"]
            new_assigned_uid = current["assigned_officer_user_id"]
            new_assigned_label = current["assigned_officer_label"]
            new_state = current["state"]
            new_district = current["district"]

            if role in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
                if "responsible_department" in payload and payload["responsible_department"] is not None:
                    new_dept = _clean_required_text(
                        payload["responsible_department"], "responsible_department", max_len=140
                    )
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
                        u_row = conn.execute(
                            "SELECT user_id, full_name, role FROM users WHERE user_id = ?",
                            (new_assigned_uid,),
                        ).fetchone()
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

            conn.execute(
                """
                UPDATE authority_actions
                SET state = ?, district = ?, responsible_department = ?,
                    assigned_officer_user_id = ?, assigned_officer_label = ?,
                    priority = ?, due_date = ?,
                    implementation_status = ?, verification_badge = ?,
                    progress_remarks = ?, supporting_evidence = ?,
                    last_modified_by_user_id = ?, last_modified_by_label = ?,
                    updated_at = ?
                WHERE action_id = ?
                """,
                (
                    new_state,
                    new_district,
                    new_dept,
                    new_assigned_uid,
                    new_assigned_label,
                    new_priority,
                    new_due,
                    new_status,
                    new_badge,
                    new_remarks,
                    new_evidence,
                    actor_user["user_id"],
                    actor_label,
                    now,
                    action_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO authority_action_history (
                    action_id, event_action, previous_status, new_status, verification_badge,
                    actor_user_id, actor_label, remarks, supporting_evidence, changed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    event_action,
                    current["implementation_status"],
                    new_status,
                    new_badge,
                    actor_user["user_id"],
                    actor_label,
                    new_remarks,
                    new_evidence,
                    now,
                ),
            )
            updated = self._get_authority_action_row(conn, action_id)
        return dict(updated)

    def get_authority_action_history(self, action_id: str) -> list[dict[str, Any]]:
        with self.ops._connect() as conn:
            self._get_authority_action_row(conn, action_id)
            rows = conn.execute(
                "SELECT * FROM authority_action_history WHERE action_id = ? ORDER BY id DESC",
                (action_id,),
            ).fetchall()
        return [dict(r) for r in rows]
