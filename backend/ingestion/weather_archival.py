"""Automated historical daily weather archival adapter using Open-Meteo Archive API."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
import math
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests

from .geo import resolve_coordinates_to_india, validate_coordinates
from .models import AdapterResult

logger = logging.getLogger("aaroh.weather_archival")

IST = ZoneInfo("Asia/Kolkata")
USER_AGENT = "KAVACH-Disaster-Hub/2.0 (historical-weather-archival)"
OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

DAILY_VARIABLES: tuple[str, ...] = (
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "relative_humidity_2m_mean",
    "wind_speed_10m_max",
    "shortwave_radiation_sum",
    "precipitation_sum",
)
REQUIRED_CORE_VARIABLES: tuple[str, ...] = DAILY_VARIABLES[:6]


def _is_finite_number(val: Any) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        return math.isfinite(float(val))
    except (TypeError, ValueError):
        return False


def validate_openmeteo_units(daily_units: dict[str, Any]) -> dict[str, str]:
    """Validate and normalize Open-Meteo Historical Weather API units."""
    tmax_u = str(daily_units.get("temperature_2m_max") or "°C").strip()
    tmin_u = str(daily_units.get("temperature_2m_min") or "°C").strip()
    tmean_u = str(daily_units.get("temperature_2m_mean") or "°C").strip()
    rh_u = str(daily_units.get("relative_humidity_2m_mean") or "%").strip()
    wind_u = str(daily_units.get("wind_speed_10m_max") or "km/h").strip()
    rad_u = str(daily_units.get("shortwave_radiation_sum") or "MJ/m²").strip()

    for name, unit in (
        ("temperature_2m_max", tmax_u),
        ("temperature_2m_min", tmin_u),
        ("temperature_2m_mean", tmean_u),
    ):
        if unit not in ("°C", "C"):
            raise ValueError(f"Unexpected {name} unit '{unit}'; expected '°C'.")
    if rh_u != "%":
        raise ValueError(f"Unexpected relative_humidity_2m_mean unit '{rh_u}'; expected '%'.")
    if wind_u not in ("km/h", "kmh"):
        raise ValueError(f"Unexpected wind_speed_10m_max unit '{wind_u}'; expected 'km/h'.")
    if rad_u != "MJ/m²":
        raise ValueError(f"Unexpected shortwave_radiation_sum unit '{rad_u}'; expected 'MJ/m²'.")
    precip_u = str(daily_units.get("precipitation_sum") or "mm").strip()
    if precip_u != "mm":
        raise ValueError(f"Unexpected precipitation_sum unit '{precip_u}'; expected 'mm'.")

    return {
        "temperature_unit": "°C",
        "humidity_unit": "%",
        "wind_speed_unit": "km/h",
        "radiation_unit": "MJ/m²",
        "precipitation_unit": "mm",
    }


class OpenMeteoHistoricalWeatherAdapter:
    """Collects completed daily historical weather observations from Open-Meteo ERA5 Archive."""

    source_id = "SRC-OPENMETEO-WEATHER"
    archive_url = OPEN_METEO_ARCHIVE_URL

    def __init__(
        self,
        timeout: int = 20,
        provider_lag_days: int = 2,
        initial_lookback_days: int = 14,
        max_location_retries: int = 2,
        backoff_base_seconds: float = 0.5,
        sleep_fn: Callable[[float], None] = time.sleep,
        today_fn: Callable[[], date] | None = None,
    ) -> None:
        self.timeout = int(timeout)
        self.provider_lag_days = max(1, int(provider_lag_days))
        self.initial_lookback_days = max(1, int(initial_lookback_days))
        self.max_location_retries = max(0, int(max_location_retries))
        self.backoff_base_seconds = max(0.0, float(backoff_base_seconds))
        self.sleep_fn = sleep_fn
        self._today_fn = today_fn
        self._repo: Any = None

    def bind_repository(self, repo: Any) -> None:
        """Attach PlatformRepository for location lookup and incremental date resume."""
        self._repo = repo

    def _current_ist_date(self) -> date:
        if self._today_fn is not None:
            return self._today_fn()
        return datetime.now(IST).date()

    def _resolve_target_locations(self) -> list[dict[str, Any]]:
        if self._repo is not None and hasattr(self._repo, "list_weather_archival_locations"):
            return self._repo.list_weather_archival_locations()
        return []

    def _get_latest_dates(self) -> dict[str, str]:
        if self._repo is not None and hasattr(self._repo, "get_latest_weather_dates"):
            return self._repo.get_latest_weather_dates(self.source_id)
        return {}

    def _fetch_location_payload(
        self,
        lat: float,
        lon: float,
        start_date: date,
        end_date: date,
    ) -> dict[str, Any]:
        params = {
            "latitude": lat,
            "longitude": lon,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "daily": ",".join(DAILY_VARIABLES),
            "timezone": "Asia/Kolkata",
            "temperature_unit": "celsius",
            "wind_speed_unit": "kmh",
        }
        last_exc: Exception | None = None
        for attempt in range(self.max_location_retries + 1):
            try:
                resp = requests.get(
                    self.archive_url,
                    params=params,
                    headers={"User-Agent": USER_AGENT},
                    timeout=self.timeout,
                )
                resp.raise_for_status()
                payload = resp.json()
                if not isinstance(payload, dict) or "daily" not in payload:
                    raise ValueError("Open-Meteo Archive response missing 'daily' object.")
                return payload
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt < self.max_location_retries and self.backoff_base_seconds > 0:
                    delay = min(8.0, self.backoff_base_seconds * (2 ** attempt))
                    self.sleep_fn(delay)
        assert last_exc is not None
        raise last_exc

    def _parse_and_validate_location_rows(
        self,
        loc: dict[str, Any],
        payload: dict[str, Any],
        today_ist: date,
        retrieved_at: str,
    ) -> tuple[list[dict[str, Any]], int]:
        daily = payload.get("daily") or {}
        times = daily.get("time") or []
        if not isinstance(times, list):
            raise ValueError("Open-Meteo Archive 'daily.time' is not a list.")

        units = validate_openmeteo_units(payload.get("daily_units") or {})
        series = {var: daily.get(var) or [] for var in DAILY_VARIABLES}

        valid_records: list[dict[str, Any]] = []
        rejected_count = 0
        seen_dates: set[str] = set()

        for idx, raw_date in enumerate(times):
            try:
                obs_date_str = str(raw_date).strip()
                obs_date = date.fromisoformat(obs_date_str)
            except (TypeError, ValueError):
                rejected_count += 1
                continue

            # Never archive today or future forecast dates as historical observations
            if obs_date >= today_ist:
                rejected_count += 1
                continue
            if obs_date_str in seen_dates:
                rejected_count += 1
                continue

            vals: dict[str, float] = {}
            missing_or_bad = False
            for var in REQUIRED_CORE_VARIABLES:
                col_list = series[var]
                raw_v = col_list[idx] if idx < len(col_list) else None
                if not _is_finite_number(raw_v):
                    missing_or_bad = True
                    break
                vals[var] = float(raw_v)

            if missing_or_bad:
                rejected_count += 1
                continue

            precip_val: float | None = None
            if "precipitation_sum" in daily:
                raw_p = series["precipitation_sum"][idx] if idx < len(series["precipitation_sum"]) else None
                if not _is_finite_number(raw_p):
                    rejected_count += 1
                    continue
                pf = float(raw_p)
                if not (0.0 <= pf <= 2000.0):
                    rejected_count += 1
                    continue
                precip_val = round(pf, 3)

            tmax = vals["temperature_2m_max"]
            tmin = vals["temperature_2m_min"]
            tmean = vals["temperature_2m_mean"]
            rh = vals["relative_humidity_2m_mean"]
            wind = vals["wind_speed_10m_max"]
            rad = vals["shortwave_radiation_sum"]

            # Physical consistency & meteorological range checks (no interpolation)
            if not (-50.0 <= tmin <= 60.0 and -50.0 <= tmax <= 60.0 and -50.0 <= tmean <= 60.0):
                rejected_count += 1
                continue
            if tmin > tmax:
                rejected_count += 1
                continue
            if not (0.0 <= rh <= 100.0):
                rejected_count += 1
                continue
            if not (0.0 <= wind <= 400.0):
                rejected_count += 1
                continue
            if not (0.0 <= rad <= 50.0):
                rejected_count += 1
                continue

            seen_dates.add(obs_date_str)
            valid_records.append({
                "weather_obs_id": f"WOBS-{self.source_id}-{loc['location_id']}-{obs_date_str}",
                "source_id": self.source_id,
                "location_id": loc["location_id"],
                "location_name": loc.get("canonical_name") or loc.get("name") or loc["location_id"],
                "state": loc.get("state"),
                "district": loc.get("district"),
                "latitude": float(loc["latitude"]),
                "longitude": float(loc["longitude"]),
                "observed_date": obs_date_str,
                "timezone": "Asia/Kolkata",
                "temperature_2m_max": round(tmax, 2),
                "temperature_2m_min": round(tmin, 2),
                "temperature_2m_mean": round(tmean, 2),
                "relative_humidity_2m_mean": round(rh, 2),
                "wind_speed_10m_max": round(wind, 2),
                "shortwave_radiation_sum": round(rad, 3),
                "precipitation_sum": precip_val,
                **units,
                "data_classification": "HISTORICAL",
                "quality_status": "VERIFIED",
                "provider_name": "Open-Meteo Historical Weather API (ERA5)",
                "api_endpoint": self.archive_url,
                "is_forecast": 0,
                "retrieved_at": retrieved_at,
            })

        return valid_records, rejected_count

    def fetch_events(self, region_lookup: list[dict[str, Any]]) -> AdapterResult:
        """Fetch incremental completed daily weather observations across registered Indian locations."""
        locations = self._resolve_target_locations()
        if not locations:
            return AdapterResult(
                source_id=self.source_id,
                status="CONNECTED",
                events=[],
                weather_observations=[],
                error_message="No registered weather archival locations configured.",
            )

        today_ist = self._current_ist_date()
        end_date = today_ist - timedelta(days=self.provider_lag_days)
        latest_dates = self._get_latest_dates()
        retrieved_at = datetime.now(IST).isoformat(timespec="seconds")

        all_rows: list[dict[str, Any]] = []
        failed_locations: list[str] = []
        latest_obs_date: str | None = None
        total_rejected = 0

        for loc in locations:
            loc_id = str(loc.get("location_id") or "")
            lat, lon, ok = validate_coordinates(loc.get("latitude"), loc.get("longitude"))
            if not ok or lat is None or lon is None:
                failed_locations.append(f"{loc_id}: invalid coordinates")
                continue

            geo_check = resolve_coordinates_to_india(lat, lon)
            if not geo_check["inside_india"]:
                failed_locations.append(f"{loc_id}: outside India boundary")
                continue

            last_str = latest_dates.get(loc_id)
            if last_str:
                try:
                    start_date = date.fromisoformat(last_str) + timedelta(days=1)
                except ValueError:
                    start_date = end_date - timedelta(days=self.initial_lookback_days - 1)
            else:
                start_date = end_date - timedelta(days=self.initial_lookback_days - 1)

            if start_date > end_date:
                # Already up to date for this location
                if latest_obs_date is None or (last_str and last_str > latest_obs_date):
                    latest_obs_date = last_str
                continue

            try:
                payload = self._fetch_location_payload(lat, lon, start_date, end_date)
                loc_rows, rejected = self._parse_and_validate_location_rows(
                    loc, payload, today_ist=today_ist, retrieved_at=retrieved_at
                )
                total_rejected += rejected
                all_rows.extend(loc_rows)
                for r in loc_rows:
                    if latest_obs_date is None or r["observed_date"] > latest_obs_date:
                        latest_obs_date = r["observed_date"]
            except Exception as exc:
                logger.warning("Weather archival failed for %s: %s", loc_id, exc)
                failed_locations.append(f"{loc_id}: {exc}")

        if len(failed_locations) == len(locations):
            return AdapterResult(
                source_id=self.source_id,
                status="FAILED",
                events=[],
                weather_observations=[],
                error_message=f"All {len(locations)} weather locations failed: {'; '.join(failed_locations[:3])}",
            )

        status = "DEGRADED" if failed_locations else "CONNECTED"
        notes: list[str] = []
        if failed_locations:
            notes.append(f"{len(failed_locations)}/{len(locations)} locations failed ({'; '.join(failed_locations[:3])})")
        if total_rejected:
            notes.append(f"{total_rejected} incomplete/invalid day rows skipped without interpolation")

        return AdapterResult(
            source_id=self.source_id,
            status=status,
            events=[],
            weather_observations=all_rows,
            latest_event_at=latest_obs_date,
            error_message="; ".join(notes) if notes else None,
        )
