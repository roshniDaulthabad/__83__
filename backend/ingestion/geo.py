"""Geographic coordinate validation and open-boundary resolution for India."""

from __future__ import annotations

import json
import math
from pathlib import Path
import threading
from typing import Any
import xml.etree.ElementTree as ET

BACKEND_DIR = Path(__file__).resolve().parent.parent
ADM1_PATH = BACKEND_DIR / "data" / "india_boundaries_adm1.json"
ADM2_PATH = BACKEND_DIR / "data" / "india_boundaries_adm2.json"

_BOUNDARY_LOCK = threading.RLock()
_BOUNDARY_CACHE: dict[str, Any] | None = None
_HIERARCHY_CACHE: dict[str, Any] | None = None

_STATE_ALIAS_TO_CANONICAL: dict[str, str] = {
    "jammu and kashmir": "Jammu & Kashmir",
    "jammu & kashmir": "Jammu & Kashmir",
    "andaman and nicobar islands": "Andaman & Nicobar",
    "andaman & nicobar islands": "Andaman & Nicobar",
    "andaman & nicobar": "Andaman & Nicobar",
    "dadra & nagar haveli and daman & diu": "Dadra and Nagar Haveli and Daman and Diu",
    "nct of delhi": "Delhi",
}

_DISTRICT_ALIAS_TO_CANONICAL: dict[str, str] = {
    "hydrabad": "Hyderabad",
    "hyderabad": "Hyderabad",
    "medchal": "Medchal-Malkajgiri",
    "medchal-malkajgiri": "Medchal-Malkajgiri",
    "bangalore urban": "Bengaluru Urban",
    "bengaluru urban": "Bengaluru Urban",
    "gulbarga": "Kalaburagi",
    "kalaburagi": "Kalaburagi",
    "allahabad": "Prayagraj",
    "prayagraj": "Prayagraj",
}


def canonical_state_name(raw: str | None) -> str | None:
    if not raw or not str(raw).strip():
        return None
    s = str(raw).strip()
    return _STATE_ALIAS_TO_CANONICAL.get(s.lower(), s)


def canonical_district_name(raw: str | None) -> str | None:
    if not raw or not str(raw).strip():
        return None
    d = str(raw).strip()
    return _DISTRICT_ALIAS_TO_CANONICAL.get(d.lower(), d)


def state_match_candidates(raw: str | None) -> list[str]:
    if not raw or not str(raw).strip():
        return []
    key = str(raw).strip().lower()
    canon = _STATE_ALIAS_TO_CANONICAL.get(key, str(raw).strip())
    cands = {key, canon.lower()}
    for alias, cval in _STATE_ALIAS_TO_CANONICAL.items():
        if cval.lower() == canon.lower():
            cands.add(alias)
    return sorted(cands)


def district_match_candidates(raw: str | None) -> list[str]:
    if not raw or not str(raw).strip():
        return []
    key = str(raw).strip().lower()
    canon = _DISTRICT_ALIAS_TO_CANONICAL.get(key, str(raw).strip())
    cands = {key, canon.lower()}
    for alias, cval in _DISTRICT_ALIAS_TO_CANONICAL.items():
        if cval.lower() == canon.lower():
            cands.add(alias)
    return sorted(cands)


