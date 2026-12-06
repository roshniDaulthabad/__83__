"""Read-only Heatwave historical evaluation pipeline against archived weather observations."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

try:
    from .forecast_3day_pipeline import load_3day_model_bundle
    from .historical_datasets import build_heatwave_ml_features_from_rows
    from .inference_utils import load_temperature_model
except ImportError:
    from forecast_3day_pipeline import load_3day_model_bundle
    from historical_datasets import build_heatwave_ml_features_from_rows
    from inference_utils import load_temperature_model

MOD_1D_TRAIN_END_DATE = "2026-08-31"
MOD_3D_TRAIN_END_DATE = "2026-11-23"


def _safe_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, float | None]:
    mae = round(float(mean_absolute_error(y_true, y_pred)), 4)
    rmse = round(float(math.sqrt(mean_squared_error(y_true, y_pred))), 4)
    if len(y_true) >= 2 and float(np.var(y_true)) > 1e-9:
        r2: float | None = round(float(r2_score(y_true, y_pred)), 4)
    else:
        r2 = None
    return {"mae": mae, "rmse": rmse, "r2": r2}


def evaluate_heatwave_models_on_archive(
    repo: Any,
    location_ids: list[str] | None = None,
    limit_days: int = 365,
) -> dict[str, Any]:
    """Read-only evaluation of MOD-HW-1D-RF and MOD-HW-3D-RIDGE against historical_weather_observations.

    Prevents future leakage (strictly causal 5-day windows t-5..t-1 -> t), distinguishes
    in-sample vs out-of-sample dates, and never modifies models or CSVs.
    """
    model_1d, _ = load_temperature_model()
    bundle_3d = load_3day_model_bundle()

    if location_ids is None:
        locs = repo.list_weather_archival_locations()
        target_ids = [l["location_id"] for l in locs]
    else:
        target_ids = list(location_ids)

    per_location: list[dict[str, Any]] = []
    all_y_true_1d: list[float] = []
    all_y_pred_1d: list[float] = []

    for loc_id in target_ids:
        rows = repo.list_historical_weather_observations(location_id=loc_id, limit=limit_days)
        if len(rows) < 6:
            per_location.append({
                "location_id": loc_id,
                "archived_days": len(rows),
                "mod_1d_rf": {"status": "INSUFFICIENT_HISTORY", "sample_count": 0},
                "mod_3d_ridge": {"status": "INSUFFICIENT_HISTORY_WINDOW", "sample_count": 0},
            })
            continue

        try:
            X_1d, y_1d, target_dates = build_heatwave_ml_features_from_rows(rows)
        except ValueError as exc:
            per_location.append({
                "location_id": loc_id,
                "archived_days": len(rows),
                "mod_1d_rf": {"status": f"SKIPPED: {exc}", "sample_count": 0},
                "mod_3d_ridge": {"status": "INSUFFICIENT_HISTORY_WINDOW", "sample_count": 0},
            })
            continue

        preds_1d = model_1d.predict(X_1d)
        y_arr = y_1d.to_numpy(dtype=float)
        p_arr = np.asarray(preds_1d, dtype=float)

        date_start = str(target_dates.iloc[0])
        date_end = str(target_dates.iloc[-1])
        is_validated_site = loc_id == "yamnampet-tg"
        is_out_of_sample = date_start > MOD_1D_TRAIN_END_DATE

        metrics_1d = _safe_metrics(y_arr, p_arr)
        all_y_true_1d.extend(y_arr.tolist())
        all_y_pred_1d.extend(p_arr.tolist())

        # MOD-HW-3D-RIDGE requires 14 completed days + Day +1..+3 target + NWP archive
        mod_3d_status = (
            "REQUIRES_15_PLUS_DAYS_AND_NWP_ARCHIVE"
            if len(rows) < 15
            else "NWP_ARCHIVE_NOT_LINKED_IN_SQLITE"
        )

        per_location.append({
            "location_id": loc_id,
            "archived_days": len(rows),
            "is_validated_training_site": is_validated_site,
            "mod_1d_rf": {
                "status": "EVALUATED",
                "sample_count": int(len(y_arr)),
                "date_start": date_start,
                "date_end": date_end,
                "evaluation_regime": (
                    "OUT_OF_SAMPLE_VALIDATED_SITE"
                    if (is_validated_site and is_out_of_sample)
                    else ("IN_SAMPLE_OVERLAP" if is_validated_site else "OUTSIDE_TRAINING_COVERAGE_DIAGNOSTIC")
                ),
                **metrics_1d,
            },
            "mod_3d_ridge": {
                "status": mod_3d_status,
                "bundle_loaded": bundle_3d is not None,
                "sample_count": 0,
            },
        })

    aggregate_1d = (
        _safe_metrics(np.asarray(all_y_true_1d, dtype=float), np.asarray(all_y_pred_1d, dtype=float))
        if all_y_true_1d
        else {"mae": None, "rmse": None, "r2": None}
    )

    return {
        "evaluated_locations": len(per_location),
        "total_1d_samples": len(all_y_true_1d),
        "aggregate_1d_diagnostic": aggregate_1d,
        "per_location": per_location,
    }
