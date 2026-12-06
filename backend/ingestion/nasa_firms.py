"""NASA FIRMS active-fire / thermal-anomaly ingestion adapter."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import json
import logging
import os
import time
from typing import Any, Callable

import requests

from .geo import resolve_coordinates_to_india, validate_coordinates
from .models import AdapterResult, NormalizedHazardEvent

logger = logging.getLogger("aaroh.nasa_firms")

IST = timezone(timedelta(hours=5, minutes=30))
USER_AGENT = "KAVACH-Disaster-Hub/2.0 (nasa-firms-active-fire)"
NASA_FIRMS_BASE_URL = "https://firms.modaps.eosdis.nasa.gov/api/area/csv"
NASA_FIRMS_PUBLIC_DOCS_URL = "https://firms.modaps.eosdis.nasa.gov/api/"
INDIA_BBOX = "68,6,98,38"


def _normalize_firms_timestamp(acq_date: str | None, acq_time: str | None) -> str | None:
    """Convert NASA FIRMS UTC acq_date (YYYY-MM-DD) + acq_time (HHMM) to IST (+05:30) ISO-8601."""
    d_str = str(acq_date or "").strip()
    t_raw = str(acq_time or "").strip()
    if not d_str or not t_raw or not t_raw.isdigit():
        return None
    t_pad = t_raw.zfill(4)
    if len(t_pad) != 4:
        return None
    try:
        dt_utc = datetime.strptime(f"{d_str} {t_pad}", "%Y-%m-%d %H%M").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return dt_utc.astimezone(IST).isoformat(timespec="seconds")


def _map_firms_confidence(raw_conf: str | None) -> tuple[str, str, str]:
    """Preserve original confidence label while mapping internal source_confidence and severity."""
    val = str(raw_conf or "").strip()
    low = val.lower()
    if low in ("h", "high"):
        return val, "HIGH", "Moderate"
    if low in ("n", "nominal"):
        return val, "MEDIUM", "Moderate"
    if low in ("l", "low"):
        return val, "LOW", "Low"
    try:
        num = float(val)
        if num >= 80.0:
            return val, "HIGH", "Moderate"
        if num >= 40.0:
            return val, "MEDIUM", "Moderate"
        return val, "LOW", "Low"
    except ValueError:
        return val or "unspecified", "LOW", "Low"


class NASAFirmsAdapter:
    """Ingests active-fire / thermal-anomaly detections over India from NASA FIRMS CSV API."""

    source_id = "SRC-NASA-FIRMS"

    def __init__(
        self,
        datasets: tuple[str, ...] = ("VIIRS_SNPP_NRT",),
        area_bbox: str = INDIA_BBOX,
        day_range: int = 1,
        timeout: int = 20,
        max_retries: int = 2,
        backoff_base_seconds: float = 0.5,
        sleep_fn: Callable[[float], None] = time.sleep,
        map_key: str | None = None,
    ) -> None:
        self.datasets = tuple(datasets)
        self.area_bbox = area_bbox
        self.day_range = max(1, min(int(day_range), 10))
        self.timeout = int(timeout)
        self.max_retries = max(0, int(max_retries))
        self.backoff_base_seconds = max(0.0, float(backoff_base_seconds))
        self.sleep_fn = sleep_fn
        self._explicit_map_key = map_key

    def _get_map_key(self) -> str:
        if self._explicit_map_key is not None:
            return self._explicit_map_key.strip()
        return os.getenv("AAROH_NASA_FIRMS_MAP_KEY", "").strip()

    @staticmethod
    def _sanitize_error(exc: Exception, map_key: str) -> str:
        msg = str(exc)
        if map_key:
            msg = msg.replace(map_key, "<MAP_KEY>")
        return msg

    def _fetch_dataset_csv(self, map_key: str, dataset: str) -> str:
        url = f"{NASA_FIRMS_BASE_URL}/{map_key}/{dataset}/{self.area_bbox}/{self.day_range}"
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = requests.get(
                    url,
                    headers={"User-Agent": USER_AGENT},
                    timeout=self.timeout,
                )
                if resp.status_code in (401, 403):
                    raise PermissionError(
                        f"NASA FIRMS API rejected credentials for {dataset} (HTTP {resp.status_code}). Verify AAROH_NASA_FIRMS_MAP_KEY."
                    )
                if resp.status_code == 429:
                    retry_after = resp.headers.get("Retry-After")
                    delay = float(retry_after) if (retry_after and retry_after.isdigit()) else (
                        self.backoff_base_seconds * (2 ** attempt)
                    )
                    last_exc = requests.HTTPError(f"HTTP 429 rate limited for {dataset}")
                    if attempt < self.max_retries and delay > 0:
                        self.sleep_fn(min(16.0, delay))
                    continue
                resp.raise_for_status()
                text = resp.text or ""
                stripped = text.strip()
                lower = stripped.lower()
                if stripped and lower.startswith("invalid map_key"):
                    raise PermissionError(
                        f"NASA FIRMS API rejected invalid MAP_KEY for {dataset}. Verify AAROH_NASA_FIRMS_MAP_KEY."
                    )
                if stripped and (
                    lower.startswith("exceeds transaction")
                    or ("latitude" not in lower and "error" in lower)
                ):
                    raise ValueError(f"NASA FIRMS API rejected request for {dataset}: {stripped[:120]}")
                return text
            except PermissionError as exc:
                raise ValueError(self._sanitize_error(exc, map_key)) from exc
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt < self.max_retries and self.backoff_base_seconds > 0:
                    delay = min(16.0, self.backoff_base_seconds * (2 ** attempt))
                    self.sleep_fn(delay)
        assert last_exc is not None
        raise ValueError(self._sanitize_error(last_exc, map_key))

    def fetch_events(self, region_lookup: list[dict[str, Any]]) -> AdapterResult:
        map_key = self._get_map_key()
        if not map_key:
            return AdapterResult(
                source_id=self.source_id,
                status="NOT_CONFIGURED",
                events=[],
                error_message="Missing required credentials (AAROH_NASA_FIRMS_MAP_KEY). Requires free NASA FIRMS MAP_KEY.",
            )

        events: list[NormalizedHazardEvent] = []
        seen_event_ids: set[str] = set()
        alerted_district_days: set[tuple[str, str, str]] = set()
        failed_datasets: list[str] = []
        latest_ts: str | None = None

        for dataset in self.datasets:
            try:
                csv_text = self._fetch_dataset_csv(map_key, dataset)
            except Exception as exc:
                logger.warning("NASA FIRMS fetch failed for %s: %s", dataset, exc)
                failed_datasets.append(f"{dataset}: {exc}")
                continue

            if not csv_text.strip():
                continue

            reader = csv.DictReader(io.StringIO(csv_text))
            fieldnames = {str(c).strip().lower() for c in (reader.fieldnames or [])}
            required_cols = {"latitude", "longitude", "acq_date", "acq_time"}
            if not required_cols.issubset(fieldnames):
                failed_datasets.append(
                    f"{dataset}: Malformed CSV response (missing required columns: {', '.join(sorted(required_cols - fieldnames))})"
                )
                continue
            for row in reader:
                lat, lon, ok = validate_coordinates(row.get("latitude"), row.get("longitude"))
                if not ok or lat is None or lon is None:
                    continue

                geo = resolve_coordinates_to_india(lat, lon, hazard_type="Forest Fire")
                if not geo["inside_india"]:
                    continue

                acq_date = str(row.get("acq_date") or "").strip()
                acq_time_raw = str(row.get("acq_time") or "").strip()
                pub_iso = _normalize_firms_timestamp(acq_date, acq_time_raw)
                if pub_iso is None:
                    continue

                satellite = str(row.get("satellite") or dataset).strip()
                instrument = str(row.get("instrument") or ("VIIRS" if "VIIRS" in dataset else "MODIS")).strip()
                raw_conf, src_conf, sev = _map_firms_confidence(row.get("confidence"))
                frp = str(row.get("frp") or "").strip()
                bright = str(row.get("bright_ti4") or row.get("brightness") or "").strip()
                daynight = str(row.get("daynight") or "").strip()
                version = str(row.get("version") or "").strip()

                acq_time_pad = acq_time_raw.zfill(4)
                ev_id = f"FIRMS-{dataset}-{satellite}-{acq_date}-{acq_time_pad}-{lat:.4f}-{lon:.4f}"
                if ev_id in seen_event_ids:
                    continue
                seen_event_ids.add(ev_id)

                if latest_ts is None or pub_iso > latest_ts:
                    latest_ts = pub_iso

                state = geo["state"]
                district = geo["district"]
                geo_prec = "DISTRICT" if district else ("STATE_LEVEL_DATA" if state else "COORDINATE_POINT")
                loc_desc = district or state or f"India ({lat:.3f}, {lon:.3f})"

                # Emit at most 1 alert per (state, district, acq_date) to avoid pixel-level alert spam
                alert_bucket = (state or "India", district or "Unattributed", acq_date)
                should_emit_alert = alert_bucket not in alerted_district_days
                if should_emit_alert:
                    alerted_district_days.add(alert_bucket)

                orig_sev = f"Confidence: {raw_conf}" + (f" | FRP: {frp} MW" if frp else "")
                excerpt = json.dumps({
                    "dataset": dataset,
                    "satellite": satellite,
                    "instrument": instrument,
                    "confidence": raw_conf,
                    "acq_date": acq_date,
                    "acq_time_utc": acq_time_pad,
                    "bright": bright or None,
                    "frp": frp or None,
                    "daynight": daynight or None,
                    "version": version or None,
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                })

                events.append(
                    NormalizedHazardEvent(
                        source_id=self.source_id,
                        source_name="NASA FIRMS Active Fire API (VIIRS SNPP India)",
                        issuing_authority="NASA EOSDIS FIRMS",
                        source_event_id=ev_id,
                        hazard_type="Forest Fire",
                        title=f"Unverified Satellite Active-Fire Detection — {loc_desc}"[:160],
                        description=(
                            f"Satellite thermal anomaly detected by {satellite}/{instrument} "
                            f"(provider confidence: {raw_conf}"
                            + (f", FRP: {frp} MW" if frp else "")
                            + "). Satellite detections are unverified screening signals and are NOT "
                            "confirmed forest fires without ground or FSI beat verification."
                        ),
                        severity=sev,
                        original_severity=orig_sev,
                        source_url=NASA_FIRMS_PUBLIC_DOCS_URL,
                        published_at=pub_iso,
                        valid_from=pub_iso,
                        valid_until=None,
                        latitude=lat,
                        longitude=lon,
                        state=state,
                        district=district,
                        location_description=loc_desc,
                        data_classification="LIVE",
                        verification_status="UNVERIFIED",
                        raw_reference=f"{NASA_FIRMS_BASE_URL}/<MAP_KEY>/{dataset}/{self.area_bbox}/{self.day_range}",
                        geo_verification_status=geo["geo_verification_status"],
                        source_confidence=src_conf,
                        raw_payload_excerpt=excerpt[:600],
                        geographic_precision=geo_prec,
                        emit_alert=should_emit_alert,
                    )
                )

        if len(failed_datasets) == len(self.datasets):
            return AdapterResult(
                source_id=self.source_id,
                status="FAILED",
                events=[],
                error_message=f"All NASA FIRMS datasets failed: {'; '.join(failed_datasets)}",
            )

        status = "DEGRADED" if failed_datasets else "CONNECTED"
        return AdapterResult(
            source_id=self.source_id,
            status=status,
            events=events,
            latest_event_at=latest_ts,
            error_message="; ".join(failed_datasets) if failed_datasets else None,
        )