def validate_coordinates(latitude: Any, longitude: Any) -> tuple[float | None, float | None, bool]:
    """Return validated (lat, lon, is_valid) rejecting NaN, out-of-range, and (0, 0) sentinels."""
    if latitude in (None, "") or longitude in (None, ""):
        return None, None, False
    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        return None, None, False

    if not math.isfinite(lat) or not math.isfinite(lon):
        return None, None, False
    if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        return None, None, False
    if abs(lat) < 1e-6 and abs(lon) < 1e-6:
        return None, None, False
    return lat, lon, True


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    """Ray-casting point-in-polygon test in (lon, lat) planar projection."""
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _load_boundaries() -> dict[str, Any]:
    global _BOUNDARY_CACHE
    with _BOUNDARY_LOCK:
        if _BOUNDARY_CACHE is not None:
            return _BOUNDARY_CACHE
        adm1_units: list[dict[str, Any]] = []
        adm2_units: list[dict[str, Any]] = []
        meta: dict[str, Any] = {}
        if ADM1_PATH.is_file():
            raw1 = json.loads(ADM1_PATH.read_text(encoding="utf-8"))
            adm1_units = raw1.get("units", [])
            meta["adm1_license"] = raw1.get("license")
            meta["adm1_source"] = raw1.get("source")
            meta["adm1_id"] = raw1.get("id")
        if ADM2_PATH.is_file():
            raw2 = json.loads(ADM2_PATH.read_text(encoding="utf-8"))
            adm2_units = raw2.get("units", [])
            meta["adm2_license"] = raw2.get("license")
            meta["adm2_source"] = raw2.get("source")
            meta["adm2_id"] = raw2.get("id")
        _BOUNDARY_CACHE = {"adm1": adm1_units, "adm2": adm2_units, "meta": meta}
        return _BOUNDARY_CACHE


def get_boundary_metadata() -> dict[str, Any]:
    """Return licensing and attribution metadata for loaded Indian boundary datasets."""
    data = _load_boundaries()
    return {
        **data.get("meta", {}),
        "adm1_count": len(data.get("adm1", [])),
        "adm2_count": len(data.get("adm2", [])),
        "available": bool(data.get("adm1")),
    }


def _find_matching_unit(lon: float, lat: float, units: list[dict[str, Any]]) -> str | None:
    for unit in units:
        for poly in unit.get("polygons", []):
            bbox = poly.get("bbox")
            if bbox and not (bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]):
                continue
            if _point_in_ring(lon, lat, poly.get("ring", [])):
                return unit.get("name")
    return None


def resolve_coordinates_to_india(
    latitude: Any,
    longitude: Any,
    hazard_type: str | None = None,
) -> dict[str, Any]:
    """Resolve coordinates against simplified GeoBoundaries India ADM1/ADM2 polygons.

    Never guesses a district from text. Explicitly classifies coordinates as
    BOUNDARY_VERIFIED, BORDER_OR_OFFSHORE, OUTSIDE_INDIA, or COORDINATES_MISSING.
    """
    lat, lon, ok = validate_coordinates(latitude, longitude)
    if not ok or lat is None or lon is None:
        return {
            "latitude": None,
            "longitude": None,
            "state": None,
            "district": None,
            "geo_verification_status": "COORDINATES_MISSING",
            "inside_india": False,
        }

    boundaries = _load_boundaries()
    adm1 = boundaries.get("adm1", [])
    adm2 = boundaries.get("adm2", [])

    if not adm1:
        # Fallback bounding check only if boundary dataset file is absent
        in_bbox = 6.0 <= lat <= 37.5 and 68.0 <= lon <= 97.5
        return {
            "latitude": lat,
            "longitude": lon,
            "state": None,
            "district": None,
            "geo_verification_status": "UNVERIFIED_CENTROID" if in_bbox else "OUTSIDE_INDIA",
            "inside_india": in_bbox,
        }

    matched_state = _find_matching_unit(lon, lat, adm1)
    if matched_state:
        matched_district = _find_matching_unit(lon, lat, adm2) if adm2 else None
        return {
            "latitude": lat,
            "longitude": lon,
            "state": matched_state,
            "district": matched_district,
            "geo_verification_status": "BOUNDARY_VERIFIED",
            "inside_india": True,
        }

    # Offshore Indian ocean margin only for maritime / cyclonic / tsunami hazards
    offshore_indian_waters = 5.0 <= lat <= 23.0 and 67.0 <= lon <= 95.5
    if hazard_type in ("Cyclone", "Tsunami", "Severe Storm") and offshore_indian_waters:
        return {
            "latitude": lat,
            "longitude": lon,
            "state": None,
            "district": None,
            "geo_verification_status": "BORDER_OR_OFFSHORE",
            "inside_india": True,
        }

    return {
        "latitude": lat,
        "longitude": lon,
        "state": None,
        "district": None,
        "geo_verification_status": "OUTSIDE_INDIA",
        "inside_india": False,
    }


