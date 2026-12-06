"""Read-only historical weather data quality audit & 1-day heatwave evaluation."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import date, timedelta
import math
from pathlib import Path
import sqlite3
from typing import Any

import numpy as np

try:
    from .heatwave_evaluation import MOD_1D_TRAIN_END_DATE, _safe_metrics
    from .historical_datasets import HAZARD_MEASUREMENT_SPECS, build_heatwave_ml_features_from_rows
    from .inference_utils import load_temperature_model
    from .ingestion.geo import resolve_coordinates_to_india, validate_coordinates
except ImportError:
    from heatwave_evaluation import MOD_1D_TRAIN_END_DATE, _safe_metrics
    from historical_datasets import HAZARD_MEASUREMENT_SPECS, build_heatwave_ml_features_from_rows
    from inference_utils import load_temperature_model
    from ingestion.geo import resolve_coordinates_to_india, validate_coordinates

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "aaroh_ops.db"
WEATHER_VARS = (
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "relative_humidity_2m_mean",
    "wind_speed_10m_max",
    "shortwave_radiation_sum",
)


def _open_readonly(db_path: Path | str) -> sqlite3.Connection:
    p = Path(db_path).resolve()
    conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def audit_historical_weather_archive(
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Perform a comprehensive, read-only quality audit of historical_weather_observations."""
    specs = HAZARD_MEASUREMENT_SPECS["Heatwave"]

    with closing(_open_readonly(db_path)) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        reg_locs = [
            dict(r)
            for r in conn.execute(
                "SELECT location_id, location_type, canonical_name, state, district, latitude, longitude "
                "FROM location_registry "
                "WHERE location_type IN ('WEATHER_STATION', 'CITY_TOWN', 'COASTAL_POINT', 'DISTRICT') "
                "AND latitude IS NOT NULL AND longitude IS NOT NULL "
                "ORDER BY location_id"
            ).fetchall()
        ]
        reg_by_id = {r["location_id"]: r for r in reg_locs}

        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM historical_weather_observations ORDER BY location_id ASC, observed_date ASC"
            ).fetchall()
        ]

    seen_keys: set[tuple[str, str, str]] = set()
    duplicate_keys: list[tuple[str, str, str]] = []
    missing_by_var: dict[str, int] = {v: 0 for v in WEATHER_VARS}
    non_finite_by_var: dict[str, int] = {v: 0 for v in WEATHER_VARS}
    out_of_bounds_by_var: dict[str, int] = {v: 0 for v in WEATHER_VARS}

    tmin_gt_tmax_count = 0
    invalid_coord_rows = 0
    outside_india_rows = 0
    invalid_date_rows = 0
    bad_timezone_rows = 0
    forecast_classified_rows = 0
    bad_classification_rows = 0
    bad_unit_rows = 0
    metadata_mismatch_rows = 0
    bad_source_rows = 0

    geo_cache: dict[tuple[float, float], bool] = {}
    dates_by_loc: dict[str, set[str]] = defaultdict(set)
    rows_by_loc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    all_dates: list[date] = []

    for r in rows:
        loc_id = str(r.get("location_id") or "")
        src_id = str(r.get("source_id") or "")
        obs_date_str = str(r.get("observed_date") or "")
        rows_by_loc[loc_id].append(r)

        key = (src_id, loc_id, obs_date_str)
        if key in seen_keys:
            duplicate_keys.append(key)
        else:
            seen_keys.add(key)

        try:
            d_obj = date.fromisoformat(obs_date_str)
            all_dates.append(d_obj)
            dates_by_loc[loc_id].add(obs_date_str)
        except ValueError:
            invalid_date_rows += 1

        if src_id != "SRC-OPENMETEO-WEATHER":
            bad_source_rows += 1
        if str(r.get("timezone") or "") != "Asia/Kolkata":
            bad_timezone_rows += 1
        if int(r.get("is_forecast") or 0) != 0:
            forecast_classified_rows += 1
        if str(r.get("data_classification") or "") != "HISTORICAL":
            bad_classification_rows += 1

        if (
            r.get("temperature_unit") != "°C"
            or r.get("humidity_unit") != "%"
            or r.get("wind_speed_unit") != "km/h"
            or r.get("radiation_unit") != "MJ/m²"
        ):
            bad_unit_rows += 1

        lat, lon, ok = validate_coordinates(r.get("latitude"), r.get("longitude"))
        if not ok or lat is None or lon is None:
            invalid_coord_rows += 1
        else:
            if (lat, lon) not in geo_cache:
                geo_cache[(lat, lon)] = bool(resolve_coordinates_to_india(lat, lon)["inside_india"])
            if not geo_cache[(lat, lon)]:
                outside_india_rows += 1

        reg = reg_by_id.get(loc_id)
        if reg is None or reg.get("state") != r.get("state") or reg.get("district") != r.get("district"):
            metadata_mismatch_rows += 1

        for var in WEATHER_VARS:
            val = r.get(var)
            if val is None:
                missing_by_var[var] += 1
                continue
            try:
                fval = float(val)
            except (TypeError, ValueError):
                non_finite_by_var[var] += 1
                continue
            if not math.isfinite(fval):
                non_finite_by_var[var] += 1
                continue
            bounds = specs[var]
            if not (bounds["min"] <= fval <= bounds["max"]):
                out_of_bounds_by_var[var] += 1

        tmin = r.get("temperature_2m_min")
        tmax = r.get("temperature_2m_max")
        if tmin is not None and tmax is not None:
            try:
                if math.isfinite(float(tmin)) and math.isfinite(float(tmax)) and float(tmin) > float(tmax):
                    tmin_gt_tmax_count += 1
            except (TypeError, ValueError):
                pass

    min_date = min(all_dates) if all_dates else None
    max_date = max(all_dates) if all_dates else None
    expected_dates: list[str] = []
    if min_date and max_date:
        span = (max_date - min_date).days + 1
        expected_dates = [(min_date + timedelta(days=i)).isoformat() for i in range(span)]
    expected_set = set(expected_dates)

    complete_locations = 0
    incomplete_locations: list[dict[str, Any]] = []
    unarchived_registered_locations: list[str] = []

    for loc in reg_locs:
        lid = loc["location_id"]
        loc_dates = dates_by_loc.get(lid, set())
        if not loc_dates:
            unarchived_registered_locations.append(lid)
            incomplete_locations.append({"location_id": lid, "archived_days": 0, "missing_days": len(expected_set)})
        elif expected_set and not expected_set.issubset(loc_dates):
            missing_d = sorted(expected_set - loc_dates)
            incomplete_locations.append({
                "location_id": lid,
                "archived_days": len(loc_dates),
                "missing_days": len(missing_d),
                "missing_dates_sample": missing_d[:5],
            })
        else:
            complete_locations += 1

    state_summary: dict[str, dict[str, int]] = defaultdict(lambda: {"locations": 0, "observations": 0, "complete_locations": 0})
    for loc in reg_locs:
        st = str(loc.get("state") or "Unknown")
        lid = loc["location_id"]
        state_summary[st]["locations"] += 1
        state_summary[st]["observations"] += len(rows_by_loc.get(lid, []))
        if expected_set and expected_set.issubset(dates_by_loc.get(lid, set())):
            state_summary[st]["complete_locations"] += 1

    return {
        "sqlite_integrity": integrity,
        "total_registered_weather_locations": len(reg_locs),
        "locations_with_observations": len(dates_by_loc),
        "unarchived_registered_locations": len(unarchived_registered_locations),
        "expected_days_per_location": len(expected_dates),
        "expected_total_observations": len(reg_locs) * len(expected_dates),
        "actual_total_observations": len(rows),
        "date_start": min_date.isoformat() if min_date else None,
        "date_end": max_date.isoformat() if max_date else None,
        "complete_locations_count": complete_locations,
        "incomplete_locations_count": len(incomplete_locations),
        "incomplete_locations_sample": incomplete_locations[:10],
        "quality_checks": {
            "duplicate_keys_count": len(duplicate_keys),
            "invalid_date_rows": invalid_date_rows,
            "missing_by_var": missing_by_var,
            "non_finite_by_var": non_finite_by_var,
            "out_of_bounds_by_var": out_of_bounds_by_var,
            "tmin_gt_tmax_count": tmin_gt_tmax_count,
            "invalid_coord_rows": invalid_coord_rows,
            "outside_india_rows": outside_india_rows,
            "bad_timezone_rows": bad_timezone_rows,
            "forecast_classified_rows": forecast_classified_rows,
            "bad_classification_rows": bad_classification_rows,
            "bad_unit_rows": bad_unit_rows,
            "bad_source_rows": bad_source_rows,
            "metadata_mismatch_rows": metadata_mismatch_rows,
        },
        "state_summary": dict(sorted(state_summary.items())),
    }


