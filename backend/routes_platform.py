"""Extended Flask API routes for AAROH multi-hazard platform modules."""

from __future__ import annotations

from functools import wraps
import io
import json
import time
from typing import Any, Callable
import uuid

from flask import Blueprint, Response, g, jsonify, request, send_file, stream_with_context

try:
    from .ingestion.engine import IngestionEngine
    from .ingestion.geo import (
        canonical_district_name,
        canonical_state_name,
        get_adm_centroid,
        get_boundary_geojson,
        get_boundary_metadata,
        haversine_km,
    )
    from .ingestion.models import ALL_HAZARD_TYPES, DATA_CLASSIFICATIONS, STANDARD_SEVERITIES
    from .notification_providers import get_channel_capabilities
    from .operations_repository import (
        ConflictError,
        ForbiddenError,
        NotFoundError,
        ValidationError,
    )
    from .platform_repository import (
        ALLOWED_TASK_TRANSITIONS,
        AUTHORITY_ACTION_STATUSES,
        AUTHORITY_VERIFICATION_BADGES,
        DEPARTMENTS,
        HAZARD_SLUG_MAP,
        RESOURCE_STATUSES,
        RESOURCE_TYPES,
        TASK_PRIORITIES,
        TASK_STATUSES,
    )
except ImportError:
    from ingestion.engine import IngestionEngine
    from ingestion.geo import (
        canonical_district_name,
        canonical_state_name,
        get_adm_centroid,
        get_boundary_geojson,
        get_boundary_metadata,
        haversine_km,
    )
    from ingestion.models import ALL_HAZARD_TYPES, DATA_CLASSIFICATIONS, STANDARD_SEVERITIES
    from notification_providers import get_channel_capabilities
    from operations_repository import (
        ConflictError,
        ForbiddenError,
        NotFoundError,
        ValidationError,
    )
    from platform_repository import (
        ALLOWED_TASK_TRANSITIONS,
        AUTHORITY_ACTION_STATUSES,
        AUTHORITY_VERIFICATION_BADGES,
        DEPARTMENTS,
        HAZARD_SLUG_MAP,
        RESOURCE_STATUSES,
        RESOURCE_TYPES,
        TASK_PRIORITIES,
        TASK_STATUSES,
    )


WEATHER_MONITORING_LOCATIONS: tuple[dict[str, Any], ...] = (
    {
        "location_id": "yamnampet-tg",
        "name": "Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana",
        "state": "Telangana",
        "district": "Medchal-Malkajgiri",
        "location_type": "WEATHER_STATION",
        "latitude": 17.4547,
        "longitude": 78.6611,
        "model_location_match": True,
        "calibration_note": (
            "Primary ML calibration site for Yamnampet / Ghatkesar (Medchal-Malkajgiri). "
            "Random Forest 1-day and Hybrid RidgeCV 3-day models were trained solely on this site."
        ),
    },
    {
        "location_id": "hyderabad-tg",
        "name": "Hyderabad, Telangana (District Urban Grid)",
        "state": "Telangana",
        "district": "Hyderabad",
        "location_type": "CITY",
        "latitude": 17.3850,
        "longitude": 78.4867,
        "model_location_match": False,
        "calibration_note": (
            "Open-Meteo meteorological telemetry for Hyderabad urban center. Local ML temperature "
            "bias-correction is NOT calibrated for Hyderabad urban heat island; raw NWP forecasts are shown."
        ),
    },
    {
        "location_id": "nagpur-mh",
        "name": "Nagpur, Vidarbha, Maharashtra",
        "state": "Maharashtra",
        "district": "Nagpur",
        "latitude": 21.1458,
        "longitude": 79.0882,
        "model_location_match": False,
        "calibration_note": (
            "Live Open-Meteo telemetry for Nagpur. Note: ML temperature adjustment models were "
            "trained on Yamnampet, Telangana climate data and are not locally re-calibrated here."
        ),
    },
    {
        "location_id": "ahmedabad-gj",
        "name": "Ahmedabad, Gujarat",
        "state": "Gujarat",
        "district": "Ahmedabad",
        "latitude": 23.0225,
        "longitude": 72.5714,
        "model_location_match": False,
        "calibration_note": (
            "Live Open-Meteo telemetry for Ahmedabad. ML temperature adjustment models were "
            "trained on Yamnampet climate data and are not locally re-calibrated here."
        ),
    },
    {
        "location_id": "jaipur-rj",
        "name": "Jaipur, Rajasthan",
        "state": "Rajasthan",
        "district": "Jaipur",
        "latitude": 26.9124,
        "longitude": 75.7873,
        "model_location_match": False,
        "calibration_note": (
            "Live Open-Meteo telemetry for Jaipur. ML temperature adjustment models were "
            "trained on Yamnampet climate data and are not locally re-calibrated here."
        ),
    },
    {
        "location_id": "delhi-dl",
        "name": "New Delhi, Delhi",
        "state": "Delhi",
        "district": "New Delhi",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "model_location_match": False,
        "calibration_note": (
            "Live Open-Meteo telemetry for New Delhi. ML temperature adjustment models were "
            "trained on Yamnampet climate data and are not locally re-calibrated here."
        ),
    },
    {
        "location_id": "bhubaneswar-od",
        "name": "Bhubaneswar, Khordha, Odisha",
        "state": "Odisha",
        "district": "Khordha",
        "latitude": 20.2961,
        "longitude": 85.8245,
        "model_location_match": False,
        "calibration_note": (
            "Live Open-Meteo telemetry for Bhubaneswar. ML temperature adjustment models were "
            "trained on Yamnampet climate data and are not locally re-calibrated here."
        ),
    },
    {
        "location_id": "chennai-tn",
        "name": "Chennai, Tamil Nadu",
        "state": "Tamil Nadu",
        "district": "Chennai",
        "latitude": 13.0827,
        "longitude": 80.2707,
        "model_location_match": False,
        "calibration_note": (
            "Live Open-Meteo telemetry for Chennai. ML temperature adjustment models were "
            "trained on Yamnampet climate data and are not locally re-calibrated here."
        ),
    },
    {
        "location_id": "patna-br",
        "name": "Patna, Bihar",
        "state": "Bihar",
        "district": "Patna",
        "latitude": 25.5941,
        "longitude": 85.1376,
        "model_location_match": False,
        "calibration_note": (
            "Live Open-Meteo telemetry for Patna. ML temperature adjustment models were "
            "trained on Yamnampet climate data and are not locally re-calibrated here."
        ),
    },
    {
        "location_id": "guwahati-as",
        "name": "Guwahati, Kamrup Metropolitan, Assam",
        "state": "Assam",
        "district": "Kamrup Metropolitan",
        "latitude": 26.1445,
        "longitude": 91.7362,
        "model_location_match": False,
        "calibration_note": (
            "Live Open-Meteo telemetry for Guwahati. ML temperature adjustment models were "
            "trained on Yamnampet climate data and are not locally re-calibrated here."
        ),
    },
)