def parse_cap_polygon_centroid(xml_text: str) -> tuple[float | None, float | None]:
    """Compute mean centroid (lat, lon) from NDMA SACHET FetchPolygonXMLFile polygons."""
    if not xml_text or len(xml_text) > 3_500_000:
        return None, None
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None, None

    lats: list[float] = []
    lons: list[float] = []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        if tag == "polygon" and elem.text:
            for pair in elem.text.strip().split():
                parts = pair.split(",")
                if len(parts) != 2:
                    continue
                lat, lon, ok = validate_coordinates(parts[0], parts[1])
                if ok and lat is not None and lon is not None:
                    lats.append(lat)
                    lons.append(lon)

    if not lats:
        return None, None
    return round(sum(lats) / len(lons), 5), round(sum(lons) / len(lons), 5)


def get_boundary_geojson(
    level: str = "ADM1",
    state: str | None = None,
    district: str | None = None,
) -> dict[str, Any]:
    """Return GeoJSON FeatureCollection for India ADM1 states or ADM2 districts filtered by state/district."""
    data = _load_boundaries()
    lvl = str(level or "ADM1").strip().upper()
    if lvl not in ("ADM1", "ADM2"):
        lvl = "ADM1"

    state_cands = set(state_match_candidates(state))
    district_cands = set(district_match_candidates(district))

    units = data.get("adm1", []) if lvl == "ADM1" else data.get("adm2", [])
    if lvl == "ADM2" and state_cands:
        state_units = [u for u in data.get("adm1", []) if (u.get("name") or "").lower() in state_cands]
        filtered = []
        for u in units:
            polys = u.get("polygons") or []
            if not polys:
                continue
            bbox = polys[0].get("bbox")
            if not bbox:
                continue
            clon = (bbox[0] + bbox[2]) / 2.0
            clat = (bbox[1] + bbox[3]) / 2.0
            if _find_matching_unit(clon, clat, state_units):
                if district_cands:
                    uname_low = str(u.get("name") or "").strip().lower()
                    canon_low = str(canonical_district_name(u.get("name")) or "").lower()
                    if uname_low not in district_cands and canon_low not in district_cands:
                        continue
                filtered.append(u)
        units = filtered
    elif lvl == "ADM2" and district_cands:
        units = [
            u
            for u in units
            if str(u.get("name") or "").strip().lower() in district_cands
            or str(canonical_district_name(u.get("name")) or "").lower() in district_cands
        ]
    elif lvl == "ADM1" and state_cands:
        units = [u for u in units if (u.get("name") or "").lower() in state_cands]
    elif lvl == "ADM2":
        # Cap unfiltered all-India district response to avoid oversized browser renders
        units = units[:150]

    features = []
    for u in units:
        polys = u.get("polygons") or []
        if not polys:
            continue
        if len(polys) == 1:
            geom = {"type": "Polygon", "coordinates": [polys[0]["ring"]]}
        else:
            geom = {"type": "MultiPolygon", "coordinates": [[p["ring"]] for p in polys]}
        raw_name = u.get("name")
        disp_name = (
            canonical_district_name(raw_name) if lvl == "ADM2" else canonical_state_name(raw_name)
        )
        features.append({
            "type": "Feature",
            "properties": {"name": disp_name or raw_name, "raw_name": raw_name, "level": lvl},
            "geometry": geom,
        })

    return {
        "type": "FeatureCollection",
        "metadata": get_boundary_metadata(),
        "features": features,
    }


