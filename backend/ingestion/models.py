"""Standardized hazard event schema, normalization, and source adapter contract."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any, Protocol

ALL_HAZARD_TYPES = (
    "Heatwave",
    "Flood",
    "Cyclone",
    "Earthquake",
    "Landslide",
    "Drought",
    "Forest Fire",
    "Severe Storm",
    "Tsunami",
)

STANDARD_SEVERITIES = ("Low", "Moderate", "High", "Critical")

DATA_CLASSIFICATIONS = ("LIVE", "HISTORICAL", "DEMO", "UNVERIFIED", "STALE")


@dataclass
class NormalizedHazardEvent:
    source_id: str
    source_name: str
    issuing_authority: str
    source_event_id: str
    hazard_type: str
    title: str
    description: str
    severity: str
    original_severity: str
    source_url: str
    published_at: str | None
    valid_from: str | None
    valid_until: str | None
    latitude: float | None
    longitude: float | None
    state: str | None
    district: str | None
    location_description: str
    data_classification: str
    verification_status: str
    raw_reference: str
    geo_verification_status: str = "UNVERIFIED"
    source_confidence: str = "MEDIUM"
    raw_payload_excerpt: str | None = None
    geographic_precision: str = "COORDINATE_POINT"
    emit_alert: bool = True

    @property
    def dedup_key(self) -> str:
        raw = f"{self.source_id}|{self.source_event_id}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@dataclass
class AdapterResult:
    source_id: str
    status: str  # CONNECTED | NOT_CONFIGURED | DEGRADED | FAILED
    events: list[NormalizedHazardEvent]
    error_message: str | None = None
    latest_event_at: str | None = None
    observations: list[dict[str, Any]] | None = None
    weather_observations: list[dict[str, Any]] | None = None


class SourceAdapter(Protocol):
    source_id: str

    def fetch_events(self, region_lookup: list[dict[str, Any]]) -> AdapterResult: ...


def normalize_cap_severity(cap_severity: str | None) -> str:
    val = (cap_severity or "").strip().lower()
    if val in ("extreme", "red"):
        return "Critical"
    if val in ("severe", "orange"):
        return "High"
    if val in ("moderate", "yellow"):
        return "Moderate"
    return "Low"


def classify_cap_hazard(event_text: str | None, headline: str | None = "") -> str:
    text = f"{event_text or ''} {headline or ''}".lower()
    if "tsunami" in text:
        return "Tsunami"
    if "cyclone" in text or "depression" in text or "squall" in text:
        return "Cyclone"
    if "heat" in text or "warm night" in text or "hot" in text:
        return "Heatwave"
    if "flood" in text or "inundation" in text or "heavy rain" in text or "very heavy" in text:
        return "Flood"
    if "earthquake" in text or "seismic" in text or "tremor" in text:
        return "Earthquake"
    if "landslide" in text or "avalanche" in text or "mudslide" in text:
        return "Landslide"
    if "drought" in text or "dry spell" in text:
        return "Drought"
    if "forest fire" in text or "wildfire" in text or "fire" in text:
        return "Forest Fire"
    return "Severe Storm"


def match_indian_region(
    text: str,
    region_lookup: list[dict[str, Any]],
) -> tuple[str | None, str | None, float | None, float | None]:
    """Match state/district names in text against geographic_regions rows."""
    lower = (text or "").lower()
    matched_district = None
    matched_state = None
    lat = None
    lon = None

    for reg in region_lookup:
        dist = (reg.get("district") or "").strip()
        if dist and dist.lower() in lower:
            matched_district = dist
            matched_state = reg["state"]
            lat = reg["latitude"]
            lon = reg["longitude"]
            return matched_state, matched_district, lat, lon

    for reg in region_lookup:
        if reg["level"] == "STATE" and reg["state"].lower() in lower:
            matched_state = reg["state"]
            lat = reg["latitude"]
            lon = reg["longitude"]
            return matched_state, None, lat, lon

    return matched_state, matched_district, lat, lon
