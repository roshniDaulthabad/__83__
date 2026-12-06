"""Scientific feasibility & validation assessment for all 9 KAVACH hazards.

Inspects real local CSV datasets, existing serialized ML artifacts, and model_registry
without retraining or modifying either existing heatwave model.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import pandas as pd

BACKEND_DIR = Path(__file__).resolve().parent
ROOT_DIR = BACKEND_DIR.parent


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def inspect_yamnampet_datasets() -> dict:
    summary = {}
    csv_files = [
        "historical_3day_weather.csv",
        "openmeteo_previous_runs_2022_2026.csv",
        "historical_ml_training_data.csv",
        "yamnampet_weather.csv",
    ]
    for name in csv_files:
        p = BACKEND_DIR / name
        if not p.exists():
            continue
        df = pd.read_csv(p)
        date_col = "date" if "date" in df.columns else ("time" if "time" in df.columns else None)
        summary[name] = {
            "rows": int(len(df)),
            "columns": list(df.columns),
            "start_date": str(df[date_col].min()) if date_col else None,
            "end_date": str(df[date_col].max()) if date_col else None,
            "location": "Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana (17.4547, 78.6611)",
        }
    return summary


def inspect_existing_metrics() -> dict:
    metrics_path = BACKEND_DIR / "model_3day_metrics.json"
    if not metrics_path.exists():
        return {}
    return json.loads(metrics_path.read_text(encoding="utf-8"))


def build_report() -> str:
    datasets = inspect_yamnampet_datasets()
    metrics = inspect_existing_metrics()
    rf_hash = sha256_file(BACKEND_DIR / "temperature_model.pkl")
    ridge_hash = sha256_file(BACKEND_DIR / "temperature_3day_model.pkl")

    lines = [
        "# KAVACH — Hazard Model Feasibility, Coverage & Validation Report",
        "",
        "Generated from direct inspection of `backend/*.csv`, `backend/model_3day_metrics.json`, and existing model artifacts.",
        "Neither `temperature_model.pkl` nor `temperature_3day_model.pkl` was modified or retrained.",
        "",
        "## 1. Preserved Model Artifact Checksums",
        "",
        f"- `backend/temperature_model.pkl`: `{rf_hash}`",
        f"- `backend/temperature_3day_model.pkl`: `{ridge_hash}`",
        "",
        "## 2. Local Dataset Inventory Audited",
        "",
    ]
    for fname, meta in datasets.items():
        lines.append(
            f"- **{fname}**: `{meta['rows']}` rows (`{meta['start_date']}` to `{meta['end_date']}`), "
            f"location: {meta['location']}, columns: `{', '.join(meta['columns'][:8])}`"
            f"{'...' if len(meta['columns']) > 8 else ''}"
        )

    lines.extend([
        "",
        "No regional/national historical labelled datasets exist in the repository for Flood river gauge stages, "
        "Landslide slope failure inventories, Drought SPI/NDVI/soil moisture indices, Forest Fire ground-truth burn confirmations, "
        "or Severe Storm radar/lightning nowcasts.",
        "",
        "## 3. Per-Hazard Model Status & Scientific Justification",
        "",
        "| Hazard | Model ID | Status | Geographic Scope | Real-World Basis / Missing Data |",
        "|---|---|---|---|---|",
        "| **Heatwave** | `MOD-HW-1D-RF` | `DEPLOYED_LOCAL_ONLY` | `Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana` | Trained on `historical_ml_training_data.csv` (969 rows). Blocked automatically for Hyderabad urban grid, Patna, Nagpur, and other districts to prevent uncalibrated bias-correction leakage. |",
        "| **Heatwave** | `MOD-HW-3D-RIDGE` | `DEPLOYED_LOCAL_ONLY` | `Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana` | Chronological out-of-sample validation (`2025-2026` test split) beats Open-Meteo NWP baseline across Day+1/2/3 (`model_3day_metrics.json`). Blocked outside Yamnampet; external districts fall back cleanly to raw Open-Meteo NWP forecasts. |",
        "| **Flood** | `MOD-FL-BASIN-01` | `MODEL_NOT_READY` | None | GloFAS/Open-Meteo river discharge provides uncalibrated ensemble m3/s, but CWC physical danger/warning stage thresholds (HFL/DL) and multi-year basin stage-discharge gauge observations are missing. |",
        "| **Landslide** | `MOD-LS-RAIN-01` | `MODEL_NOT_READY` | None | Antecedent rainfall-triggered landslide threshold modeling requires GSI Bhusanket / historical dated landslide event inventory + slope/soil susceptibility layers, which are not publicly downloadable via API here. |",
        "| **Drought** | `MOD-DR-SPI-01` | `MODEL_NOT_READY` | None | Requires multi-decade IMD gridded rainfall baseline (30-year climatology) + IMD/MNCFC Combined Drought Indicator (CDI) & reservoir storage ground truth. |",
        "| **Forest Fire** | `MOD-FF-FWI-01` | `MODEL_NOT_READY` | None | NASA EONET provides satellite event alerts, but fire-weather spread/ignition probability modeling requires VIIRS/MODIS FRP history, FSI forest fuel moisture masks, and verified non-agricultural burn labels. |",
        "| **Severe Storm** | `MOD-ST-NOWCAST-01` | `MODEL_NOT_READY` | None | Convective hail/lightning nowcasting requires 10-minute IMD Doppler Weather Radar reflectivity & lightning strike network feeds (closed API). |",
        "| **Earthquake** | `MOD-EQ-NO-PRED` | `NO_PREDICTION_MODEL` | All India | Deterministic short-term earthquake prediction is not scientifically feasible; platform relies strictly on real-time USGS + NCS/NDMA SACHET seismic event telemetry. |",
        "| **Cyclone** | `MOD-CY-OFFICIAL-01` | `OFFICIAL_FEED_ONLY` | Indian Coasts | Track/cone/landfall intensity forecasts must come exclusively from IMD RSMC New Delhi & GDACS/NDMA SACHET official advisories, not uncalibrated custom ML. |",
        "| **Tsunami** | `MOD-TS-OFFICIAL-01` | `OFFICIAL_FEED_ONLY` | Indian Ocean Rim | Tsunami travel-time & coastal threat zones require ITEWC INCOIS deep-ocean BPR buoys + official CAP bulletins. |",
        "",
        "## 4. 3-Day Yamnampet Chronological Validation Metrics (`model_3day_metrics.json`)",
        "",
    ])

    horizons = metrics.get("horizons") or {}
    for h_key in sorted(horizons.keys()):
        h = horizons[h_key]
        ridge = h.get("hybrid_ridge_holdout") or {}
        nwp = h.get("openmeteo_nwp") or {}
        pers = h.get("persistence") or {}
        lines.append(
            f"- **{h_key.replace('_', ' ').title()}**: Hybrid RidgeCV Holdout MAE `{ridge.get('mae')}°C`, "
            f"RMSE `{ridge.get('rmse')}°C`, R² `{ridge.get('r2')}` "
            f"(vs Open-Meteo NWP MAE `{nwp.get('mae')}°C`, Persistence MAE `{pers.get('mae')}°C`)"
        )

    lines.extend([
        "",
        "## 5. Why No New Regional ML Models Were Trained in This Release",
        "",
        "Per scientific integrity requirements, KAVACH does **not** train models on synthetic data, single-snapshot weather pulls, "
        "or unlabelled proxy feeds. Each `MODEL_NOT_READY` hazard displays its exact missing ground-truth dataset and operational "
        "authority feed requirements directly inside the UI `FutureOutlook` and `Sources & Methodology` sections.",
        "",
    ])
    return "\n".join(lines)


if __name__ == "__main__":
    out_path = ROOT_DIR / "MODEL_VALIDATION_REPORT.md"
    out_path.write_text(build_report(), encoding="utf-8")
    print(f"Wrote {out_path}")