_LOCATION_BY_ID = {loc["location_id"]: loc for loc in WEATHER_MONITORING_LOCATIONS}


def _location_entry_from_row(row: dict[str, Any], *, target_lat: float | None = None, target_lon: float | None = None, req_district: str | None = None) -> dict[str, Any]:
    """Normalize a location_registry row into a monitoring location payload."""
    dist_km = None
    if target_lat is not None and target_lon is not None and row.get("latitude") is not None and row.get("longitude") is not None:
        dist_km = round(haversine_km(float(target_lat), float(target_lon), float(row["latitude"]), float(row["longitude"])), 1)
    is_exact_district = bool(req_district and row.get("district") and row["district"].strip().lower() == req_district.strip().lower())
    loc_id = row["location_id"]
    model_match = loc_id == "yamnampet-tg"
    loc_name = row.get("canonical_name") or row.get("name") or loc_id
    fallback_note = _LOCATION_BY_ID.get(loc_id, {}).get("calibration_note") or (
        "Primary ML calibration site for Yamnampet / Ghatkesar (Medchal-Malkajgiri)."
        if model_match
        else f"Open-Meteo meteorological grid telemetry for {loc_name}. Not calibrated for Yamnampet ML adjustment."
    )
    return {
        "location_id": loc_id,
        "name": loc_name,
        "state": row.get("state") or "",
        "district": row.get("district") or "",
        "location_type": row.get("location_type") or "CITY_TOWN",
        "latitude": row.get("latitude"),
        "longitude": row.get("longitude"),
        "model_location_match": model_match,
        "is_exact_district_match": is_exact_district,
        "distance_km": dist_km,
        "precision": row.get("geographic_precision") or ("COORDINATE" if row.get("location_type") == "WEATHER_STATION" else "DISTRICT_CENTROID"),
        "calibration_note": fallback_note,
    }