def run_read_only_1day_heatwave_evaluation(
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Evaluate existing temperature_model.pkl (MOD-HW-1D-RF) read-only on archived weather rows."""
    model_1d, compat = load_temperature_model()

    with closing(_open_readonly(db_path)) as conn:
        loc_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT location_id, state, district FROM location_registry "
                "WHERE location_type IN ('WEATHER_STATION', 'CITY_TOWN', 'COASTAL_POINT', 'DISTRICT') "
                "ORDER BY location_id"
            ).fetchall()
        ]
        all_weather = [
            dict(r)
            for r in conn.execute(
                "SELECT location_id, observed_date, temperature_2m_max, temperature_2m_min, "
                "temperature_2m_mean, relative_humidity_2m_mean, wind_speed_10m_max, shortwave_radiation_sum "
                "FROM historical_weather_observations ORDER BY location_id ASC, observed_date ASC"
            ).fetchall()
        ]

    by_loc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for w in all_weather:
        by_loc[w["location_id"]].append(w)

    yamnampet_result: dict[str, Any] | None = None
    diag_results: list[dict[str, Any]] = []
    diag_y_true: list[float] = []
    diag_y_pred: list[float] = []
    insufficient_locations: list[str] = []

    for loc in loc_rows:
        lid = loc["location_id"]
        w_rows = by_loc.get(lid, [])
        if len(w_rows) < 6:
            insufficient_locations.append(lid)
            continue
        try:
            X, y, target_dates = build_heatwave_ml_features_from_rows(w_rows)
        except ValueError:
            insufficient_locations.append(lid)
            continue

        preds = np.asarray(model_1d.predict(X), dtype=float)
        y_arr = y.to_numpy(dtype=float)
        metrics = _safe_metrics(y_arr, preds)
        date_start = str(target_dates.iloc[0])
        date_end = str(target_dates.iloc[-1])

        is_yam = lid == "yamnampet-tg"
        is_oos = date_start > MOD_1D_TRAIN_END_DATE
        entry = {
            "location_id": lid,
            "state": loc["state"],
            "district": loc["district"],
            "archived_days": len(w_rows),
            "sample_count": int(len(y_arr)),
            "date_start": date_start,
            "date_end": date_end,
            "regime": (
                "OUT_OF_SAMPLE_VALIDATED_SITE"
                if (is_yam and is_oos)
                else ("IN_SAMPLE_OVERLAP" if is_yam else "OUTSIDE_TRAINING_COVERAGE_DIAGNOSTIC")
            ),
            **metrics,
        }
        if is_yam:
            yamnampet_result = entry
        else:
            diag_results.append(entry)
            diag_y_true.extend(y_arr.tolist())
            diag_y_pred.extend(preds.tolist())

    diag_aggregate = (
        _safe_metrics(np.asarray(diag_y_true, dtype=float), np.asarray(diag_y_pred, dtype=float))
        if diag_y_true
        else {"mae": None, "rmse": None, "r2": None}
    )

    diag_sorted_mae = sorted(diag_results, key=lambda x: x["mae"] if x["mae"] is not None else 999.0)

    return {
        "model_compatibility": compat,
        "original_training_coverage": yamnampet_result,
        "outside_coverage_diagnostic": {
            "locations_evaluated": len(diag_results),
            "total_samples": len(diag_y_true),
            "aggregate_metrics": diag_aggregate,
            "lowest_mae_sample": diag_sorted_mae[:5],
            "highest_mae_sample": diag_sorted_mae[-5:] if diag_sorted_mae else [],
        },
        "insufficient_history_locations": insufficient_locations,
    }
