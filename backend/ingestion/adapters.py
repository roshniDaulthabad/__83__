"""External hazard data source adapters (verified public APIs + honest credentialed placeholders)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import os
from typing import Any
import xml.etree.ElementTree as ET

import requests

from .geo import parse_cap_polygon_centroid, resolve_coordinates_to_india
from .models import (
    AdapterResult,
    NormalizedHazardEvent,
    classify_cap_hazard,
    normalize_cap_severity,
)
from .nasa_firms import NASAFirmsAdapter
from .weather_archival import OpenMeteoHistoricalWeatherAdapter

USER_AGENT = "AAROH-Disaster-Hub/2.0 (academic-decision-support)"
CAP_NS = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}


def _iso_from_ms(ms_val: int | float | None) -> str | None:
    if ms_val is None:
        return None
    dt = datetime.fromtimestamp(float(ms_val) / 1000.0, tz=timezone(timedelta(hours=5, minutes=30)))
    return dt.isoformat(timespec="seconds")


def _iso_from_rfc2822(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw.strip())
        return dt.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(timespec="seconds")
    except Exception:
        return raw.strip()


def _match_state_only(text: str, region_lookup: list[dict[str, Any]]) -> tuple[str | None, float | None, float | None]:
    """Fallback state-only match from geographic_regions (never guesses district from text)."""
    lower = (text or "").lower()
    for reg in region_lookup:
        if reg.get("level") == "STATE" and reg.get("state") and reg["state"].lower() in lower:
            return reg["state"], reg.get("latitude"), reg.get("longitude")
    return None, None, None


class NDMASachetAdapter:
    """Ingests official India CAP 1.2 alerts from NDMA SACHET RSS + XML + Polygon endpoints."""

    source_id = "SRC-NDMA-SACHET"
    rss_url = "https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml"

    def __init__(self, max_items: int = 12, timeout: int = 15, fetch_polygons: bool = True) -> None:
        self.max_items = max_items
        self.timeout = timeout
        self.fetch_polygons = fetch_polygons
        self._last_etag: str | None = None

    def fetch_events(self, region_lookup: list[dict[str, Any]]) -> AdapterResult:
        headers = {"User-Agent": USER_AGENT}
        if self._last_etag:
            headers["If-None-Match"] = self._last_etag

        try:
            resp = requests.get(self.rss_url, headers=headers, timeout=self.timeout)
            if resp.status_code == 304:
                return AdapterResult(source_id=self.source_id, status="CONNECTED", events=[])
            resp.raise_for_status()
            if resp.headers.get("ETag"):
                self._last_etag = resp.headers["ETag"]

            root = ET.fromstring(resp.text)
            items = root.findall("./channel/item")[: self.max_items]
        except (requests.RequestException, ET.ParseError) as exc:
            return AdapterResult(
                source_id=self.source_id,
                status="FAILED",
                events=[],
                error_message=f"NDMA SACHET RSS retrieval failed: {exc}",
            )

        events: list[NormalizedHazardEvent] = []
        detail_errors = 0
        latest_ts: str | None = None

        for item in items:
            guid = (item.findtext("guid") or "").strip()
            link = (item.findtext("link") or "").strip()
            rss_title = (item.findtext("title") or "NDMA SACHET Alert").strip()
            author = (item.findtext("author") or "NDMA SACHET").strip()
            pub_iso = _iso_from_rfc2822(item.findtext("pubDate"))
            if not guid or not link:
                continue

            cap_data = self._fetch_cap_detail(link)
            if cap_data is None:
                detail_errors += 1
                state, lat, lon = _match_state_only(f"{rss_title} {author}", region_lookup)
                geo_ver = "STATE_TEXT_ONLY" if state else "COORDINATES_MISSING"
                geo_prec = "STATE_LEVEL_DATA" if state else "UNATTRIBUTED"
                events.append(
                    NormalizedHazardEvent(
                        source_id=self.source_id,
                        source_name="NDMA SACHET CAP Alert Feed",
                        issuing_authority=author,
                        source_event_id=guid,
                        hazard_type=classify_cap_hazard(rss_title, rss_title),
                        title=rss_title[:160],
                        description=rss_title,
                        severity="Moderate",
                        original_severity="Unspecified (RSS summary)",
                        source_url=link,
                        published_at=pub_iso,
                        valid_from=pub_iso,
                        valid_until=None,
                        latitude=lat,
                        longitude=lon,
                        state=state,
                        district=None,
                        location_description=f"{state} (STATE-LEVEL DATA)" if state else "India (Unattributed NDMA CAP)",
                        data_classification="LIVE",
                        verification_status="OFFICIAL_SOURCE",
                        raw_reference=link,
                        geo_verification_status=geo_ver,
                        source_confidence="HIGH",
                        raw_payload_excerpt=json.dumps({"guid": guid, "title": rss_title[:120], "author": author}),
                        geographic_precision=geo_prec,
                    )
                )
                continue

            area_desc = cap_data["area_desc"] or ""
            hazard = classify_cap_hazard(cap_data["event"], cap_data["headline"])
            poly_lat, poly_lon = (None, None)
            if self.fetch_polygons and cap_data.get("polygon_url"):
                poly_lat, poly_lon = self._fetch_polygon_centroid(cap_data["polygon_url"])

            if poly_lat is not None and poly_lon is not None:
                geo = resolve_coordinates_to_india(poly_lat, poly_lon, hazard_type=hazard)
                lat, lon = geo["latitude"], geo["longitude"]
                state = geo["state"]
                district = geo["district"]
                geo_ver = geo["geo_verification_status"]
                geo_prec = "DISTRICT" if district else ("STATE_LEVEL_DATA" if state else "COORDINATE_POINT")
                if not state:
                    fallback_state, _, _ = _match_state_only(f"{area_desc} {cap_data['sender']}", region_lookup)
                    state = fallback_state
                    if state:
                        geo_prec = "STATE_LEVEL_DATA"
            else:
                state, lat, lon = _match_state_only(
                    f"{area_desc} {cap_data['sender']} {cap_data['headline']}",
                    region_lookup,
                )
                district = None
                geo_ver = "STATE_TEXT_ONLY" if state else "COORDINATES_MISSING"
                geo_prec = "STATE_LEVEL_DATA" if state else "UNATTRIBUTED"

            ev_ts = cap_data["sent"] or pub_iso
            if ev_ts and (latest_ts is None or ev_ts > latest_ts):
                latest_ts = ev_ts

            excerpt = json.dumps({
                "identifier": cap_data["identifier"],
                "sender": cap_data["sender"],
                "event": cap_data["event"],
                "severity": cap_data["severity"],
                "areaDesc": area_desc[:180],
                "expires": cap_data["expires"],
            })

            events.append(
                NormalizedHazardEvent(
                    source_id=self.source_id,
                    source_name="NDMA SACHET CAP Alert Feed",
                    issuing_authority=cap_data["sender"] or author,
                    source_event_id=cap_data["identifier"] or guid,
                    hazard_type=hazard,
                    title=(cap_data["event"] or rss_title)[:160],
                    description=cap_data["headline"] or cap_data["description"] or rss_title,
                    severity=normalize_cap_severity(cap_data["severity"]),
                    original_severity=cap_data["severity"] or "Moderate",
                    source_url=link,
                    published_at=ev_ts,
                    valid_from=cap_data["effective"] or cap_data["onset"] or ev_ts,
                    valid_until=cap_data["expires"],
                    latitude=lat,
                    longitude=lon,
                    state=state,
                    district=district,
                    location_description=area_desc or district or (f"{state} (STATE-LEVEL DATA)" if state else "India"),
                    data_classification="LIVE",
                    verification_status="OFFICIAL_SOURCE",
                    raw_reference=link,
                    geo_verification_status=geo_ver,
                    source_confidence="HIGH",
                    raw_payload_excerpt=excerpt[:600],
                    geographic_precision=geo_prec,
                )
            )

        status = "DEGRADED" if detail_errors > 0 and detail_errors >= max(1, len(items) // 2) else "CONNECTED"
        err_msg = f"{detail_errors} CAP detail fetches fell back to RSS summary." if detail_errors else None
        return AdapterResult(
            source_id=self.source_id,
            status=status,
            events=events,
            error_message=err_msg,
            latest_event_at=latest_ts,
        )

    def _fetch_polygon_centroid(self, polygon_url: str) -> tuple[float | None, float | None]:
        try:
            r = requests.get(polygon_url, headers={"User-Agent": USER_AGENT}, timeout=min(self.timeout, 10))
            r.raise_for_status()
            return parse_cap_polygon_centroid(r.text)
        except requests.RequestException:
            return None, None

    def _fetch_cap_detail(self, cap_url: str) -> dict[str, str | None] | None:
        try:
            r = requests.get(cap_url, headers={"User-Agent": USER_AGENT}, timeout=self.timeout)
            r.raise_for_status()
            root = ET.fromstring(r.text)
            infos = root.findall("cap:info", CAP_NS)
            chosen = None
            for info in infos:
                lang = (info.findtext("cap:language", default="", namespaces=CAP_NS) or "").lower()
                if lang.startswith("en"):
                    chosen = info
                    break
            if chosen is None and infos:
                chosen = infos[0]
            if chosen is None:
                return None

            polygon_url = None
            for param in chosen.findall("cap:parameter", CAP_NS):
                vname = (param.findtext("cap:valueName", default="", namespaces=CAP_NS) or "").strip()
                if "polygon" in vname.lower():
                    polygon_url = (param.findtext("cap:value", default="", namespaces=CAP_NS) or "").strip() or None
                    break

            return {
                "identifier": (root.findtext("cap:identifier", default="", namespaces=CAP_NS) or "").strip(),
                "sender": (root.findtext("cap:sender", default="", namespaces=CAP_NS) or "").strip(),
                "sent": (root.findtext("cap:sent", default="", namespaces=CAP_NS) or "").strip() or None,
                "event": (chosen.findtext("cap:event", default="", namespaces=CAP_NS) or "").strip(),
                "severity": (chosen.findtext("cap:severity", default="", namespaces=CAP_NS) or "").strip(),
                "effective": (chosen.findtext("cap:effective", default="", namespaces=CAP_NS) or "").strip() or None,
                "onset": (chosen.findtext("cap:onset", default="", namespaces=CAP_NS) or "").strip() or None,
                "expires": (chosen.findtext("cap:expires", default="", namespaces=CAP_NS) or "").strip() or None,
                "headline": (chosen.findtext("cap:headline", default="", namespaces=CAP_NS) or "").strip(),
                "description": (chosen.findtext("cap:description", default="", namespaces=CAP_NS) or "").strip(),
                "area_desc": (chosen.findtext("cap:area/cap:areaDesc", default="", namespaces=CAP_NS) or "").strip(),
                "polygon_url": polygon_url,
            }
        except (requests.RequestException, ET.ParseError):
            return None


class USGSEarthquakeAdapter:
    """Ingests seismic events near/within India from USGS FDSN GeoJSON API with boundary validation."""

    source_id = "SRC-USGS-EQ"
    url = "https://earthquake.usgs.gov/fdsnws/event/1/query"

    def __init__(self, timeout: int = 15) -> None:
        self.timeout = timeout

    def fetch_events(self, region_lookup: list[dict[str, Any]]) -> AdapterResult:
        params = {
            "format": "geojson",
            "minlatitude": 6.0,
            "maxlatitude": 38.0,
            "minlongitude": 68.0,
            "maxlongitude": 98.0,
            "minmagnitude": 2.5,
            "limit": 25,
        }
        try:
            resp = requests.get(
                self.url,
                params=params,
                headers={"User-Agent": USER_AGENT},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            return AdapterResult(
                source_id=self.source_id,
                status="FAILED",
                events=[],
                error_message=f"USGS FDSN API failed: {exc}",
            )

        events: list[NormalizedHazardEvent] = []
        latest_ts: str | None = None
        for feat in payload.get("features", []):
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates") or []
            if len(coords) < 2:
                continue
            raw_lon, raw_lat = coords[0], coords[1]
            depth = float(coords[2]) if len(coords) >= 3 and coords[2] is not None else None
            mag = float(props.get("mag") or 0.0)
            place = str(props.get("place") or "India Region")
            ev_id = str(feat.get("id") or props.get("code") or "")
            if not ev_id:
                continue

            if mag >= 6.0:
                sev = "Critical"
            elif mag >= 5.0:
                sev = "High"
            elif mag >= 4.0:
                sev = "Moderate"
            else:
                sev = "Low"

            pub_iso = _iso_from_ms(props.get("time"))
            if pub_iso and (latest_ts is None or pub_iso > latest_ts):
                latest_ts = pub_iso

            hazard = "Tsunami" if int(props.get("tsunami") or 0) == 1 else "Earthquake"
            geo = resolve_coordinates_to_india(raw_lat, raw_lon, hazard_type=hazard)
            depth_txt = f" Depth: {depth:.1f} km." if depth is not None else ""
            excerpt = json.dumps({
                "id": ev_id,
                "mag": mag,
                "place": place,
                "time_ms": props.get("time"),
                "depth_km": depth,
                "status": props.get("status"),
            })

            events.append(
                NormalizedHazardEvent(
                    source_id=self.source_id,
                    source_name="USGS FDSN Earthquake GeoJSON API",
                    issuing_authority="U.S. Geological Survey (USGS)",
                    source_event_id=ev_id,
                    hazard_type=hazard,
                    title=f"M {mag:.1f} Earthquake — {place}"[:160],
                    description=f"Seismic event magnitude {mag:.1f} near {place}.{depth_txt} Status: {props.get('status', 'reviewed')}.",
                    severity=sev,
                    original_severity=f"M {mag:.1f}",
                    source_url=str(props.get("url") or self.url),
                    published_at=pub_iso,
                    valid_from=pub_iso,
                    valid_until=None,
                    latitude=geo["latitude"],
                    longitude=geo["longitude"],
                    state=geo["state"],
                    district=geo["district"],
                    location_description=place,
                    data_classification="LIVE",
                    verification_status="OPEN_AUTHORITATIVE",
                    raw_reference=str(props.get("detail") or props.get("url") or ev_id),
                    geo_verification_status=geo["geo_verification_status"],
                    source_confidence="HIGH",
                    raw_payload_excerpt=excerpt[:600],
                )
            )

        return AdapterResult(
            source_id=self.source_id,
            status="CONNECTED",
            events=events,
            latest_event_at=latest_ts,
        )


class GDACSIndiaAdapter:
    """Ingests India-filtered disaster events from UN/EC GDACS GeoJSON API."""

    source_id = "SRC-GDACS-IND"
    url = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"

    _TYPE_MAP = {
        "TC": "Cyclone",
        "FL": "Flood",
        "EQ": "Earthquake",
        "WF": "Forest Fire",
        "DR": "Drought",
        "TS": "Tsunami",
    }

    def __init__(self, timeout: int = 15) -> None:
        self.timeout = timeout

    def fetch_events(self, region_lookup: list[dict[str, Any]]) -> AdapterResult:
        try:
            resp = requests.get(
                self.url,
                params={"alertlevel": "Green;Orange;Red", "country": "IND"},
                headers={"User-Agent": USER_AGENT},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            return AdapterResult(
                source_id=self.source_id,
                status="FAILED",
                events=[],
                error_message=f"GDACS API failed: {exc}",
            )

        events: list[NormalizedHazardEvent] = []
        latest_ts: str | None = None
        for feat in payload.get("features", []):
            props = feat.get("properties") or {}
            country = str(props.get("country") or "")
            iso3 = str(props.get("iso3") or "")
            if "India" not in country and "IND" not in iso3:
                continue

            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates") or []
            raw_lon = coords[0] if len(coords) >= 2 else None
            raw_lat = coords[1] if len(coords) >= 2 else None

            ev_type = str(props.get("eventtype") or "")
            hazard = self._TYPE_MAP.get(ev_type, "Severe Storm")
            alert_level = str(props.get("alertlevel") or "Green")
            sev_map = {"Red": "Critical", "Orange": "High", "Green": "Moderate"}
            sev = sev_map.get(alert_level, "Low")

            ev_id = f"{ev_type}-{props.get('eventid')}"
            title = str(props.get("name") or props.get("eventname") or f"GDACS {hazard} in India")
            desc = str(props.get("htmldescription") or props.get("description") or title)
            from_dt = str(props.get("fromdate") or "") or None
            to_dt = str(props.get("todate") or "") or None
            if from_dt and (latest_ts is None or from_dt > latest_ts):
                latest_ts = from_dt

            urls = props.get("url") if isinstance(props.get("url"), dict) else {}
            report_url = str(urls.get("report") or "https://www.gdacs.org/")
            geo = resolve_coordinates_to_india(raw_lat, raw_lon, hazard_type=hazard)
            state = geo["state"]
            geo_ver = geo["geo_verification_status"]
            if not state and geo_ver == "COORDINATES_MISSING":
                state, fallback_lat, fallback_lon = _match_state_only(f"{title} {desc}", region_lookup)
                if fallback_lat is not None:
                    geo["latitude"] = fallback_lat
                    geo["longitude"] = fallback_lon
                    geo_ver = "UNVERIFIED_CENTROID"

            excerpt = json.dumps({
                "eventid": props.get("eventid"),
                "eventtype": ev_type,
                "alertlevel": alert_level,
                "country": country,
                "fromdate": from_dt,
                "todate": to_dt,
            })

            events.append(
                NormalizedHazardEvent(
                    source_id=self.source_id,
                    source_name="GDACS Global Disaster Alerts (India Filtered)",
                    issuing_authority="UN OCHA / EC GDACS",
                    source_event_id=ev_id,
                    hazard_type=hazard,
                    title=title[:160],
                    description=desc[:800],
                    severity=sev,
                    original_severity=alert_level,
                    source_url=report_url,
                    published_at=from_dt,
                    valid_from=from_dt,
                    valid_until=to_dt,
                    latitude=geo["latitude"],
                    longitude=geo["longitude"],
                    state=state,
                    district=geo["district"],
                    location_description=geo["district"] or state or country or "India",
                    data_classification="LIVE",
                    verification_status="OPEN_AUTHORITATIVE",
                    raw_reference=report_url,
                    geo_verification_status=geo_ver,
                    source_confidence="HIGH",
                    raw_payload_excerpt=excerpt[:600],
                )
            )

        return AdapterResult(
            source_id=self.source_id,
            status="CONNECTED",
            events=events[:25],
            latest_event_at=latest_ts,
        )


class OpenMeteoFloodAdapter:
    """Monitors GloFAS river discharge at Indian basin points via Open-Meteo Flood API."""

    source_id = "SRC-OM-FLOOD"
    url = "https://flood-api.open-meteo.com/v1/flood"

    BASIN_POINTS = (
        ("patna-br", "Ganga (Patna)", "Bihar", "Patna", 25.60, 85.14, 15000.0),
        ("guwahati-as", "Brahmaputra (Guwahati)", "Assam", "Kamrup Metropolitan", 26.19, 91.74, 25000.0),
        ("godavari-polavaram-ap", "Godavari (Polavaram/Rajahmundry)", "Andhra Pradesh", "East Godavari", 17.00, 81.78, 12000.0),
        ("krishna-vijayawada-ap", "Krishna (Vijayawada)", "Andhra Pradesh", "NTR", 16.51, 80.62, 8000.0),
        ("godavari-eturnagaram-tg", "Godavari Basin (Eturnagaram, Mulugu)", "Telangana", "Mulugu", 18.3380, 80.4360, 8000.0),
        ("musi-hyderabad-tg", "Musi Sub-Basin (Hyderabad)", "Telangana", "Hyderabad", 17.3753, 78.4744, 1500.0),
    )

    def __init__(self, timeout: int = 15) -> None:
        self.timeout = timeout

    def fetch_events(self, region_lookup: list[dict[str, Any]]) -> AdapterResult:
        events: list[NormalizedHazardEvent] = []
        observations: list[dict[str, Any]] = []
        latest_ts: str | None = None
        failures = 0

        for loc_id, label, state_name, dist_name, lat, lon, threshold in self.BASIN_POINTS:
            try:
                resp = requests.get(
                    self.url,
                    params={
                        "latitude": lat,
                        "longitude": lon,
                        "daily": "river_discharge",
                        "forecast_days": 3,
                    },
                    headers={"User-Agent": USER_AGENT},
                    timeout=self.timeout,
                )
                resp.raise_for_status()
                payload = resp.json()
                if not isinstance(payload, dict):
                    raise ValueError("Malformed GloFAS response: expected JSON object.")
                daily = payload.get("daily")
                if not isinstance(daily, dict):
                    raise ValueError("Malformed GloFAS response: missing 'daily' object.")
                times = daily.get("time") or []
                values = [v for v in (daily.get("river_discharge") or []) if v is not None]
                if not times or not values:
                    continue
                current_val = float(values[0])
                peak_val = max(float(v) for v in values)
                latest_ts = str(times[0])
                geo = resolve_coordinates_to_india(lat, lon, hazard_type="Flood")
                resolved_state = geo["state"] or state_name
                resolved_dist = geo["district"] or dist_name

                observations.append({
                    "observation_id": f"OBS-FLOOD-{loc_id}-{times[0]}",
                    "hazard_type": "Flood",
                    "observation_type": "RIVER_DISCHARGE",
                    "canonical_location_id": loc_id,
                    "source_location_name": label,
                    "state": resolved_state,
                    "district": resolved_dist,
                    "latitude": lat,
                    "longitude": lon,
                    "geographic_precision": "BASIN_NODE",
                    "metric_name": "Modeled River Discharge (3-Day Peak / Day 0)",
                    "metric_value": round(current_val, 2),
                    "metric_text": f"Current: {current_val:.2f} m3/s | 3-Day Peak: {peak_val:.2f} m3/s (Screening threshold: {threshold:.0f} m3/s)",
                    "unit": "m3/s",
                    "observed_at": str(times[0]),
                    "valid_from": str(times[0]),
                    "valid_until": str(times[-1]),
                    "data_classification": "LIVE",
                    "quality_status": "MODEL_SCREENING",
                    "methodology_note": "Open-Meteo Copernicus GloFAS 0.05-deg runoff screening model; NOT a physical CWC stage gauge reading.",
                })

                if peak_val >= threshold:
                    sev = "High" if peak_val >= threshold * 1.5 else "Moderate"
                    events.append(
                        NormalizedHazardEvent(
                            source_id=self.source_id,
                            source_name="Open-Meteo GloFAS River Discharge Monitor",
                            issuing_authority="Open-Meteo / Copernicus GloFAS (Advisory Model)",
                            source_event_id=f"GLOFAS-{resolved_state or label}-{times[0]}",
                            hazard_type="Flood",
                            title=f"Elevated River Discharge Model Advisory: {label}",
                            description=(
                                f"GloFAS modeled 3-day peak river discharge {peak_val:.1f} m3/s "
                                f"exceeds screening threshold {threshold:.0f} m3/s. Verify against CWC bulletins."
                            ),
                            severity=sev,
                            original_severity=f"{peak_val:.1f} m3/s",
                            source_url=self.url,
                            published_at=str(times[0]),
                            valid_from=str(times[0]),
                            valid_until=str(times[-1]),
                            latitude=geo["latitude"],
                            longitude=geo["longitude"],
                            state=resolved_state,
                            district=resolved_dist,
                            location_description=label,
                            data_classification="LIVE",
                            verification_status="UNVERIFIED",
                            raw_reference=self.url,
                            geo_verification_status=geo["geo_verification_status"],
                            source_confidence="LOW",
                            raw_payload_excerpt=json.dumps({"basin": label, "peak_m3s": peak_val, "threshold": threshold}),
                            geographic_precision="BASIN_NODE",
                        )
                    )
            except (requests.RequestException, ValueError):
                failures += 1

        if failures == len(self.BASIN_POINTS):
            return AdapterResult(
                source_id=self.source_id,
                status="FAILED",
                events=[],
                error_message="All Open-Meteo Flood basin queries failed.",
            )
        status = "DEGRADED" if failures > 0 else "CONNECTED"
        return AdapterResult(
            source_id=self.source_id,
            status=status,
            events=events,
            error_message=f"{failures} basin queries failed." if failures else None,
            latest_event_at=latest_ts,
            observations=observations,
        )


class NASAEonetIndiaAdapter:
    """Ingests open NASA EONET v3 natural events filtered strictly via India boundary polygons."""

    source_id = "SRC-NASA-EONET"
    url = "https://eonet.gsfc.nasa.gov/api/v3/events/geojson"

    _CAT_MAP = {
        "wildfires": "Forest Fire",
        "severeStorms": "Severe Storm",
        "floods": "Flood",
        "landslides": "Landslide",
        "drought": "Drought",
    }

    def __init__(self, timeout: int = 15) -> None:
        self.timeout = timeout

    def fetch_events(self, region_lookup: list[dict[str, Any]]) -> AdapterResult:
        params = {
            "status": "open",
            "bbox": "68,38,98,6",
            "limit": 40,
        }
        try:
            resp = requests.get(
                self.url,
                params=params,
                headers={"User-Agent": USER_AGENT},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            return AdapterResult(
                source_id=self.source_id,
                status="FAILED",
                events=[],
                error_message=f"NASA EONET v3 retrieval failed: {exc}",
            )

        events: list[NormalizedHazardEvent] = []
        latest_ts: str | None = None
        for feat in payload.get("features", []):
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            gtype = geom.get("type")
            coords = geom.get("coordinates") or []
            raw_lat, raw_lon = None, None
            if gtype == "Point" and len(coords) >= 2:
                raw_lon, raw_lat = coords[0], coords[1]
            elif gtype == "Polygon" and coords and coords[0]:
                ring = coords[0]
                if ring:
                    raw_lon = sum(p[0] for p in ring) / len(ring)
                    raw_lat = sum(p[1] for p in ring) / len(ring)

            cats = props.get("categories") or []
            cat_id = str(cats[0].get("id")) if cats else "severeStorms"
            if cat_id not in self._CAT_MAP:
                continue
            hazard = self._CAT_MAP[cat_id]
            geo = resolve_coordinates_to_india(raw_lat, raw_lon, hazard_type=hazard)

            ev_id = str(props.get("id") or "")
            title = str(props.get("title") or f"NASA EONET {hazard}")
            ev_date = str(props.get("date") or "") or None
            if ev_date and (latest_ts is None or ev_date > latest_ts):
                latest_ts = ev_date

            # Only admit events verified inside India or Indian territorial offshore buffer; skip pure foreign interior events
            if not geo["inside_india"]:
                continue

            mag_val = props.get("magnitudeValue")
            mag_unit = props.get("magnitudeUnit") or ""
            orig_sev = f"{mag_val} {mag_unit}".strip() if mag_val is not None else "Open Natural Event"

            events.append(
                NormalizedHazardEvent(
                    source_id=self.source_id,
                    source_name="NASA EONET Open Natural Events Feed (India BBox)",
                    issuing_authority="NASA Earth Observatory (EONET v3)",
                    source_event_id=ev_id,
                    hazard_type=hazard,
                    title=title[:160],
                    description=str(props.get("description") or f"{title} (NASA EONET open satellite/event feed)."),
                    severity="Moderate",
                    original_severity=orig_sev,
                    source_url=str(props.get("link") or self.url),
                    published_at=ev_date,
                    valid_from=ev_date,
                    valid_until=None,
                    latitude=geo["latitude"],
                    longitude=geo["longitude"],
                    state=geo["state"],
                    district=geo["district"],
                    location_description=geo["district"] or geo["state"] or title,
                    data_classification="LIVE",
                    verification_status="OPEN_AUTHORITATIVE",
                    raw_reference=str(props.get("link") or ev_id),
                    geo_verification_status=geo["geo_verification_status"],
                    source_confidence="MEDIUM",
                    raw_payload_excerpt=json.dumps({
                        "id": ev_id,
                        "category": cat_id,
                        "date": ev_date,
                        "mag": orig_sev,
                    })[:600],
                )
            )

        return AdapterResult(
            source_id=self.source_id,
            status="CONNECTED",
            events=events[:25],
            latest_event_at=latest_ts,
        )


class CredentialedStubAdapter:
    """Honest adapter placeholder for official/NASA sources requiring registration/keys."""

    def __init__(self, source_id: str, required_env_vars: tuple[str, ...], requirement_note: str) -> None:
        self.source_id = source_id
        self.required_env_vars = required_env_vars
        self.requirement_note = requirement_note

    def fetch_events(self, region_lookup: list[dict[str, Any]]) -> AdapterResult:
        missing = [k for k in self.required_env_vars if not os.getenv(k, "").strip()]
        if missing:
            return AdapterResult(
                source_id=self.source_id,
                status="NOT_CONFIGURED",
                events=[],
                error_message=(
                    f"Missing required credentials ({', '.join(missing)}). {self.requirement_note}"
                ),
            )
        return AdapterResult(
            source_id=self.source_id,
            status="NOT_CONFIGURED",
            events=[],
            error_message=f"Credentials detected; live endpoint mapping awaits agency onboarding. {self.requirement_note}",
        )


def build_default_adapters() -> list[Any]:
    """Return all configured live adapters and honest credential-gated adapters."""
    return [
        NDMASachetAdapter(),
        USGSEarthquakeAdapter(),
        GDACSIndiaAdapter(),
        OpenMeteoFloodAdapter(),
        NASAEonetIndiaAdapter(),
        OpenMeteoHistoricalWeatherAdapter(),
        CredentialedStubAdapter(
            "SRC-IMD-API",
            ("AAROH_IMD_API_KEY", "AAROH_IMD_JWT_TOKEN"),
            "Requires IMD API Portal registration and static IP whitelisting (api.imd.gov.in).",
        ),
        NASAFirmsAdapter(),
        CredentialedStubAdapter(
            "SRC-CWC-WRIS",
            ("AAROH_CWC_API_TOKEN",),
            "Requires CWC/NWIC institutional onboarding; CWC CAP warnings arrive via NDMA SACHET.",
        ),
        CredentialedStubAdapter(
            "SRC-INCOIS-ITEWC",
            ("AAROH_INCOIS_FEED_URL",),
            "Direct portal relies on VPN-DMS/email/SMS alerts; INCOIS CAP bulletins arrive via NDMA SACHET.",
        ),
        CredentialedStubAdapter(
            "SRC-NCS-SEISMO",
            ("AAROH_NCS_API_KEY",),
            "NCS has no open public REST API; USGS FDSN + NDMA SACHET provide open seismic coverage.",
        ),
        CredentialedStubAdapter(
            "SRC-FSI-FIRE",
            ("AAROH_FSI_FEED_TOKEN",),
            "FSI alerts are restricted to forest nodal officers; open wildfire screening via NASA EONET.",
        ),
    ]