def resolve_monitoring_location(
    location_id: str | None = None,
    *,
    state: str | None = None,
    district: str | None = None,
    repo: Any | None = None,
) -> dict[str, Any]:
    """Resolve monitoring site safely without leaking out-of-state or uncalibrated locations."""
    st_clean = canonical_state_name(state) if state else None
    dist_clean = canonical_district_name(district) if district else None
    if not location_id and not st_clean and not dist_clean:
        return dict(WEATHER_MONITORING_LOCATIONS[0])

    if location_id:
        key = str(location_id).strip()
        low = key.lower()
        if low in _LOCATION_BY_ID:
            return dict(_LOCATION_BY_ID[low])
        if repo is not None:
            for row in repo.list_locations(include_nearby=False):
                if row["location_id"].lower() == low:
                    return _location_entry_from_row(row, req_district=dist_clean)
        if low.startswith("dist::"):
            parts = key.split("::")
            if len(parts) == 3 and parts[1].strip() and parts[2].strip():
                p_state = canonical_state_name(parts[1].strip()) or parts[1].strip()
                p_dist = canonical_district_name(parts[2].strip()) or parts[2].strip()
                centroid = get_adm_centroid(p_state, p_dist)
                if centroid:
                    return {
                        "location_id": key,
                        "name": f"{p_dist}, {p_state} (District Representative Grid)",
                        "state": p_state,
                        "district": p_dist,
                        "location_type": "DISTRICT",
                        "latitude": centroid[0],
                        "longitude": centroid[1],
                        "model_location_match": False,
                        "is_exact_district_match": True,
                        "distance_km": 0.0,
                        "precision": "DISTRICT_CENTROID",
                        "calibration_note": (
                            f"Open-Meteo representative gridded weather telemetry at {p_dist} district centroid "
                            f"({centroid[0]}°N, {centroid[1]}°E). No local ground weather station or ML model is calibrated here."
                        ),
                    }
        raise ValidationError(f"Unknown monitoring location_id '{location_id}'.")

    # Geography-scoped resolution without explicit location_id (must never default to Yamnampet for other districts!)
    if repo is not None:
        scoped = repo.list_locations(
            state=st_clean,
            district=dist_clean,
            location_type=None,
            include_nearby=False,
        )
        weather_candidates = [
            loc for loc in scoped
            if loc.get("location_type") in ("CITY_TOWN", "WEATHER_STATION", "DISTRICT", "MONITORING_STATION")
        ]
        # Prefer exact district match first when a district is selected
        if dist_clean:
            exact = [
                loc for loc in weather_candidates
                if (loc.get("district") or "").strip().lower() == dist_clean.lower()
            ]
            if exact:
                return _location_entry_from_row(exact[0], req_district=dist_clean)
            centroid = get_adm_centroid(st_clean, dist_clean)
            if centroid:
                return {
                    "location_id": f"dist::{st_clean or ''}::{dist_clean}",
                    "name": f"{dist_clean}{', ' + st_clean if st_clean else ''} (District Representative Grid)",
                    "state": st_clean or "",
                    "district": dist_clean,
                    "location_type": "DISTRICT",
                    "latitude": centroid[0],
                    "longitude": centroid[1],
                    "model_location_match": False,
                    "is_exact_district_match": True,
                    "distance_km": 0.0,
                    "precision": "DISTRICT_CENTROID",
                    "calibration_note": (
                        f"Open-Meteo representative gridded weather telemetry at {dist_clean} district centroid "
                        f"({centroid[0]}°N, {centroid[1]}°E). No local ML bias-correction model is calibrated here."
                    ),
                }
        if weather_candidates:
            return _location_entry_from_row(weather_candidates[0], req_district=dist_clean)

    centroid = get_adm_centroid(st_clean, dist_clean)
    if centroid:
        label = f"{dist_clean}, {st_clean}" if dist_clean and st_clean else (dist_clean or st_clean or "India")
        return {
            "location_id": f"dist::{st_clean or ''}::{dist_clean or st_clean or 'India'}",
            "name": f"{label} (Representative Centroid Grid)",
            "state": st_clean or "",
            "district": dist_clean or "",
            "location_type": "DISTRICT",
            "latitude": centroid[0],
            "longitude": centroid[1],
            "model_location_match": False,
            "is_exact_district_match": bool(dist_clean),
            "distance_km": 0.0,
            "precision": "DISTRICT_CENTROID" if dist_clean else "STATE_CENTROID",
            "calibration_note": (
                f"Representative Open-Meteo meteorological telemetry for {label}. "
                "Local ML bias-correction is NOT calibrated for this geography."
            ),
        }

    raise ValidationError(f"Unable to resolve geographic monitoring location for state='{state}', district='{district}'.")


