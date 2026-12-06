"""Bounded, resumable historical backfill pipelines for USGS Earthquakes and ADM2 Weather."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
import re
import time
from typing import Any, Callable
import uuid
from zoneinfo import ZoneInfo

import requests

try:
    from .ingestion.geo import (
        _find_matching_unit,
        _load_boundaries,
        canonical_district_name,
        canonical_state_name,
        get_adm_centroid,
        get_boundary_metadata,
        resolve_coordinates_to_india,
    )
    from .ingestion.weather_archival import OpenMeteoHistoricalWeatherAdapter
except ImportError:
    from ingestion.geo import (
        _find_matching_unit,
        _load_boundaries,
        canonical_district_name,
        canonical_state_name,
        get_adm_centroid,
        get_boundary_metadata,
        resolve_coordinates_to_india,
    )
    from ingestion.weather_archival import OpenMeteoHistoricalWeatherAdapter

logger = logging.getLogger("aaroh.historical_backfill")

IST = ZoneInfo("Asia/Kolkata")
USGS_FDSN_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
USER_AGENT = "KAVACH-Disaster-Hub/2.0 (historical-backfill)"

# Curated multi-zone Indian districts resolved authoritatively from GeoBoundaries IND-ADM2
DEFAULT_EXPANSION_DISTRICTS: tuple[tuple[str, str, str], ...] = (
    ("dist-mumbai-suburban-mh", "Maharashtra", "Mumbai Suburban"),
    ("dist-bengaluru-urban-ka", "Karnataka", "Bengaluru Urban"),
    ("dist-kolkata-wb", "West Bengal", "Kolkata"),
    ("dist-lucknow-up", "Uttar Pradesh", "Lucknow"),
    ("dist-bhopal-mp", "Madhya Pradesh", "Bhopal"),
    ("dist-visakhapatnam-ap", "Andhra Pradesh", "Visakhapatnam"),
    ("dist-thiruvananthapuram-kl", "Kerala", "Thiruvananthapuram"),
    ("dist-chandigarh-ch", "Chandigarh", "Chandigarh"),
    ("dist-dehradun-uk", "Uttarakhand", "Dehradun"),
    ("dist-raipur-cg", "Chhattisgarh", "Raipur"),
)


def _fetch_usgs_chunk(
    start_d: date,
    end_d: date,
    min_magnitude: float,
    timeout: int = 20,
    max_retries: int = 2,
    backoff_base_seconds: float = 0.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    params = {
        "format": "geojson",
        "starttime": start_d.isoformat(),
        "endtime": end_d.isoformat(),
        "minlatitude": 6.0,
        "maxlatitude": 38.0,
        "minlongitude": 68.0,
        "maxlongitude": 98.0,
        "minmagnitude": float(min_magnitude),
        "limit": 500,
        "orderby": "time-asc",
    }
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = requests.get(
                USGS_FDSN_URL,
                params=params,
                headers={"User-Agent": USER_AGENT},
                timeout=timeout,
            )
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if (retry_after and retry_after.isdigit()) else (
                    backoff_base_seconds * (2 ** attempt)
                )
                last_exc = requests.HTTPError("USGS HTTP 429 rate limited")
                if attempt < max_retries and delay > 0:
                    sleep_fn(min(16.0, delay))
                continue
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as exc:
            last_exc = exc
            if attempt < max_retries and backoff_base_seconds > 0:
                sleep_fn(min(16.0, backoff_base_seconds * (2 ** attempt)))
    assert last_exc is not None
    raise last_exc


def backfill_usgs_earthquakes(
    repo: Any,
    start_date: str | None = None,
    end_date: str | None = None,
    min_magnitude: float = 3.0,
    chunk_days: int = 45,
    max_chunks: int = 4,
    default_lookback_days: int = 90,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Incrementally backfill India-filtered historical earthquakes from USGS FDSN into Phase 6A archive."""
    today_ist = datetime.now(IST).date()
    end_d = date.fromisoformat(end_date) if end_date else today_ist

    if start_date:
        start_d = date.fromisoformat(start_date)
    else:
        with repo.ops._connect() as conn:
            row = conn.execute(
                "SELECT MAX(observed_date) FROM historical_hazard_records "
                "WHERE hazard_type = 'Earthquake' AND source_id = 'SRC-USGS-EQ'"
            ).fetchone()
            last_d = row[0] if row and row[0] else None
        if last_d:
            start_d = date.fromisoformat(last_d) + timedelta(days=1)
        else:
            start_d = end_d - timedelta(days=default_lookback_days)

    if start_d > end_d:
        return {
            "status": "UP_TO_DATE",
            "chunks_processed": 0,
            "fetched_raw": 0,
            "inserted": 0,
            "duplicates": 0,
            "rejected": 0,
        }

    total_raw = 0
    total_inserted = 0
    total_duplicates = 0
    total_rejected = 0
    chunks_processed = 0
    version_ids: list[str] = []

    cur_start = start_d
    while cur_start <= end_d and chunks_processed < max_chunks:
        cur_end = min(end_d, cur_start + timedelta(days=max(1, int(chunk_days)) - 1))
        payload = _fetch_usgs_chunk(cur_start, cur_end, min_magnitude=min_magnitude, sleep_fn=sleep_fn)
        features = payload.get("features") or []
        total_raw += len(features)

        raw_records: list[dict[str, Any]] = []
        for feat in features:
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates") or []
            if len(coords) < 2:
                continue
            lon, lat = coords[0], coords[1]
            depth = coords[2] if len(coords) >= 3 else None
            ev_id = str(feat.get("id") or props.get("code") or "").strip()
            time_ms = props.get("time")
            mag = props.get("mag")
            if not ev_id or time_ms is None or mag is None:
                continue
            obs_iso = datetime.fromtimestamp(float(time_ms) / 1000.0, tz=timezone.utc).isoformat()
            raw_records.append({
                "hazard_type": "Earthquake",
                "source_id": "SRC-USGS-EQ",
                "source_record_id": ev_id,
                "latitude": lat,
                "longitude": lon,
                "observed_at": obs_iso,
                "quality_status": "VERIFIED" if props.get("status") == "reviewed" else "PROVISIONAL",
                "measurements": {
                    "magnitude": float(mag),
                    **({"depth_km": max(0.0, float(depth))} if depth is not None else {}),
                },
                "attributes": {
                    "place": props.get("place"),
                    "usgs_status": props.get("status"),
                    "magType": props.get("magType"),
                    "tsunami_flag": int(props.get("tsunami") or 0),
                    "url": props.get("url"),
                },
            })

        tag = f"usgs-eq-{cur_start.isoformat()}-to-{cur_end.isoformat()}"
        summary = repo.register_and_archive_historical_dataset(
            dataset_name="usgs-india-earthquake-catalog",
            hazard_type="Earthquake",
            version_tag=tag,
            collection_method=f"USGS FDSN GeoJSON API (M>={min_magnitude}, India bbox 6-38N 68-98E)",
            geographic_coverage="India Polygon Verified (GeoBoundaries IND-ADM1/ADM2)",
            raw_records=raw_records,
            source_id="SRC-USGS-EQ",
            notes="Historical seismic catalog entries; NOT earthquake predictions.",
        )
        version_ids.append(summary["dataset_version_id"])
        total_inserted += summary["inserted"]
        total_duplicates += summary["duplicates"]
        total_rejected += summary["rejected_count"]
        chunks_processed += 1
        cur_start = cur_end + timedelta(days=1)
        if cur_start <= end_d and chunks_processed < max_chunks:
            sleep_fn(0.25)

    return {
        "status": "COMPLETED",
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "chunks_processed": chunks_processed,
        "fetched_raw": total_raw,
        "inserted": total_inserted,
        "duplicates": total_duplicates,
        "rejected": total_rejected,
        "dataset_version_ids": version_ids,
    }


