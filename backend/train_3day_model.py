"""Train and chronologically validate the Phase 2A 3-day direct multi-horizon model.

Does NOT modify temperature_model.pkl or Phase 1 datasets.
Evaluates Day 1, Day 2, and Day 3 separately against:
- Persistence baseline
- Pure observation-only multi-horizon ML (2015-2024 train -> 2025-2026 test)
- Open-Meteo archived NWP forecasts (previous-runs-api, 2022-2026)
- Hybrid NWP + 14-day observations RidgeCV (2022-2024 train -> 2025-2026 test + expanding-window CV)
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import RidgeCV
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.model_selection import TimeSeriesSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from forecast_3day_pipeline import (  # noqa: E402
    METRICS_3DAY_PATH,
    MODEL_3DAY_PATH,
    build_feature_dict_from_history,
)

HIST_CSV = BACKEND_DIR / "historical_3day_weather.csv"
OM_RUNS_CSV = BACKEND_DIR / "openmeteo_previous_runs_2022_2026.csv"


def _compute_metrics(y_true, y_pred) -> dict[str, float]:
    return {
        "mae": round(float(mean_absolute_error(y_true, y_pred)), 4),
        "rmse": round(float(mean_squared_error(y_true, y_pred) ** 0.5), 4),
        "r2": round(float(r2_score(y_true, y_pred)), 4),
    }


def build_training_tables() -> tuple[pd.DataFrame, list[str], list[str]]:
    """Build direct multi-horizon dataset aligned with Layer 2 & Layer 3 features."""
    hist = pd.read_csv(HIST_CSV)
    hist["date"] = pd.to_datetime(hist["date"]).dt.date
    hist = hist.sort_values("date").reset_index(drop=True)

    om = pd.read_csv(OM_RUNS_CSV)
    om["date"] = pd.to_datetime(om["date"]).dt.date
    om = om.sort_values("date").reset_index(drop=True)

    om_lookup = om.set_index("date").to_dict(orient="index")

    rows: list[dict] = []
    obs_feature_names: list[str] | None = None

    for i in range(13, len(hist) - 4):
        window = hist.iloc[i - 13 : i + 1]
        ref_date = hist.iloc[i]["date"]
        issue_date = hist.iloc[i + 1]["date"]

        base_row: dict = {
            "ref_date": ref_date,
            "issue_date": issue_date,
            "persistence_tmax": float(hist.iloc[i]["temperature_2m_max"]),
        }

        for h in (1, 2, 3):
            # On issue_date (today), the latest completed day is ref_date (today - 1),
            # so Day +h target is issue_date + h = hist.iloc[i + 1 + h].
            target_date = hist.iloc[i + 1 + h]["date"]
            target_tmax = float(hist.iloc[i + 1 + h]["temperature_2m_max"])
            om_rec = om_lookup.get(target_date, {})
            nwp_val = om_rec.get(f"om_d{h}_tmax")
            nwp_val = float(nwp_val) if pd.notna(nwp_val) else np.nan

            feat_dict = build_feature_dict_from_history(
                window,
                target_date=target_date,
                nwp_tmax=None,
            )
            if obs_feature_names is None:
                obs_feature_names = list(feat_dict.keys())

            for k, v in feat_dict.items():
                base_row[f"d{h}_{k}"] = v
            base_row[f"d{h}_nwp_forecast_tmax"] = nwp_val
            base_row[f"target_d{h}_tmax"] = target_tmax
            base_row[f"target_d{h}_date"] = target_date

        rows.append(base_row)

    full_df = pd.DataFrame(rows)
    assert obs_feature_names is not None
    hybrid_feature_names = obs_feature_names + ["nwp_forecast_tmax"]
    return full_df, obs_feature_names, hybrid_feature_names


def train_and_validate() -> dict:
    full_df, obs_features, hybrid_features = build_training_tables()
    split_date = pd.Timestamp("2025-01-01").date()
    hyb_start_date = pd.Timestamp("2022-01-01").date()

    # Common out-of-sample test set (issue_date >= 2025-01-01) with valid archived NWP forecasts
    test_mask = (
        (full_df["issue_date"] >= split_date)
        & full_df["d1_nwp_forecast_tmax"].notna()
        & full_df["d2_nwp_forecast_tmax"].notna()
        & full_df["d3_nwp_forecast_tmax"].notna()
    )
    test_df = full_df[test_mask].reset_index(drop=True)
    # Keep strict chronological separation: obs-only train targets must be < split_date
    obs_train_df = full_df[full_df["target_d3_date"] < split_date].reset_index(drop=True)

    hyb_train_mask = (
        (full_df["issue_date"] >= hyb_start_date)
        & (full_df["target_d3_date"] < split_date)
        & full_df["d1_nwp_forecast_tmax"].notna()
        & full_df["d2_nwp_forecast_tmax"].notna()
        & full_df["d3_nwp_forecast_tmax"].notna()
    )
    hyb_train_df = full_df[hyb_train_mask].reset_index(drop=True)

    # Full hybrid dataset for expanding-window CV and final production fit
    hyb_all_mask = (
        (full_df["issue_date"] >= hyb_start_date)
        & full_df["d1_nwp_forecast_tmax"].notna()
        & full_df["d2_nwp_forecast_tmax"].notna()
        & full_df["d3_nwp_forecast_tmax"].notna()
    )
    hyb_all_df = full_df[hyb_all_mask].reset_index(drop=True)

    report = {
        "historical_dataset": {
            "path": str(HIST_CSV.name),
            "rows_total": int(len(pd.read_csv(HIST_CSV))),
            "date_range": f"{full_df['ref_date'].min()} to {full_df['target_d3_date'].max()}",
        },
        "test_window": {
            "issue_start_date": str(test_df["issue_date"].min()),
            "issue_end_date": str(test_df["issue_date"].max()),
            "target_d1_start_date": str(test_df["target_d1_date"].min()),
            "target_d3_end_date": str(test_df["target_d3_date"].max()),
            "rows": int(len(test_df)),
        },
        "obs_only_train_rows": int(len(obs_train_df)),
        "hybrid_train_rows_holdout": int(len(hyb_train_df)),
        "hybrid_total_rows_final_fit": int(len(hyb_all_df)),
        "horizons": {},
    }

    final_models = {}
    validation_metrics_for_bundle = {}

    for h in (1, 2, 3):
        y_test = test_df[f"target_d{h}_tmax"].to_numpy()
        p_pers = test_df["persistence_tmax"].to_numpy()
        p_nwp = test_df[f"d{h}_nwp_forecast_tmax"].to_numpy()

        # 1. Pure observation-only models (2015-2024 train)
        obs_cols_prefixed = [f"d{h}_{c}" for c in obs_features]
        X_obs_tr = obs_train_df[obs_cols_prefixed].to_numpy()
        y_obs_tr = obs_train_df[f"target_d{h}_tmax"].to_numpy()
        X_obs_te = test_df[obs_cols_prefixed].to_numpy()

        obs_rf = RandomForestRegressor(
            n_estimators=200,
            max_depth=12,
            min_samples_leaf=5,
            random_state=42,
            n_jobs=1,
        )
        obs_rf.fit(X_obs_tr, y_obs_tr)
        p_obs_rf = obs_rf.predict(X_obs_te)

        obs_hgb = HistGradientBoostingRegressor(
            max_iter=200,
            max_depth=5,
            learning_rate=0.05,
            random_state=42,
        )
        obs_hgb.fit(X_obs_tr, y_obs_tr)
        p_obs_hgb = obs_hgb.predict(X_obs_te)

        # 2. Hybrid NWP + Observation RidgeCV (2022-2024 train -> 2025-2026 test)
        hyb_cols_prefixed = obs_cols_prefixed + [f"d{h}_nwp_forecast_tmax"]
        X_hyb_tr = hyb_train_df[hyb_cols_prefixed]
        X_hyb_tr.columns = hybrid_features
        y_hyb_tr = hyb_train_df[f"target_d{h}_tmax"].to_numpy()

        X_hyb_te = test_df[hyb_cols_prefixed].copy()
        X_hyb_te.columns = hybrid_features

        hyb_ridge = make_pipeline(
            StandardScaler(),
            RidgeCV(alphas=np.logspace(0, 4, 25)),
        )
        hyb_ridge.fit(X_hyb_tr, y_hyb_tr)
        p_hyb_ridge = hyb_ridge.predict(X_hyb_te)

        # 3. Expanding-window TimeSeriesSplit CV (4 folds) across 2022-2026
        X_cv_all = hyb_all_df[hyb_cols_prefixed].copy()
        X_cv_all.columns = hybrid_features
        y_cv_all = hyb_all_df[f"target_d{h}_tmax"].to_numpy()
        tscv = TimeSeriesSplit(n_splits=4)
        cv_maes, cv_rmses, cv_r2s = [], [], []
        for tr_idx, va_idx in tscv.split(X_cv_all):
            cv_model = make_pipeline(
                StandardScaler(),
                RidgeCV(alphas=np.logspace(0, 4, 25)),
            )
            cv_model.fit(X_cv_all.iloc[tr_idx], y_cv_all[tr_idx])
            cv_pred = cv_model.predict(X_cv_all.iloc[va_idx])
            m = _compute_metrics(y_cv_all[va_idx], cv_pred)
            cv_maes.append(m["mae"])
            cv_rmses.append(m["rmse"])
            cv_r2s.append(m["r2"])

        # Fit final production estimator on full chronological 2022-2026 dataset
        final_est = make_pipeline(
            StandardScaler(),
            RidgeCV(alphas=np.logspace(0, 4, 25)),
        )
        final_est.fit(X_cv_all, y_cv_all)
        final_models[h] = final_est

        holdout_metrics = _compute_metrics(y_test, p_hyb_ridge)
        validation_metrics_for_bundle[h] = holdout_metrics

        report["horizons"][f"day_{h}"] = {
            "persistence": _compute_metrics(y_test, p_pers),
            "obs_only_rf": _compute_metrics(y_test, p_obs_rf),
            "obs_only_hgb": _compute_metrics(y_test, p_obs_hgb),
            "openmeteo_nwp": _compute_metrics(y_test, p_nwp),
            "hybrid_ridge_holdout": holdout_metrics,
            "hybrid_ridge_expanding_cv_mean": {
                "mae": round(float(np.mean(cv_maes)), 4),
                "rmse": round(float(np.mean(cv_rmses)), 4),
                "r2": round(float(np.mean(cv_r2s)), 4),
            },
        }

    bundle = {
        "model_name": "Hybrid Direct Multi-Horizon RidgeCV (Open-Meteo NWP + 14-Day Observations)",
        "horizons": [1, 2, 3],
        "feature_names": hybrid_features,
        "models": final_models,
        "validation_metrics": validation_metrics_for_bundle,
        "trained_rows": int(len(hyb_all_df)),
        "trained_range": f"{hyb_all_df['ref_date'].min()} to {hyb_all_df['ref_date'].max()}",
    }
    joblib.dump(bundle, MODEL_3DAY_PATH)

    with open(METRICS_3DAY_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    return report


if __name__ == "__main__":
    summary = train_and_validate()
    print(json.dumps(summary, indent=2))