def _handle_domain_errors(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Map repository domain exceptions cleanly to HTTP status codes."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        try:
            return fn(*args, **kwargs)
        except ValidationError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        except ForbiddenError as exc:
            return jsonify({"success": False, "error": str(exc)}), 403
        except NotFoundError as exc:
            return jsonify({"success": False, "error": str(exc)}), 404
        except ConflictError as exc:
            return jsonify({"success": False, "error": str(exc)}), 409

    return wrapper


def create_platform_blueprint(
    *,
    plat_repo: Any,
    require_auth: Callable[..., Any],
    require_roles: Callable[..., Any],
    ingestion_engine_factory: Callable[[], IngestionEngine] | None = None,
    scheduler_getter: Callable[[], Any] | None = None,
) -> Blueprint:
    """Create Blueprint exposing multi-hazard ingestion, GIS, resources, tasks, field reports, notifications, and live stream."""
    bp = Blueprint("aaroh_platform", __name__)

    def _get_repo() -> Any:
        return plat_repo() if callable(plat_repo) else plat_repo

    def _get_engine() -> IngestionEngine:
        if ingestion_engine_factory is not None:
            return ingestion_engine_factory()
        return IngestionEngine(_get_repo())

    def _get_scheduler() -> Any:
        return scheduler_getter() if callable(scheduler_getter) else None

    # ------------------------------------------------------------------
    # Multi-location weather monitoring list & Geographic Registry
    # ------------------------------------------------------------------
    @bp.route("/api/weather/locations", methods=["GET"])
    @_handle_domain_errors
    def list_weather_locations():
        state = request.args.get("state") or None
        district = request.args.get("district") or None
        repo = _get_repo()

        if not state and not district:
            return jsonify({
                "success": True,
                "default_location_id": "yamnampet-tg",
                "scope": "All India",
                "locations": list(WEATHER_MONITORING_LOCATIONS),
            })

        st_clean = canonical_state_name(state) if state else None
        dist_clean = canonical_district_name(district) if district else None
        rows = repo.list_locations(
            state=st_clean,
            district=dist_clean,
            include_nearby=True,
        )
        weather_rows = [
            _location_entry_from_row(r, req_district=dist_clean)
            for r in rows
            if r.get("location_type") in ("CITY_TOWN", "WEATHER_STATION", "DISTRICT", "MONITORING_STATION")
        ]
        # Attach distance if reference centroid exists
        ref_centroid = get_adm_centroid(st_clean, dist_clean)
        if ref_centroid:
            for item in weather_rows:
                if item.get("latitude") is not None and item.get("longitude") is not None:
                    item["distance_km"] = round(
                        haversine_km(ref_centroid[0], ref_centroid[1], float(item["latitude"]), float(item["longitude"])),
                        1,
                    )

        default_loc = resolve_monitoring_location(
            location_id=None,
            state=st_clean,
            district=dist_clean,
            repo=repo,
        )
        if not any(loc["location_id"] == default_loc["location_id"] for loc in weather_rows):
            weather_rows.insert(0, default_loc)
        else:
            # Ensure exact/default site appears first
            weather_rows.sort(
                key=lambda x: (
                    0 if x["location_id"] == default_loc["location_id"] else 1,
                    0 if x.get("is_exact_district_match") else 1,
                    x.get("distance_km") if x.get("distance_km") is not None else 9999.0,
                )
            )

        return jsonify({
            "success": True,
            "default_location_id": default_loc["location_id"],
            "scope": f"{dist_clean}, {st_clean}" if dist_clean and st_clean else (st_clean or "India"),
            "locations": weather_rows,
        })

    @bp.route("/api/locations", methods=["GET"])
    @_handle_domain_errors
    def get_locations_registry():
        state = request.args.get("state") or None
        district = request.args.get("district") or None
        location_type = request.args.get("location_type") or None
        include_nearby = str(request.args.get("include_nearby", "true")).strip().lower() in ("true", "1", "yes")
        locs = _get_repo().list_locations(
            state=state,
            district=district,
            location_type=location_type,
            include_nearby=include_nearby,
        )
        return jsonify({
            "success": True,
            "count": len(locs),
            "locations": locs,
        })

    @bp.route("/api/models/registry", methods=["GET"])
    @_handle_domain_errors
    def get_models_registry():
        hazard_type = request.args.get("hazard_type") or None
        models = _get_repo().list_model_registry(hazard_type=hazard_type)
        return jsonify({
            "success": True,
            "count": len(models),
            "models": models,
        })

    @bp.route("/api/sources/registry", methods=["GET"])
    @_handle_domain_errors
    def get_sources_registry():
        sources = _get_repo().list_sources()
        return jsonify({
            "success": True,
            "count": len(sources),
            "sources": sources,
        })

    @bp.route("/api/hazard-observations", methods=["GET"])
    @_handle_domain_errors
    def get_hazard_observations():
        hazard_type = request.args.get("hazard_type") or None
        state = request.args.get("state") or None
        district = request.args.get("district") or None
        limit_raw = request.args.get("limit", "40")
        try:
            limit = int(limit_raw)
        except ValueError as exc:
            raise ValidationError("limit must be an integer.") from exc
        observations = _get_repo().list_hazard_observations(
            hazard_type=hazard_type,
            state=state,
            district=district,
            limit=limit,
        )
        return jsonify({
            "success": True,
            "count": len(observations),
            "observations": observations,
        })

    @bp.route("/api/unresolved-locations", methods=["GET"])
    @require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
    @_handle_domain_errors
    def get_unresolved_locations():
        items = _get_repo().list_unresolved_locations(limit=100)
        return jsonify({
            "success": True,
            "count": len(items),
            "items": items,
        })

    # ------------------------------------------------------------------
    # Geographic hierarchy & National / State / District dashboard summary
    # ------------------------------------------------------------------
    @bp.route("/api/regions", methods=["GET"])
    @_handle_domain_errors
    def get_regions():
        level = request.args.get("level") or None
        state = request.args.get("state") or None
        regions = _get_repo().list_regions(level=level, state=state)
        return jsonify({
            "success": True,
            "count": len(regions),
            "regions": regions,
        })

    @bp.route("/api/geography/hierarchy", methods=["GET"])
    @_handle_domain_errors
    def get_geography_hierarchy():
        hierarchy = _get_repo().get_geography_hierarchy()
        return jsonify({
            "success": True,
            **hierarchy,
        })

    @bp.route("/api/boundaries/geojson", methods=["GET"])
    @_handle_domain_errors
    def get_boundaries_geojson():
        level = request.args.get("level", "ADM1")
        state = request.args.get("state") or None
        district = request.args.get("district") or None
        fc = get_boundary_geojson(level=level, state=state, district=district)
        return jsonify({
            "success": True,
            **fc,
        })

    @bp.route("/api/dashboard/summary", methods=["GET"])
    @_handle_domain_errors
    def get_dashboard_summary():
        classification = request.args.get("classification") or None
        state = request.args.get("state") or None
        district = request.args.get("district") or None
        repo = _get_repo()
        summary = repo.get_geographic_summary(
            classification=classification,
            state=state,
            district=district,
        )
        live_state = repo.get_live_stream_state()
        return jsonify({
            "success": True,
            "freshness": live_state,
            "boundary_metadata": get_boundary_metadata(),
            "summary": summary,
        })

    # ------------------------------------------------------------------
    # Standardized Hazard Events & Source Health / Ingestion
    # ------------------------------------------------------------------
    @bp.route("/api/hazard-events", methods=["GET"])
    @_handle_domain_errors
    def list_hazard_events():
        hours_raw = request.args.get("hours")
        hours = None
        if hours_raw not in (None, ""):
            try:
                hours = int(hours_raw)
            except ValueError as exc:
                raise ValidationError("hours query parameter must be an integer.") from exc

        try:
            page = int(request.args.get("page", 1))
            page_size = int(request.args.get("page_size", 50))
        except ValueError as exc:
            raise ValidationError("page and page_size must be integers.") from exc

        inside_india_only = str(request.args.get("inside_india_only", "")).strip().lower() in ("true", "1", "yes")
        geo_ver = request.args.get("geo_verification_status") or None

        repo = _get_repo()
        result = repo.list_hazard_events(
            hazard_type=request.args.get("hazard_type") or None,
            severity=request.args.get("severity") or None,
            classification=request.args.get("classification") or None,
            state=request.args.get("state") or None,
            district=request.args.get("district") or None,
            source_id=request.args.get("source_id") or None,
            hours=hours,
            query=request.args.get("q") or None,
            geo_verification_status=geo_ver,
            inside_india_only=inside_india_only,
            page=page,
            page_size=page_size,
        )
        return jsonify({
            "success": True,
            "freshness": repo.get_live_stream_state(),
            "metadata": {
                "hazard_types": list(ALL_HAZARD_TYPES),
                "severities": list(STANDARD_SEVERITIES),
                "classifications": list(DATA_CLASSIFICATIONS),
                "boundary_metadata": get_boundary_metadata(),
            },
            **result,
        })

    @bp.route("/api/hazard-events/<event_id>", methods=["GET"])
    @_handle_domain_errors
    def get_hazard_event(event_id: str):
        event = _get_repo().get_hazard_event(event_id)
        return jsonify({
            "success": True,
            "event": event,
        })

    @bp.route("/api/sources", methods=["GET"])
    @_handle_domain_errors
    def list_sources():
        repo = _get_repo()
        sources = repo.list_sources()
        runs = repo.list_ingestion_runs(limit=25)
        sch = _get_scheduler()
        return jsonify({
            "success": True,
            "count": len(sources),
            "freshness": repo.get_live_stream_state(),
            "scheduler": sch.get_status() if sch is not None else {"running": False, "mode": "unattached"},
            "sources": sources,
            "recent_runs": runs,
        })

    @bp.route("/api/sources/<source_id>/config", methods=["PATCH"])
    @require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
    @_handle_domain_errors
    def update_source_config(source_id: str):
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        updated = _get_repo().update_source_config(
            source_id=source_id,
            enabled=body.get("enabled") if "enabled" in body else None,
            interval_minutes=body.get("retrieval_frequency_minutes") if "retrieval_frequency_minutes" in body else None,
        )
        return jsonify({
            "success": True,
            "source": updated,
        })

    @bp.route("/api/scheduler/status", methods=["GET"])
    @require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
    @_handle_domain_errors
    def scheduler_status():
        repo = _get_repo()
        sch = _get_scheduler()
        return jsonify({
            "success": True,
            "scheduler": sch.get_status() if sch is not None else {"running": False, "mode": "unattached"},
            "sources": repo.list_sources(),
        })

    @bp.route("/api/stream/updates", methods=["GET"])
    def stream_updates():
        """Server-Sent Events endpoint emitting incremental change_token updates for live dashboard refresh."""
        once = str(request.args.get("once", "")).strip().lower() in ("1", "true", "yes")
        try:
            max_events = 1 if once else max(1, min(int(request.args.get("max_events", 240)), 1000))
        except ValueError:
            max_events = 240

        def generate():
            repo = _get_repo()
            last_token = None
            emitted = 0
            yield "retry: 10000\n\n"
            while emitted < max_events:
                state = repo.get_live_stream_state()
                if state["change_token"] != last_token:
                    last_token = state["change_token"]
                    payload = json.dumps(state)
                    yield f"event: dashboard_update\ndata: {payload}\n\n"
                    emitted += 1
                    if once or emitted >= max_events:
                        break
                else:
                    yield f"event: heartbeat\ndata: {json.dumps({'server_time': state['server_time']})}\n\n"
                    emitted += 1
                    if emitted >= max_events:
                        break
                time.sleep(5.0)

        return Response(
            stream_with_context(generate()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @bp.route("/api/sources/runs", methods=["GET"])
    @_handle_domain_errors
    def list_ingestion_runs():
        source_id = request.args.get("source_id") or None
        try:
            limit = int(request.args.get("limit", 25))
        except ValueError as exc:
            raise ValidationError("limit must be an integer.") from exc
        runs = _get_repo().list_ingestion_runs(source_id=source_id, limit=limit)
        return jsonify({
            "success": True,
            "count": len(runs),
            "runs": runs,
        })

    @bp.route("/api/sources/ingest", methods=["POST"])
    @require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
    @_handle_domain_errors
    def trigger_ingestion():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValidationError("JSON body must be an object.")
        source_id = body.get("source_id") or None
        engine = _get_engine()
        summaries = engine.run(source_id=source_id)
        report = {
            "runs": summaries,
            "total_fetched": sum(int(s.get("fetched", 0)) for s in summaries),
            "total_inserted": sum(int(s.get("inserted", 0)) for s in summaries),
            "total_updated": sum(int(s.get("updated", 0)) for s in summaries),
            "alerts_created": sum(int(s.get("alerts_created", 0)) for s in summaries),
        }
        return jsonify({
            "success": True,
            "triggered_by": g.current_user.get("username"),
            "notice": (
                "Ingestion synchronizes public situational events and pending review alerts. "
                "Human officer verification is still required before emergency activation."
            ),
            "report": report,
        })

    # ------------------------------------------------------------------
    # Alert-to-Incident Conversion
    # ------------------------------------------------------------------
    @bp.route("/api/alerts/<alert_id>/convert-to-incident", methods=["POST"])
    @require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
    @_handle_domain_errors
    def convert_alert_to_incident(alert_id: str):
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValidationError("JSON body must be an object.")
        incident = _get_repo().convert_alert_to_incident(
            alert_id=alert_id,
            actor_user=g.current_user,
            title=body.get("title") or None,
            description=body.get("description") or None,
            assigned_department=body.get("assigned_department") or None,
        )
        return jsonify({
            "success": True,
            "incident": incident,
        }), 201

    # ------------------------------------------------------------------
    # Emergency Resource Management
    # ------------------------------------------------------------------
    @bp.route("/api/resources", methods=["GET", "POST"])
    @require_auth
    @_handle_domain_errors
    def resources_collection():
        if request.method == "GET":
            resources = _get_repo().list_resources(
                current_user=g.current_user,
                resource_type=request.args.get("resource_type") or None,
                availability_status=request.args.get("availability_status") or None,
                state=request.args.get("state") or None,
                district=request.args.get("district") or None,
                query=request.args.get("q") or None,
            )
            return jsonify({
                "success": True,
                "count": len(resources),
                "metadata": {
                    "resource_types": list(RESOURCE_TYPES),
                    "resource_statuses": list(RESOURCE_STATUSES),
                },
                "resources": resources,
            })

        if g.current_user.get("role") not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only Administrators and Disaster Management Officers may register resources.")
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        created = _get_repo().create_resource(body, actor_user=g.current_user)
        return jsonify({
            "success": True,
            "resource": created,
        }), 201

    @bp.route("/api/resources/<resource_id>/deploy", methods=["POST"])
    @require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
    @_handle_domain_errors
    def deploy_or_update_resource(resource_id: str):
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        qty_raw = body.get("quantity_allocated", 1)
        try:
            qty = int(qty_raw)
        except (TypeError, ValueError) as exc:
            raise ValidationError("quantity_allocated must be a positive integer.") from exc

        updated = _get_repo().deploy_or_update_resource(
            resource_id=resource_id,
            action=body.get("action"),
            actor_user=g.current_user,
            note=body.get("note"),
            incident_id=body.get("incident_id") or None,
            quantity_allocated=qty,
            new_status=body.get("new_status") or None,
        )
        return jsonify({
            "success": True,
            "resource": updated,
        })

    @bp.route("/api/resources/<resource_id>/history", methods=["GET"])
    @require_auth
    @_handle_domain_errors
    def get_resource_history(resource_id: str):
        history = _get_repo().get_resource_history(resource_id)
        return jsonify({
            "success": True,
            "resource_id": resource_id,
            "history": history,
        })

    # ------------------------------------------------------------------
    # Inter-Department Coordination & Tasks
    # ------------------------------------------------------------------
    @bp.route("/api/tasks", methods=["GET", "POST"])
    @require_auth
    @_handle_domain_errors
    def tasks_collection():
        if request.method == "GET":
            tasks = _get_repo().list_tasks_for_user(
                current_user=g.current_user,
                department=request.args.get("department") or None,
                status=request.args.get("status") or None,
                incident_id=request.args.get("incident_id") or None,
                state=request.args.get("state") or None,
                district=request.args.get("district") or None,
            )
            return jsonify({
                "success": True,
                "count": len(tasks),
                "metadata": {
                    "departments": list(DEPARTMENTS),
                    "task_statuses": list(TASK_STATUSES),
                    "task_priorities": list(TASK_PRIORITIES),
                    "allowed_transitions": {
                        k: list(v) for k, v in ALLOWED_TASK_TRANSITIONS.items()
                    },
                },
                "tasks": tasks,
            })

        if g.current_user.get("role") not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only Administrators and Disaster Management Officers may create department tasks.")
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        task = _get_repo().create_task(body, actor_user=g.current_user)
        return jsonify({
            "success": True,
            "task": task,
        }), 201

    @bp.route("/api/tasks/<task_id>/status", methods=["PATCH"])
    @require_auth
    @_handle_domain_errors
    def update_task_status(task_id: str):
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        task = _get_repo().update_task_status(
            task_id=task_id,
            new_status=body.get("status"),
            note=body.get("note"),
            actor_user=g.current_user,
        )
        return jsonify({
            "success": True,
            "task": task,
        })

    @bp.route("/api/tasks/<task_id>/history", methods=["GET"])
    @require_auth
    @_handle_domain_errors
    def get_task_history(task_id: str):
        history = _get_repo().get_task_history(task_id, current_user=g.current_user)
        return jsonify({
            "success": True,
            "task_id": task_id,
            "history": history,
        })

    # ------------------------------------------------------------------
    # Field Reporting, Officer Verification & Evidence Files
    # ------------------------------------------------------------------
    @bp.route("/api/field-reports", methods=["GET", "POST"])
    @require_auth
    @_handle_domain_errors
    def field_reports_collection():
        if request.method == "GET":
            reports = _get_repo().list_field_reports_for_user(
                current_user=g.current_user,
                incident_id=request.args.get("incident_id") or None,
                state=request.args.get("state") or None,
                district=request.args.get("district") or None,
            )
            return jsonify({
                "success": True,
                "count": len(reports),
                "reports": reports,
            })

        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        report = _get_repo().create_field_report(body, actor_user=g.current_user)
        return jsonify({
            "success": True,
            "report": report,
        }), 201

    @bp.route("/api/field-reports/<report_id>/verify", methods=["POST"])
    @require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
    @_handle_domain_errors
    def verify_field_report(report_id: str):
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        report = _get_repo().verify_field_report(
            report_id=report_id,
            status=body.get("status"),
            note=body.get("note"),
            actor_user=g.current_user,
        )
        return jsonify({
            "success": True,
            "report": report,
        })

    @bp.route("/api/field-reports/<report_id>/evidence", methods=["POST"])
    @require_auth
    @_handle_domain_errors
    def upload_field_evidence(report_id: str):
        if "file" not in request.files:
            raise ValidationError("Multipart file field 'file' is required.")
        upload = request.files["file"]
        raw_bytes = upload.read()
        meta = _get_repo().save_evidence_file(
            report_id=report_id,
            filename=upload.filename or "",
            mime_type=upload.mimetype or "",
            raw_bytes=raw_bytes,
            actor_user=g.current_user,
        )
        return jsonify({
            "success": True,
            "evidence": meta,
        }), 201

    @bp.route("/api/evidence/<evidence_id>", methods=["GET"])
    @require_auth
    @_handle_domain_errors
    def download_evidence(evidence_id: str):
        meta, ev_obj = _get_repo().get_evidence_for_user(evidence_id, current_user=g.current_user)
        target = ev_obj.local_path if ev_obj.local_path is not None else io.BytesIO(ev_obj.data or b"")
        return send_file(
            target,
            mimetype=meta["mime_type"],
            as_attachment=True,
            download_name=meta["original_filename"],
        )

    # ------------------------------------------------------------------
    # In-App Operational Notifications & Preferences
    # ------------------------------------------------------------------
    @bp.route("/api/notifications", methods=["GET"])
    @require_auth
    @_handle_domain_errors
    def list_notifications():
        unread_only = str(request.args.get("unread_only", "")).strip().lower() == "true"
        repo = _get_repo()
        result = repo.list_notifications_for_user(
            current_user=g.current_user,
            unread_only=unread_only,
        )
        caps = get_channel_capabilities()
        ext_live = any(
            caps[c]["configured"] and not caps[c]["dev_mode"]
            for c in ("EMAIL", "SMS", "PUSH")
        )
        return jsonify({
            "success": True,
            "delivery_mode": "IN_APP_PLUS_ADAPTERS",
            "external_dispatch_configured": ext_live,
            "channel_capabilities": caps,
            "notice": (
                "In-app notifications active. External channels honor AAROH_NOTIFICATION_DEV_MODE "
                "and report NOT_CONFIGURED until provider credentials are supplied."
            ),
            **result,
        })

    @bp.route("/api/notifications/deliveries", methods=["GET"])
    @require_auth
    @_handle_domain_errors
    def list_notification_deliveries():
        nid = request.args.get("notification_id") or None
        try:
            limit = int(request.args.get("limit", 50))
        except ValueError as exc:
            raise ValidationError("limit must be an integer.") from exc
        rows = _get_repo().list_notification_deliveries(
            current_user=g.current_user,
            notification_id=nid,
            limit=limit,
        )
        return jsonify({
            "success": True,
            "count": len(rows),
            "channel_capabilities": get_channel_capabilities(),
            "deliveries": rows,
        })

    @bp.route("/api/notifications/test", methods=["POST"])
    @require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
    @_handle_domain_errors
    def test_notification_dispatch():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        channels = body.get("channels") if isinstance(body.get("channels"), list) else None
        if "idempotency_key" in body and body["idempotency_key"] is not None:
            raw_idem = body["idempotency_key"]
            if not isinstance(raw_idem, str) or not raw_idem.strip() or len(raw_idem.strip()) > 128:
                raise ValidationError("idempotency_key must be a non-empty string up to 128 characters.")
            explicit_idem = raw_idem.strip()
        else:
            explicit_idem = f"diag-{uuid.uuid4().hex[:12]}"
        out = _get_repo().dispatch_notification_to_user(
            title=body.get("title") or "AAROH Test Notification Dispatch",
            message=body.get("message") or "Diagnostic multi-channel dispatch verification.",
            target_user=g.current_user,
            notification_type="DIAGNOSTIC_TEST",
            channels=channels,
            entity_type="system",
            entity_id="diagnostic",
            idempotency_key=explicit_idem,
        )
        return jsonify({
            "success": True,
            "channel_capabilities": get_channel_capabilities(),
            **out,
        }), 201

    @bp.route("/api/notifications/<notification_id>/read", methods=["POST"])
    @require_auth
    @_handle_domain_errors
    def mark_notification_read(notification_id: str):
        _get_repo().mark_notification_read(notification_id, current_user=g.current_user)
        return jsonify({"success": True})

    @bp.route("/api/notifications/preferences", methods=["GET", "PATCH"])
    @require_auth
    @_handle_domain_errors
    def notification_preferences():
        user_id = g.current_user["user_id"]
        if request.method == "GET":
            prefs = _get_repo().get_notification_preferences(user_id)
            return jsonify({"success": True, "preferences": prefs})
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        prefs = _get_repo().update_notification_preferences(user_id, body)
        return jsonify({"success": True, "preferences": prefs})

    # ------------------------------------------------------------------
    # KAVACH National Hazard Overview, Hazard Detail & Authority Action Tracker
    # ------------------------------------------------------------------
    @bp.route("/api/hazards/overview", methods=["GET"])
    @_handle_domain_errors
    def get_hazards_overview():
        state = request.args.get("state") or None
        district = request.args.get("district") or None
        repo = _get_repo()
        data = repo.get_hazards_overview(state=state, district=district)
        return jsonify({
            "success": True,
            "freshness": repo.get_live_stream_state(),
            **data,
        })

    @bp.route("/api/hazards/<slug>", methods=["GET"])
    @_handle_domain_errors
    def get_hazard_detail(slug: str):
        state = request.args.get("state") or None
        district = request.args.get("district") or None
        data = _get_repo().get_hazard_detail(slug=slug, state=state, district=district)
        return jsonify({"success": True, **data})

    @bp.route("/api/authority-actions", methods=["GET", "POST"])
    @require_auth
    @_handle_domain_errors
    def authority_actions_collection():
        repo = _get_repo()
        if request.method == "GET":
            rows = repo.list_authority_actions(
                hazard_type=request.args.get("hazard_type") or None,
                status=request.args.get("status") or None,
                department=request.args.get("department") or None,
                state=request.args.get("state") or None,
                district=request.args.get("district") or None,
            )
            return jsonify({
                "success": True,
                "count": len(rows),
                "allowed_statuses": list(AUTHORITY_ACTION_STATUSES),
                "allowed_badges": list(AUTHORITY_VERIFICATION_BADGES),
                "departments": list(DEPARTMENTS),
                "priorities": list(TASK_PRIORITIES),
                "actions": rows,
            })

        if g.current_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER may create authority actions.")
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        created = repo.create_authority_action(body, actor_user=g.current_user)
        return jsonify({"success": True, "action": created}), 201

    @bp.route("/api/authority-actions/<action_id>", methods=["PATCH"])
    @require_auth
    @_handle_domain_errors
    def update_authority_action(action_id: str):
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("JSON request body is required.")
        updated = _get_repo().update_authority_action(action_id, body, actor_user=g.current_user)
        return jsonify({"success": True, "action": updated})

    @bp.route("/api/authority-actions/<action_id>/history", methods=["GET"])
    @require_auth
    @_handle_domain_errors
    def get_authority_action_history(action_id: str):
        history = _get_repo().get_authority_action_history(action_id)
        return jsonify({"success": True, "count": len(history), "history": history})

    @bp.route("/api/admin/system-health", methods=["GET"])
    @require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
    @_handle_domain_errors
    def admin_system_health():
        health = _get_repo().get_system_health(scheduler=_get_scheduler())
        return jsonify({"success": True, "health": health})

    return bp