def register_adm2_district_centroids(
    repo: Any,
    districts_spec: tuple[tuple[str, str, str], ...] = DEFAULT_EXPANSION_DISTRICTS,
) -> dict[str, Any]:
    """Register verified GeoBoundaries IND-ADM2 district centroids in location_registry (INSERT OR IGNORE)."""
    now_iso = datetime.now(IST).isoformat(timespec="seconds")
    registered: list[str] = []
    skipped_or_existing: list[str] = []
    failed: list[str] = []

    with repo.ops._connect() as conn:
        for loc_id, state_name, dist_name in districts_spec:
            centroid = get_adm_centroid(state=state_name, district=dist_name)
            if centroid is None:
                failed.append(f"{loc_id}: ADM2 centroid not found")
                continue
            lat, lon, matched_name = centroid
            geo = resolve_coordinates_to_india(lat, lon)
            if not geo["inside_india"]:
                failed.append(f"{loc_id}: centroid outside India boundary")
                continue

            cur = conn.execute(
                """
                INSERT OR IGNORE INTO location_registry (
                    location_id, location_type, canonical_name, state, district,
                    parent_location_id, latitude, longitude, geographic_precision,
                    source_provider, is_verified_boundary, notes, created_at
                ) VALUES (?, 'DISTRICT', ?, ?, ?, 'LOC-IN', ?, ?, 'DISTRICT_CENTROID', 'GeoBoundaries IND-ADM2', 1, ?, ?)
                """,
                (
                    loc_id,
                    f"{matched_name} District Centroid, {state_name}",
                    state_name,
                    matched_name,
                    lat,
                    lon,
                    "Bbox-derived ADM2 district centroid for multi-district weather archival",
                    now_iso,
                ),
            )
            if cur.rowcount == 1:
                registered.append(loc_id)
            else:
                skipped_or_existing.append(loc_id)

    return {
        "registered_count": len(registered),
        "registered_ids": registered,
        "already_present_count": len(skipped_or_existing),
        "failed": failed,
    }