def get_india_geography_hierarchy(extra_regions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Build complete India State/UT -> District hierarchy backed by GeoBoundaries IND-ADM1 & IND-ADM2."""
    global _HIERARCHY_CACHE
    with _BOUNDARY_LOCK:
        if _HIERARCHY_CACHE is None:
            data = _load_boundaries()
            adm1 = data.get("adm1", [])
            adm2 = data.get("adm2", [])
            state_districts: dict[str, set[str]] = {}
            for st in adm1:
                sname = canonical_state_name(st.get("name")) or st.get("name")
                if sname:
                    state_districts.setdefault(sname, set())

            for dist in adm2:
                polys = dist.get("polygons") or []
                if not polys:
                    continue
                bbox = polys[0].get("bbox")
                if not bbox:
                    continue
                clon = (bbox[0] + bbox[2]) / 2.0
                clat = (bbox[1] + bbox[3]) / 2.0
                matched_st = _find_matching_unit(clon, clat, adm1)
                if matched_st:
                    sname = canonical_state_name(matched_st) or matched_st
                    dname = canonical_district_name(dist.get("name")) or dist.get("name")
                    if dname:
                        state_districts.setdefault(sname, set()).add(dname)

            _HIERARCHY_CACHE = {
                sname: sorted(dset)
                for sname, dset in sorted(state_districts.items(), key=lambda kv: kv[0])
            }

    merged = {st: set(dists) for st, dists in _HIERARCHY_CACHE.items()}
    if extra_regions:
        for reg in extra_regions:
            sname = canonical_state_name(reg.get("state"))
            dname = canonical_district_name(reg.get("district"))
            if sname and sname.lower() != "india":
                merged.setdefault(sname, set())
                if dname:
                    merged[sname].add(dname)

    states_list = [
        {"name": st, "districts": sorted(dists)}
        for st, dists in sorted(merged.items(), key=lambda kv: kv[0])
    ]
    return {
        "country": "India",
        "state_count": len(states_list),
        "states": states_list,
    }


def get_adm_centroid(
    state: str | None = None,
    district: str | None = None,
) -> tuple[float, float, str] | None:
    """Return representative WGS84 centroid (lat, lon, matched_name) from verified India boundaries."""
    data = _load_boundaries()
    adm1 = data.get("adm1", [])
    adm2 = data.get("adm2", [])
    state_cands = set(state_match_candidates(state))
    district_cands = set(district_match_candidates(district))

    if district_cands:
        state_units = (
            [u for u in adm1 if (u.get("name") or "").lower() in state_cands]
            if state_cands
            else []
        )
        for u in adm2:
            uname_low = str(u.get("name") or "").strip().lower()
            canon_low = str(canonical_district_name(u.get("name")) or "").lower()
            if uname_low not in district_cands and canon_low not in district_cands:
                continue
            polys = u.get("polygons") or []
            if not polys:
                continue
            bbox = polys[0].get("bbox")
            if not bbox:
                continue
            clon = (bbox[0] + bbox[2]) / 2.0
            clat = (bbox[1] + bbox[3]) / 2.0
            if state_units and not _find_matching_unit(clon, clat, state_units):
                continue
            disp = canonical_district_name(u.get("name")) or str(u.get("name"))
            return round(clat, 4), round(clon, 4), disp

    if state_cands:
        for u in adm1:
            if (u.get("name") or "").lower() not in state_cands:
                continue
            polys = u.get("polygons") or []
            if not polys:
                continue
            # Use largest polygon bbox for cleaner state centroid (handles island/coastal states)
            best_poly = max(
                (p for p in polys if p.get("bbox")),
                key=lambda p: abs(p["bbox"][2] - p["bbox"][0]) * abs(p["bbox"][3] - p["bbox"][1]),
                default=None,
            )
            if not best_poly:
                continue
            bbox = best_poly["bbox"]
            clon = (bbox[0] + bbox[2]) / 2.0
            clat = (bbox[1] + bbox[3]) / 2.0
            disp = canonical_state_name(u.get("name")) or str(u.get("name"))
            return round(clat, 4), round(clon, 4), disp
    return None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two WGS84 coordinates."""
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))
