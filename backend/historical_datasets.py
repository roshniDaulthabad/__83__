"""Common validation, versioning, and Heatwave pilot export for KAVACH 9-hazard historical datasets."""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
import math
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

try:
    from .inference_utils import DAILY_FEATURES, EXPECTED_FEATURE_NAMES
    from .ingestion.geo import resolve_coordinates_to_india, validate_coordinates
except ImportError:
    from inference_utils import DAILY_FEATURES, EXPECTED_FEATURE_NAMES
    from ingestion.geo import resolve_coordinates_to_india, validate_coordinates

IST = ZoneInfo("Asia/Kolkata")
SCHEMA_VERSION = 1

# Per-hazard physical measurement specs: (unit, min_bound, max_bound, required_in_set)
HAZARD_MEASUREMENT_SPECS: dict[str, dict[str, dict[str, Any]]] = {
    "Heatwave": {
        "temperature_2m_max": {"unit": "°C", "min": -50.0, "max": 60.0, "required": True},
        "temperature_2m_min": {"unit": "°C", "min": -50.0, "max": 60.0, "required": True},
        "temperature_2m_mean": {"unit": "°C", "min": -50.0, "max": 60.0, "required": True},
        "relative_humidity_2m_mean": {"unit": "%", "min": 0.0, "max": 100.0, "required": True},
        "wind_speed_10m_max": {"unit": "km/h", "min": 0.0, "max": 400.0, "required": True},
        "shortwave_radiation_sum": {"unit": "MJ/m²", "min": 0.0, "max": 50.0, "required": True},
    },
    "Flood": {
        "river_discharge_m3s": {"unit": "m3/s", "min": 0.0, "max": 500000.0, "required": True},
        "river_stage_m": {"unit": "m", "min": -10.0, "max": 100.0, "required": False},
        "precip_24h_mm": {"unit": "mm", "min": 0.0, "max": 2000.0, "required": False},
    },
    "Cyclone": {
        "max_sustained_wind_kmh": {"unit": "km/h", "min": 0.0, "max": 400.0, "required": True},
        "min_central_pressure_hpa": {"unit": "hPa", "min": 850.0, "max": 1050.0, "required": False},
    },
    "Earthquake": {
        "magnitude": {"unit": "Mw", "min": 0.0, "max": 10.0, "required": True},
        "depth_km": {"unit": "km", "min": 0.0, "max": 800.0, "required": False},
    },
    "Landslide": {
        "rainfall_24h_mm": {"unit": "mm", "min": 0.0, "max": 2000.0, "required": False},
        "susceptibility_index": {"unit": "index", "min": 0.0, "max": 1.0, "required": False},
    },
    "Drought": {
        "spi_value": {"unit": "index", "min": -5.0, "max": 5.0, "required": False},
        "rainfall_deficit_pct": {"unit": "%", "min": -100.0, "max": 500.0, "required": False},
    },
    "Forest Fire": {
        "brightness_k": {"unit": "K", "min": 200.0, "max": 600.0, "required": True},
        "frp_mw": {"unit": "MW", "min": 0.0, "max": 50000.0, "required": True},
    },
    "Severe Storm": {
        "wind_gust_kmh": {"unit": "km/h", "min": 0.0, "max": 400.0, "required": True},
        "precip_mm": {"unit": "mm", "min": 0.0, "max": 2000.0, "required": False},
    },
    "Tsunami": {
        "max_wave_height_m": {"unit": "m", "min": 0.0, "max": 100.0, "required": False},
        "earthquake_magnitude": {"unit": "Mw", "min": 0.0, "max": 10.0, "required": False},
    },
}

VALID_QUALITY_STATUSES = ("VERIFIED", "PROVISIONAL", "UNVERIFIED_SCREENING")


def _is_finite_num(val: Any) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        return math.isfinite(float(val))
    except (TypeError, ValueError):
        return False