def backfill_multi_district_weather(
    repo: Any,
    lookback_days: int = 14,
    provider_lag_days: int = 2,
    max_locations_per_run: int = 10,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Resumable bounded historical weather backfill across registered locations & ADM2 centroids."""
    all_locs = repo.list_weather_archival_locations()
    latest_dates = repo.get_latest_weather_dates("SRC-OPENMETEO-WEATHER")
    today_ist = datetime.now(IST).date()
    end_date = today_ist - timedelta(days=provider_lag_days)

    due_locs = []
    for loc in all_locs:
        last_str = latest_dates.get(loc["location_id"])
        if not last_str or date.fromisoformat(last_str) < end_date:
            due_locs.append(loc)

    target_batch = due_locs[: max(1, int(max_locations_per_run))]
    if not target_batch:
        return {
            "status": "UP_TO_DATE",
            "total_registered_locations": len(all_locs),
            "targeted_locations": 0,
            "inserted": 0,
            "duplicates": 0,
        }

    adapter = OpenMeteoHistoricalWeatherAdapter(
        provider_lag_days=provider_lag_days,
        initial_lookback_days=lookback_days,
        backoff_base_seconds=0.5,
        sleep_fn=sleep_fn,
    )
    adapter.bind_repository(repo)
    adapter._resolve_target_locations = lambda: target_batch  # type: ignore[method-assign]

    started_at = datetime.now(IST).isoformat(timespec="seconds")
    result = adapter.fetch_events([])
    finished_at = datetime.now(IST).isoformat(timespec="seconds")
    run_id = f"RUN-BKF-{uuid.uuid4().hex[:10].upper()}"
    counts = repo.persist_ingestion_result(
        run_id=run_id,
        started_at=started_at,
        finished_at=finished_at,
        result=result,
        attempts=1,
        duration_ms=None,
        trigger_mode="MANUAL",
    )

    return {
        "status": result.status,
        "run_id": run_id,
        "total_registered_locations": len(all_locs),
        "targeted_locations": len(target_batch),
        "targeted_location_ids": [l["location_id"] for l in target_batch],
        "inserted": counts["inserted"],
        "duplicates": counts["duplicates"],
        "error_message": result.error_message,
    }


def _slug_part(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(raw or "").strip().lower()).strip("-")


def extract_verified_adm2_district_catalog() -> dict[str, Any]:
    """Extract all valid Indian ADM2 district centroids from GeoBoundaries IND-ADM2."""
    meta = get_boundary_metadata()
    boundaries = _load_boundaries()
    adm1 = boundaries.get("adm1", [])
    adm2 = boundaries.get("adm2", [])

    seen_pairs: set[tuple[str, str]] = set()
    catalog: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []

    for unit in adm2:
        raw_dist = str(unit.get("name") or "").strip()
        polys = unit.get("polygons") or []
        best_poly = max(
            (p for p in polys if p.get("bbox")),
            key=lambda p: abs(p["bbox"][2] - p["bbox"][0]) * abs(p["bbox"][3] - p["bbox"][1]),
            default=None,
        )
        if not best_poly or not raw_dist:
            rejected.append({"raw_district": raw_dist or "<empty>", "reason": "missing_polygon_or_name"})
            continue

        bbox = best_poly["bbox"]
        clon = round((bbox[0] + bbox[2]) / 2.0, 4)
        clat = round((bbox[1] + bbox[3]) / 2.0, 4)
        geo = resolve_coordinates_to_india(clat, clon)
        if not geo["inside_india"]:
            rejected.append({"raw_district": raw_dist, "reason": geo["geo_verification_status"]})
            continue

        matched_st = _find_matching_unit(clon, clat, adm1) or geo.get("state")
        if not matched_st:
            rejected.append({"raw_district": raw_dist, "reason": "no_adm1_state_match"})
            continue

        canon_state = canonical_state_name(matched_st) or str(matched_st)
        canon_dist = canonical_district_name(raw_dist) or raw_dist
        pair_key = (canon_state.lower(), canon_dist.lower())
        if pair_key in seen_pairs:
            rejected.append({"raw_district": raw_dist, "reason": "duplicate_adm2_pair"})
            continue
        seen_pairs.add(pair_key)

        loc_id = f"adm2-{_slug_part(canon_state)}-{_slug_part(canon_dist)}"
        catalog.append({
            "location_id": loc_id[:80],
            "state": canon_state,
            "district": canon_dist,
            "latitude": clat,
            "longitude": clon,
            "geo_verification_status": geo["geo_verification_status"],
            "adm2_dataset_id": meta.get("adm2_id") or "IND-ADM2",
            "adm2_source": meta.get("adm2_source") or "GeoBoundaries IND-ADM2",
        })

    return {
        "adm2_id": meta.get("adm2_id"),
        "adm2_source": meta.get("adm2_source"),
        "adm2_license": meta.get("adm2_license"),
        "raw_adm2_count": len(adm2),
        "validated_count": len(catalog),
        "rejected_count": len(rejected),
        "rejected": rejected,
        "catalog": catalog,
    }


def register_all_adm2_district_centroids(
    repo: Any,
    max_new: int | None = None,
) -> dict[str, Any]:
    """Register remaining validated Indian ADM2 district centroids into location_registry without duplicates."""
    extracted = extract_verified_adm2_district_catalog()
    now_iso = datetime.now(IST).isoformat(timespec="seconds")

    with repo.ops._connect() as conn:
        existing_rows = conn.execute(
            "SELECT location_id, location_type, state, district FROM location_registry"
        ).fetchall()
        existing_ids = {str(r["location_id"]) for r in existing_rows}
        existing_pairs = {
            (
                str(canonical_state_name(r["state"]) or r["state"] or "").strip().lower(),
                str(canonical_district_name(r["district"]) or r["district"] or "").strip().lower(),
            )
            for r in existing_rows
            if r["location_type"] in ("WEATHER_STATION", "CITY_TOWN", "COASTAL_POINT", "DISTRICT")
            and r["state"]
            and r["district"]
        }

        newly_registered: list[str] = []
        already_registered: list[str] = []

        for item in extracted["catalog"]:
            pair = (item["state"].lower(), item["district"].lower())
            if item["location_id"] in existing_ids or pair in existing_pairs:
                already_registered.append(item["location_id"])
                continue
            if max_new is not None and len(newly_registered) >= max_new:
                continue

            cur = conn.execute(
                """
                INSERT OR IGNORE INTO location_registry (
                    location_id, location_type, canonical_name, state, district,
                    parent_location_id, latitude, longitude, geographic_precision,
                    source_provider, is_verified_boundary, notes, created_at
                ) VALUES (?, 'DISTRICT', ?, ?, ?, 'LOC-IN', ?, ?, 'DISTRICT_CENTROID', ?, 1, ?, ?)
                """,
                (
                    item["location_id"],
                    f"{item['district']} District Centroid, {item['state']}",
                    item["state"],
                    item["district"],
                    item["latitude"],
                    item["longitude"],
                    f"GeoBoundaries {extracted['adm2_id'] or 'IND-ADM2'}",
                    f"Validated ADM2 centroid ({item['geo_verification_status']})",
                    now_iso,
                ),
            )
            if cur.rowcount == 1:
                newly_registered.append(item["location_id"])
                existing_ids.add(item["location_id"])
                existing_pairs.add(pair)
            else:
                already_registered.append(item["location_id"])

        total_weather = conn.execute(
            "SELECT COUNT(*) FROM location_registry "
            "WHERE location_type IN ('WEATHER_STATION', 'CITY_TOWN', 'COASTAL_POINT', 'DISTRICT') "
            "AND latitude IS NOT NULL AND longitude IS NOT NULL"
        ).fetchone()[0]

    return {
        "adm2_id": extracted["adm2_id"],
        "adm2_source": extracted["adm2_source"],
        "raw_adm2_count": extracted["raw_adm2_count"],
        "validated_adm2_count": extracted["validated_count"],
        "rejected_adm2_count": extracted["rejected_count"],
        "already_registered_count": len(already_registered),
        "newly_registered_count": len(newly_registered),
        "total_weather_locations": int(total_weather),
    }


def backfill_adm2_districts_batch(
    repo: Any,
    lookback_days: int = 14,
    provider_lag_days: int = 2,
    max_locations_per_run: int = 25,
    inter_location_sleep_seconds: float = 0.15,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Bounded, resumable historical weather archival batch with explicit per-location status tracking."""
    all_locs = repo.list_weather_archival_locations()
    latest_dates = repo.get_latest_weather_dates("SRC-OPENMETEO-WEATHER")
    today_ist = datetime.now(IST).date()
    end_date = today_ist - timedelta(days=provider_lag_days)

    due_locs: list[dict[str, Any]] = []
    up_to_date_locs: list[str] = []
    for loc in all_locs:
        last_str = latest_dates.get(loc["location_id"])
        if last_str and date.fromisoformat(last_str) >= end_date:
            up_to_date_locs.append(loc["location_id"])
        else:
            due_locs.append(loc)

    target_batch = due_locs[: max(1, int(max_locations_per_run))]
    pending_after_batch = max(0, len(due_locs) - len(target_batch))

    if not target_batch:
        return {
            "status": "UP_TO_DATE",
            "total_registered_locations": len(all_locs),
            "already_up_to_date_count": len(up_to_date_locs),
            "targeted_count": 0,
            "succeeded_locations": [],
            "failed_locations": [],
            "pending_count": 0,
            "inserted": 0,
            "duplicates": 0,
        }

    adapter = OpenMeteoHistoricalWeatherAdapter(
        provider_lag_days=provider_lag_days,
        initial_lookback_days=lookback_days,
        backoff_base_seconds=0.5,
        sleep_fn=sleep_fn,
    )
    adapter.bind_repository(repo)

    succeeded_locations: list[str] = []
    failed_locations: list[dict[str, str]] = []
    total_inserted = 0
    total_duplicates = 0
    date_min: str | None = None
    date_max: str | None = None

    started_at = datetime.now(IST).isoformat(timespec="seconds")
    for idx, loc in enumerate(target_batch):
        loc_id = loc["location_id"]
        adapter._resolve_target_locations = lambda l=loc: [l]  # type: ignore[method-assign]
        res = adapter.fetch_events([])
        if res.status == "FAILED":
            failed_locations.append({"location_id": loc_id, "error": res.error_message or "Unknown error"})
            continue

        wobs = res.weather_observations or []
        for w in wobs:
            d = w["observed_date"]
            if date_min is None or d < date_min:
                date_min = d
            if date_max is None or d > date_max:
                date_max = d

        run_id = f"RUN-ADM2-{uuid.uuid4().hex[:10].upper()}"
        counts = repo.persist_ingestion_result(
            run_id=run_id,
            started_at=started_at,
            finished_at=datetime.now(IST).isoformat(timespec="seconds"),
            result=res,
            attempts=1,
            duration_ms=None,
            trigger_mode="MANUAL",
        )
        total_inserted += counts["inserted"]
        total_duplicates += counts["duplicates"]
        succeeded_locations.append(loc_id)
        if inter_location_sleep_seconds > 0 and idx + 1 < len(target_batch):
            sleep_fn(inter_location_sleep_seconds)

    overall_status = (
        "FAILED"
        if len(failed_locations) == len(target_batch)
        else ("DEGRADED" if failed_locations else "CONNECTED")
    )
    return {
        "status": overall_status,
        "total_registered_locations": len(all_locs),
        "already_up_to_date_count": len(up_to_date_locs),
        "targeted_count": len(target_batch),
        "succeeded_count": len(succeeded_locations),
        "succeeded_locations": succeeded_locations,
        "failed_count": len(failed_locations),
        "failed_locations": failed_locations,
        "pending_count": pending_after_batch + len(failed_locations),
        "inserted": total_inserted,
        "duplicates": total_duplicates,
        "date_start": date_min,
        "date_end": date_max,
    }


def repair_yamnampet_observation_completeness(
    repo: Any,
    start_date: str = "2026-11-10",
    end_date: str = "2026-11-28",
    location_id: str = "yamnampet-tg",
) -> dict[str, Any]:
    """Retrieve genuine Open-Meteo Archive observations + precipitation_sum for Yamnampet (2026-11-10..28).

    - Inserts missing prior dates (2026-11-10..2026-11-14) via INSERT OR IGNORE.
    - Backfills ONLY precipitation_sum and precipitation_unit='mm' on existing rows where NULL,
      preserving all existing temperature/humidity/wind/radiation values unchanged.
    """
    with repo.ops._connect() as conn:
        loc_row = conn.execute(
            "SELECT * FROM location_registry WHERE location_id = ?",
            (location_id,),
        ).fetchone()
    if loc_row is None:
        raise ValueError(f"Location '{location_id}' not found in location_registry.")
    loc = dict(loc_row)

    adapter = OpenMeteoHistoricalWeatherAdapter(backoff_base_seconds=0.5)
    adapter.bind_repository(repo)
    start_d = date.fromisoformat(start_date)
    end_d = date.fromisoformat(end_date)
    payload = adapter._fetch_location_payload(float(loc["latitude"]), float(loc["longitude"]), start_d, end_d)
    today_ist = datetime.now(IST).date()
    retrieved_at = datetime.now(IST).isoformat(timespec="seconds")

    parsed_rows, rejected = adapter._parse_and_validate_location_rows(
        loc, payload, today_ist=today_ist, retrieved_at=retrieved_at
    )
    valid_with_precip = [r for r in parsed_rows if r.get("precipitation_sum") is not None]
    if not valid_with_precip:
        raise ValueError("No valid observations with precipitation_sum returned by Open-Meteo Archive.")

    inserted_new = 0
    precip_repaired = 0
    skipped_complete = 0
    now_iso = datetime.now(IST).isoformat(timespec="seconds")

    with repo.ops._connect() as conn:
        for r in valid_with_precip:
            cur_ins = conn.execute(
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
                    r["weather_obs_id"],
                    r["source_id"],
                    r["location_id"],
                    r["location_name"],
                    r.get("state"),
                    r.get("district"),
                    float(r["latitude"]),
                    float(r["longitude"]),
                    r["observed_date"],
                    r["timezone"],
                    float(r["temperature_2m_max"]),
                    float(r["temperature_2m_min"]),
                    float(r["temperature_2m_mean"]),
                    float(r["relative_humidity_2m_mean"]),
                    float(r["wind_speed_10m_max"]),
                    float(r["shortwave_radiation_sum"]),
                    float(r["precipitation_sum"]),
                    r["temperature_unit"],
                    r["humidity_unit"],
                    r["wind_speed_unit"],
                    r["radiation_unit"],
                    r["precipitation_unit"],
                    r["data_classification"],
                    r["quality_status"],
                    r["provider_name"],
                    r["api_endpoint"],
                    int(r["is_forecast"]),
                    r["retrieved_at"],
                    now_iso,
                ),
            )
            if cur_ins.rowcount == 1:
                inserted_new += 1
            else:
                cur_upd = conn.execute(
                    """
                    UPDATE historical_weather_observations
                    SET precipitation_sum = ?, precipitation_unit = 'mm'
                    WHERE source_id = ? AND location_id = ? AND observed_date = ?
                      AND precipitation_sum IS NULL
                    """,
                    (float(r["precipitation_sum"]), r["source_id"], r["location_id"], r["observed_date"]),
                )
                if cur_upd.rowcount == 1:
                    precip_repaired += 1
                else:
                    skipped_complete += 1

    return {
        "location_id": location_id,
        "requested_range": f"{start_date}..{end_date}",
        "parsed_valid_days": len(valid_with_precip),
        "rejected_days": rejected,
        "inserted_new_days": inserted_new,
        "precip_repaired_existing_days": precip_repaired,
        "already_complete_days": skipped_complete,
    }


