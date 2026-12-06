"""Historical NWP forecast-run archival using Open-Meteo Single Runs API (ECMWF IFS)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests

try:
    from .ingestion.geo import resolve_coordinates_to_india, validate_coordinates
except ImportError:
    from ingestion.geo import resolve_coordinates_to_india, validate_coordinates

IST = ZoneInfo("Asia/Kolkata")
SINGLE_RUNS_API_URL = "https://single-runs-api.open-meteo.com/v1/forecast"
USER_AGENT = "KAVACH-Disaster-Hub/2.0 (nwp-forecast-run-archival)"

DEFAULT_NWP_MODEL = "ecmwf_ifs"
DEFAULT_YAMNAMPET_RUN_CYCLES: tuple[str, ...] = (
    "2026-11-24T00:00",
    "2026-11-24T12:00",
    "2026-11-25T00:00",
)

REQUIRED_NWP_VARIABLES: tuple[str, ...] = (
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "shortwave_radiation",
)

EXPECTED_NWP_UNITS: dict[str, str] = {
    "temperature_2m": "°C",
    "relative_humidity_2m": "%",
    "wind_speed_10m": "km/h",
    "shortwave_radiation": "W/m²",
}

NWP_BOUNDS: dict[str, tuple[float, float]] = {
    "temperature_2m": (-60.0, 60.0),
    "relative_humidity_2m": (0.0, 100.0),
    "wind_speed_10m": (0.0, 400.0),
    "shortwave_radiation": (0.0, 1500.0),
}


def _parse_utc_iso(raw_ts: str | None) -> datetime:
    if not raw_ts or not str(raw_ts).strip():
        raise ValueError("Missing UTC timestamp.")
    text = str(raw_ts).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt


def _is_finite(val: Any) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        return math.isfinite(float(val))
    except (TypeError, ValueError):
        return False


def validate_and_parse_nwp_run(
    payload: dict[str, Any],
    *,
    location_id: str,
    latitude: Any,
    longitude: Any,
    issue_time_utc_raw: str,
    model_id: str = DEFAULT_NWP_MODEL,
    source_id: str = "SRC-OPENMETEO-WEATHER",
    source_endpoint: str = SINGLE_RUNS_API_URL,
    retrieved_at_utc: str | None = None,
) -> dict[str, Any]:
    """Validate an Open-Meteo Single Runs API response and normalize hourly rows with lead_time_hours."""
    if not isinstance(payload, dict):
        raise ValueError("NWP payload must be a JSON object.")
    if payload.get("is_observation") is True or payload.get("data_classification") == "HISTORICAL":
        raise ValueError("Observation data cannot be archived as an NWP forecast run.")

    lat, lon, ok = validate_coordinates(latitude, longitude)
    if not ok or lat is None or lon is None:
        raise ValueError("Invalid coordinates for NWP forecast run.")
    geo = resolve_coordinates_to_india(lat, lon)
    if not geo["inside_india"]:
        raise ValueError(f"Coordinates ({lat}, {lon}) outside India boundary.")

    issue_dt = _parse_utc_iso(issue_time_utc_raw)
    issue_iso = issue_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    model_cycle = f"{issue_dt.hour:02d}Z"

    hourly = payload.get("hourly")
    hourly_units = payload.get("hourly_units")
    if not isinstance(hourly, dict) or not isinstance(hourly_units, dict):
        raise ValueError("NWP response missing 'hourly' or 'hourly_units' object.")

    times = hourly.get("time")
    if not isinstance(times, list) or len(times) == 0:
        raise ValueError("NWP response 'hourly.time' is missing or empty.")

    for var in REQUIRED_NWP_VARIABLES:
        if var not in hourly or not isinstance(hourly[var], list):
            raise ValueError(f"NWP response missing required variable '{var}'.")
        if len(hourly[var]) != len(times):
            raise ValueError(f"Incomplete NWP variable '{var}': length {len(hourly[var])} != {len(times)}.")
        unit = str(hourly_units.get(var) or "").strip()
        if unit != EXPECTED_NWP_UNITS[var]:
            raise ValueError(f"Unexpected unit '{unit}' for '{var}'; expected '{EXPECTED_NWP_UNITS[var]}'.")

    raw_sha256 = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    ret_utc = retrieved_at_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    run_id = f"NWPRUN-{model_id}-{location_id}-{issue_dt.strftime('%Y%m%dT%H%MZ')}"

    records: list[dict[str, Any]] = []
    rejected_steps = 0
    seen_steps: set[tuple[str, str]] = set()

    for idx, raw_valid in enumerate(times):
        try:
            valid_dt = _parse_utc_iso(str(raw_valid))
        except ValueError:
            rejected_steps += 1
            continue

        lead_sec = (valid_dt - issue_dt).total_seconds()
        if lead_sec < 0 or int(lead_sec) % 3600 != 0:
            rejected_steps += 1
            continue
        lead_hours = int(lead_sec // 3600)
        valid_iso = valid_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        step_vals: dict[str, float] = {}
        step_bad = False
        for var in REQUIRED_NWP_VARIABLES:
            raw_v = hourly[var][idx]
            if not _is_finite(raw_v):
                step_bad = True
                break
            fval = float(raw_v)
            lo, hi = NWP_BOUNDS[var]
            if not (lo <= fval <= hi):
                step_bad = True
                break
            step_vals[var] = round(fval, 3)

        if step_bad:
            rejected_steps += 1
            continue

        for var, fval in step_vals.items():
            if (valid_iso, var) in seen_steps:
                rejected_steps += 1
                continue
            seen_steps.add((valid_iso, var))
            row_key = f"{source_id}|{model_id}|{location_id}|{issue_iso}|{valid_iso}|{var}"
            row_id = f"NWP-{hashlib.sha256(row_key.encode('utf-8')).hexdigest()[:16].upper()}"
            records.append({
                "forecast_row_id": row_id,
                "run_id": run_id,
                "source_id": source_id,
                "model_id": model_id,
                "model_cycle": model_cycle,
                "location_id": location_id,
                "latitude": lat,
                "longitude": lon,
                "issue_time_utc": issue_iso,
                "valid_time_utc": valid_iso,
                "lead_time_hours": lead_hours,
                "variable_name": var,
                "value": fval,
                "unit": EXPECTED_NWP_UNITS[var],
                "data_classification": "FORECAST_RUN",
                "source_endpoint": source_endpoint,
                "raw_response_sha256": raw_sha256,
                "retrieved_at_utc": ret_utc,
            })

    if not records:
        raise ValueError("No valid NWP forecast steps remained after validation.")

    return {
        "run_id": run_id,
        "issue_time_utc": issue_iso,
        "model_id": model_id,
        "model_cycle": model_cycle,
        "raw_response_sha256": raw_sha256,
        "accepted_rows": len(records),
        "rejected_steps": rejected_steps,
        "records": records,
    }


def persist_nwp_forecast_run(repo: Any, parsed_run: dict[str, Any]) -> dict[str, int]:
    """Persist validated NWP forecast-run rows idempotently via INSERT OR IGNORE."""
    now_ist = datetime.now(IST).isoformat(timespec="seconds")
    inserted = 0
    duplicates = 0
    with repo.ops._connect() as conn:
        for rec in parsed_run["records"]:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO historical_nwp_forecast_runs (
                    forecast_row_id, run_id, source_id, model_id, model_cycle,
                    location_id, latitude, longitude, issue_time_utc, valid_time_utc,
                    lead_time_hours, variable_name, value, unit, data_classification,
                    source_endpoint, raw_response_sha256, retrieved_at_utc, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["forecast_row_id"],
                    rec["run_id"],
                    rec["source_id"],
                    rec["model_id"],
                    rec["model_cycle"],
                    rec["location_id"],
                    rec["latitude"],
                    rec["longitude"],
                    rec["issue_time_utc"],
                    rec["valid_time_utc"],
                    rec["lead_time_hours"],
                    rec["variable_name"],
                    rec["value"],
                    rec["unit"],
                    rec["data_classification"],
                    rec["source_endpoint"],
                    rec["raw_response_sha256"],
                    rec["retrieved_at_utc"],
                    now_ist,
                ),
            )
            if cur.rowcount == 1:
                inserted += 1
            else:
                duplicates += 1
    return {"inserted": inserted, "duplicates": duplicates}


def fetch_and_archive_nwp_pilot(
    repo: Any,
    location_id: str = "yamnampet-tg",
    run_cycles: tuple[str, ...] = DEFAULT_YAMNAMPET_RUN_CYCLES,
    model_id: str = DEFAULT_NWP_MODEL,
    timeout: int = 20,
    max_retries: int = 2,
    backoff_base_seconds: float = 0.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Fetch and archive bounded historical NWP forecast runs for a single registered location."""
    with repo.ops._connect() as conn:
        loc = conn.execute(
            "SELECT location_id, latitude, longitude FROM location_registry WHERE location_id = ?",
            (location_id,),
        ).fetchone()
    if loc is None:
        raise ValueError(f"Location '{location_id}' not found in location_registry.")

    lat, lon = float(loc["latitude"]), float(loc["longitude"])
    total_accepted = 0
    total_rejected_steps = 0
    total_inserted = 0
    total_duplicates = 0
    run_summaries: list[dict[str, Any]] = []
    failed_runs: list[dict[str, str]] = []

    for idx, run_ts in enumerate(run_cycles):
        last_exc: Exception | None = None
        payload: dict[str, Any] | None = None
        for attempt in range(max_retries + 1):
            try:
                resp = requests.get(
                    SINGLE_RUNS_API_URL,
                    params={
                        "latitude": lat,
                        "longitude": lon,
                        "hourly": ",".join(REQUIRED_NWP_VARIABLES),
                        "models": model_id,
                        "run": run_ts,
                        "timezone": "UTC",
                    },
                    headers={"User-Agent": USER_AGENT},
                    timeout=timeout,
                )
                resp.raise_for_status()
                payload = resp.json()
                break
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt < max_retries and backoff_base_seconds > 0:
                    sleep_fn(min(8.0, backoff_base_seconds * (2 ** attempt)))

        if payload is None:
            failed_runs.append({"run": run_ts, "error": str(last_exc)})
            continue

        try:
            parsed = validate_and_parse_nwp_run(
                payload,
                location_id=location_id,
                latitude=lat,
                longitude=lon,
                issue_time_utc_raw=run_ts,
                model_id=model_id,
            )
            persisted = persist_nwp_forecast_run(repo, parsed)
            total_accepted += parsed["accepted_rows"]
            total_rejected_steps += parsed["rejected_steps"]
            total_inserted += persisted["inserted"]
            total_duplicates += persisted["duplicates"]
            run_summaries.append({
                "run_id": parsed["run_id"],
                "issue_time_utc": parsed["issue_time_utc"],
                "model_cycle": parsed["model_cycle"],
                "accepted_rows": parsed["accepted_rows"],
                "rejected_steps": parsed["rejected_steps"],
                "inserted": persisted["inserted"],
                "duplicates": persisted["duplicates"],
                "raw_response_sha256": parsed["raw_response_sha256"],
            })
        except ValueError as exc:
            failed_runs.append({"run": run_ts, "error": str(exc)})

        if idx + 1 < len(run_cycles):
            sleep_fn(0.2)

    return {
        "location_id": location_id,
        "model_id": model_id,
        "runs_requested": len(run_cycles),
        "runs_succeeded": len(run_summaries),
        "runs_failed": len(failed_runs),
        "total_accepted_rows": total_accepted,
        "total_rejected_steps": total_rejected_steps,
        "total_inserted": total_inserted,
        "total_duplicates": total_duplicates,
        "run_summaries": run_summaries,
        "failed_runs": failed_runs,
    }