def normalize_ist_timestamp(raw_ts: str | None) -> tuple[str, str]:
    """Normalize ISO timestamp or YYYY-MM-DD date to IST (+05:30) ISO-8601 and observed_date."""
    if not raw_ts or not str(raw_ts).strip():
        raise ValueError("Missing observation timestamp.")
    text = str(raw_ts).strip()
    if len(text) == 10:
        d = date.fromisoformat(text)
        dt = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=IST)
        return dt.isoformat(timespec="seconds"), d.isoformat()

    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    else:
        dt = dt.astimezone(IST)
    return dt.isoformat(timespec="seconds"), dt.date().isoformat()


def validate_hazard_measurements(hazard_type: str, measurements: Any) -> dict[str, Any]:
    """Validate hazard-specific physical measurements, units, and bounds (no interpolation)."""
    if hazard_type not in HAZARD_MEASUREMENT_SPECS:
        raise ValueError(f"Unsupported hazard_type '{hazard_type}'.")
    if not isinstance(measurements, dict) or not measurements:
        raise ValueError(f"Missing measurements dict for {hazard_type}.")

    spec = HAZARD_MEASUREMENT_SPECS[hazard_type]
    cleaned: dict[str, Any] = {}
    present_count = 0

    for field_name, rules in spec.items():
        if field_name not in measurements or measurements[field_name] is None:
            if rules["required"]:
                raise ValueError(f"Missing required measurement '{field_name}' for {hazard_type}.")
            continue
        raw_val = measurements[field_name]
        if not _is_finite_num(raw_val):
            raise ValueError(f"Invalid non-finite measurement '{field_name}' for {hazard_type}.")
        val = float(raw_val)
        if not (rules["min"] <= val <= rules["max"]):
            raise ValueError(
                f"Measurement '{field_name}'={val} outside physical bounds [{rules['min']}, {rules['max']}]."
            )
        cleaned[field_name] = round(val, 4)
        cleaned[f"{field_name}_unit"] = rules["unit"]
        present_count += 1

    if present_count == 0:
        raise ValueError(f"No valid physical measurements provided for {hazard_type}.")

    if hazard_type == "Heatwave" and cleaned["temperature_2m_min"] > cleaned["temperature_2m_max"]:
        raise ValueError("Physical inconsistency: temperature_2m_min > temperature_2m_max.")

    return cleaned


def validate_and_normalize_historical_record(
    raw: dict[str, Any],
    today_ist: date | None = None,
) -> dict[str, Any]:
    """Validate and normalize a historical hazard record across all 9 hazards."""
    if int(raw.get("is_forecast", 0)) != 0:
        raise ValueError("Forecast records cannot be archived as historical observations (is_forecast must be 0).")

    hazard_type = str(raw.get("hazard_type") or "").strip()
    if hazard_type not in HAZARD_MEASUREMENT_SPECS:
        raise ValueError(f"Invalid hazard_type '{hazard_type}'.")

    source_id = str(raw.get("source_id") or "").strip()
    source_record_id = str(raw.get("source_record_id") or "").strip()
    if not source_id or not source_record_id:
        raise ValueError("Missing source_id or source_record_id provenance.")

    lat, lon, ok = validate_coordinates(raw.get("latitude"), raw.get("longitude"))
    if not ok or lat is None or lon is None:
        raise ValueError("Invalid or missing coordinates.")

    geo = resolve_coordinates_to_india(lat, lon, hazard_type=hazard_type)
    if not geo["inside_india"]:
        raise ValueError(f"Coordinates ({lat}, {lon}) outside India boundary ({geo['geo_verification_status']}).")

    obs_iso, obs_date_str = normalize_ist_timestamp(raw.get("observed_at"))
    cur_date = today_ist if today_ist is not None else datetime.now(IST).date()
    if date.fromisoformat(obs_date_str) > cur_date:
        raise ValueError(f"Future observation date '{obs_date_str}' rejected as historical record.")

    quality_status = str(raw.get("quality_status") or "VERIFIED").strip()
    if quality_status not in VALID_QUALITY_STATUSES:
        raise ValueError(f"Invalid quality_status '{quality_status}'.")

    cleaned_measurements = validate_hazard_measurements(hazard_type, raw.get("measurements"))
    attrs = raw.get("attributes") if isinstance(raw.get("attributes"), dict) else {}

    dedup_raw = f"{hazard_type}|{source_id}|{source_record_id}"
    dedup_key = hashlib.sha256(dedup_raw.encode("utf-8")).hexdigest()[:32]

    return {
        "record_id": f"HREC-{dedup_key[:16].upper()}",
        "hazard_type": hazard_type,
        "source_id": source_id,
        "source_record_id": source_record_id,
        "location_id": raw.get("location_id"),
        "state": raw.get("state") or geo["state"],
        "district": raw.get("district") or geo["district"],
        "latitude": lat,
        "longitude": lon,
        "geo_verification_status": geo["geo_verification_status"],
        "observed_at": obs_iso,
        "observed_date": obs_date_str,
        "timezone": "Asia/Kolkata",
        "data_classification": "HISTORICAL",
        "quality_status": quality_status,
        "is_forecast": 0,
        "measurements": cleaned_measurements,
        "attributes": attrs,
        "measurements_json": json.dumps(cleaned_measurements, sort_keys=True),
        "attributes_json": json.dumps(attrs, sort_keys=True),
        "dedup_key": dedup_key,
        "retrieved_at": str(raw.get("retrieved_at") or datetime.now(IST).isoformat(timespec="seconds")),
    }


def build_heatwave_ml_features_from_rows(
    weather_rows: list[dict[str, Any]],
) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """Convert archived historical_weather_observations into the 30-feature RF contract + target.

    Strictly checks contiguous daily dates and non-null values without interpolation.
    Read-only in memory; does not modify CSVs or existing ML models.
    """
    if len(weather_rows) < 6:
        raise ValueError("At least 6 contiguous daily weather rows are required to build 5-day ML windows.")

    df = pd.DataFrame(weather_rows).copy()
    df["observed_date"] = pd.to_datetime(df["observed_date"]).dt.date
    df = df.sort_values("observed_date").drop_duplicates(subset=["observed_date"]).reset_index(drop=True)

    required_cols = set(DAILY_FEATURES) | {"observed_date"}
    missing = required_cols - set(df.columns)
    if missing:
        raise ValueError(f"Weather archive rows missing required columns: {sorted(missing)}")

    feature_rows: list[dict[str, float]] = []
    targets: list[float] = []
    target_dates: list[str] = []

    for idx in range(5, len(df)):
        window = df.iloc[idx - 5 : idx]
        target_row = df.iloc[idx]
        # Verify strictly contiguous daily sequence (no missing days across window -> target)
        expected_span = (target_row["observed_date"] - window.iloc[0]["observed_date"]).days
        if expected_span != 5:
            continue

        row_dict: dict[str, float] = {}
        invalid = False
        for day_i in range(5):
            src_row = window.iloc[day_i]
            for feat in DAILY_FEATURES:
                val = src_row[feat]
                if not _is_finite_num(val):
                    invalid = True
                    break
                row_dict[f"day_{day_i + 1}_{feat}"] = float(val)
            if invalid:
                break

        if invalid or not _is_finite_num(target_row["temperature_2m_max"]):
            continue

        feature_rows.append(row_dict)
        targets.append(float(target_row["temperature_2m_max"]))
        target_dates.append(target_row["observed_date"].isoformat())

    if not feature_rows:
        raise ValueError("No contiguous 6-day sequences found in archived weather rows.")

    X = pd.DataFrame(feature_rows, columns=EXPECTED_FEATURE_NAMES)
    y = pd.Series(targets, name="target_temperature")
    dates_s = pd.Series(target_dates, name="target_date")
    return X, y, dates_s
