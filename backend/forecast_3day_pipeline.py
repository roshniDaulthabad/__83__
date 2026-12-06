"""Phase 2A 3-day heatwave forecasting pipeline (data layers, features, WBGT, inference)."""

from __future__ import annotations

from datetime import datetime
import json
import logging
import math
from pathlib import Path
from zoneinfo import ZoneInfo

import joblib
import numpy as np
import pandas as pd
import requests

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
MODEL_3DAY_PATH = BASE_DIR / "temperature_3day_model.pkl"
METRICS_3DAY_PATH = BASE_DIR / "model_3day_metrics.json"

LATITUDE = 17.4547
LONGITUDE = 78.6611
LOCATION_NAME = "Yamnampet, Ghatkesar, Telangana"
TIMEZONE = "Asia/Kolkata"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HOURLY_WM2_TO_MJM2 = 0.0036

OBSERVATION_COLS = [
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "relative_humidity_2m_mean",
    "wind_speed_10m_max",
    "shortwave_radiation_sum",
    "precipitation_sum",
]


def calculate_wbgt_and_risk(
    temperature_c: float,
    relative_humidity_pct: float,
    wind_speed_kmh: float,
    solar_radiation_wm2: float,
) -> dict[str, float | str]:
    """Compute outdoor WBGT and risk category using the project's established formulas."""
    ta = float(temperature_c)
    rh = max(0.0, float(relative_humidity_pct))
    wind = float(wind_speed_kmh)
    solar = float(solar_radiation_wm2)

    tnwb = (
        ta * math.atan(0.151977 * math.sqrt(rh + 8.313659))
        + math.atan(ta + rh)
        - math.atan(rh - 1.676331)
        + 0.00391838 * (rh ** 1.5) * math.atan(0.023101 * rh)
        - 4.686035
    )

    globe_temperature = ta + (0.018 * solar) - (0.3 * wind)
    wbgt = 0.7 * tnwb + 0.2 * globe_temperature + 0.1 * ta

    if wbgt < 27:
        risk = "LOW"
    elif wbgt < 29:
        risk = "MODERATE"
    elif wbgt < 31:
        risk = "HIGH"
    else:
        risk = "EXTREME"

    return {
        "natural_wet_bulb": round(tnwb, 2),
        "globe_temperature": round(globe_temperature, 2),
        "wbgt": round(wbgt, 2),
        "risk": risk,
    }


def aggregate_hourly_to_daily_observations(hourly_df: pd.DataFrame) -> pd.DataFrame:
    """Aggregate hourly Open-Meteo data into daily records matching historical units."""
    required = {
        "time",
        "temperature_2m",
        "relative_humidity_2m",
        "wind_speed_10m",
        "shortwave_radiation",
        "precipitation",
    }
    missing = required - set(hourly_df.columns)
    if missing:
        raise ValueError(f"Hourly data missing required columns: {sorted(missing)}")

    df = hourly_df.copy()
    df["time"] = pd.to_datetime(df["time"])
    df["date"] = df["time"].dt.date

    daily = (
        df.groupby("date", as_index=False)
        .agg(
            temperature_2m_max=("temperature_2m", "max"),
            temperature_2m_min=("temperature_2m", "min"),
            temperature_2m_mean=("temperature_2m", "mean"),
            relative_humidity_2m_mean=("relative_humidity_2m", "mean"),
            wind_speed_10m_max=("wind_speed_10m", "max"),
            shortwave_radiation_sum=(
                "shortwave_radiation",
                lambda s: float(s.sum()) * HOURLY_WM2_TO_MJM2,
            ),
            precipitation_sum=("precipitation", "sum"),
        )
        .sort_values("date")
        .reset_index(drop=True)
    )
    return daily


def prepare_recent_completed_days(
    hourly_data: dict | pd.DataFrame,
    timezone: str = TIMEZONE,
    today_date=None,
    min_days: int = 7,
    max_days: int = 14,
) -> pd.DataFrame:
    """Layer 2: Extract validated recent completed daily observations (< today in IST)."""
    hourly = hourly_data.copy() if isinstance(hourly_data, pd.DataFrame) else pd.DataFrame(hourly_data)
    if hourly.empty:
        raise ValueError("Recent hourly observation payload is empty.")

    daily = aggregate_hourly_to_daily_observations(hourly)
    current_date = today_date if today_date is not None else pd.Timestamp.now(tz=timezone).date()

    completed = (
        daily[daily["date"] < current_date]
        .dropna(subset=OBSERVATION_COLS)
        .sort_values("date")
        .reset_index(drop=True)
    )

    recent = completed.tail(max_days).reset_index(drop=True)
    if len(recent) < min_days:
        raise ValueError(
            f"Insufficient completed observation days: got {len(recent)}, need at least {min_days}."
        )
    if recent["date"].duplicated().any():
        raise ValueError("Duplicate dates found in completed observation window.")

    return recent


def build_feature_dict_from_history(
    recent_history: pd.DataFrame,
    target_date,
    nwp_tmax: float | None = None,
) -> dict[str, float]:
    """Build single-row feature dictionary from 7-14 completed days ending at t, for target_date."""
    if len(recent_history) < 7:
        raise ValueError(f"At least 7 completed days are required to compute features, got {len(recent_history)}.")

    hist = recent_history.sort_values("date").reset_index(drop=True)
    n = len(hist)
    latest = hist.iloc[-1]
    features: dict[str, float] = {}

    for lag in range(7):
        row = hist.iloc[n - 1 - lag]
        for col in OBSERVATION_COLS:
            features[f"lag{lag}_{col}"] = float(row[col])

    features["tmax_roll3_mean"] = float(hist["temperature_2m_max"].tail(3).mean())
    features["tmax_roll7_mean"] = float(hist["temperature_2m_max"].tail(7).mean())
    features["tmax_roll14_mean"] = float(hist["temperature_2m_max"].mean())
    features["tmax_roll7_max"] = float(hist["temperature_2m_max"].tail(7).max())
    features["tmax_roll7_min"] = float(hist["temperature_2m_max"].tail(7).min())
    features["tmax_roll14_std"] = float(hist["temperature_2m_max"].std(ddof=0))
    features["tmin_roll7_mean"] = float(hist["temperature_2m_min"].tail(7).mean())
    features["rh_roll7_mean"] = float(hist["relative_humidity_2m_mean"].tail(7).mean())
    features["rh_roll14_mean"] = float(hist["relative_humidity_2m_mean"].mean())
    features["wind_roll7_mean"] = float(hist["wind_speed_10m_max"].tail(7).mean())
    features["solar_roll7_mean"] = float(hist["shortwave_radiation_sum"].tail(7).mean())
    features["precip_roll3_sum"] = float(hist["precipitation_sum"].tail(3).sum())
    features["precip_roll7_sum"] = float(hist["precipitation_sum"].tail(7).sum())
    features["precip_roll14_sum"] = float(hist["precipitation_sum"].sum())
    features["tmax_trend_3d"] = float(latest["temperature_2m_max"] - hist.iloc[-3]["temperature_2m_max"])
    features["tmax_trend_7d"] = float(latest["temperature_2m_max"] - hist["temperature_2m_max"].tail(7).mean())
    features["diurnal_range_0"] = float(latest["temperature_2m_max"] - latest["temperature_2m_min"])

    target_doy = pd.Timestamp(target_date).dayofyear
    features["target_doy_sin"] = float(np.sin(2.0 * np.pi * target_doy / 365.25))
    features["target_doy_cos"] = float(np.cos(2.0 * np.pi * target_doy / 365.25))

    if nwp_tmax is not None:
        features["nwp_forecast_tmax"] = float(nwp_tmax)

    return features


def extract_3day_future_forecast(
    hourly_data: dict | pd.DataFrame,
    today_date=None,
    timezone: str = TIMEZONE,
) -> list[dict]:
    """Layer 3: Extract next 3 forecast days (t+1, t+2, t+3) and compute daily peak WBGT."""
    hourly = hourly_data.copy() if isinstance(hourly_data, pd.DataFrame) else pd.DataFrame(hourly_data)
    required = {
        "time",
        "temperature_2m",
        "relative_humidity_2m",
        "wind_speed_10m",
        "shortwave_radiation",
    }
    missing = required - set(hourly.columns)
    if missing:
        raise ValueError(f"Forecast hourly data missing required columns: {sorted(missing)}")

    hourly["time"] = pd.to_datetime(hourly["time"])
    hourly["date"] = hourly["time"].dt.date
    current_date = today_date if today_date is not None else pd.Timestamp.now(tz=timezone).date()

    records: list[dict] = []
    for horizon in (1, 2, 3):
        target_date = current_date + pd.Timedelta(days=horizon)
        day_df = hourly[hourly["date"] == target_date].dropna(
            subset=["temperature_2m", "relative_humidity_2m", "wind_speed_10m", "shortwave_radiation"]
        ).copy()

        if day_df.empty or len(day_df) < 12:
            raise ValueError(f"Incomplete or unavailable forecast data for {target_date} (Day +{horizon}).")

        wbgt_rows = [
            calculate_wbgt_and_risk(
                row["temperature_2m"],
                row["relative_humidity_2m"],
                row["wind_speed_10m"],
                row["shortwave_radiation"],
            )
            for _, row in day_df.iterrows()
        ]
        day_df["wbgt"] = [r["wbgt"] for r in wbgt_rows]
        day_df["risk"] = [r["risk"] for r in wbgt_rows]
        day_df["natural_wet_bulb"] = [r["natural_wet_bulb"] for r in wbgt_rows]
        day_df["globe_temperature"] = [r["globe_temperature"] for r in wbgt_rows]

        peak_wbgt_row = day_df.loc[day_df["wbgt"].idxmax()]

        records.append({
            "horizon_day": horizon,
            "date": str(target_date),
            "openmeteo_forecast_tmax": round(float(day_df["temperature_2m"].max()), 2),
            "openmeteo_forecast_tmin": round(float(day_df["temperature_2m"].min()), 2),
            "peak_wbgt": round(float(peak_wbgt_row["wbgt"]), 2),
            "peak_wbgt_time": str(peak_wbgt_row["time"]),
            "peak_wbgt_temperature": round(float(peak_wbgt_row["temperature_2m"]), 2),
            "peak_wbgt_humidity": round(float(peak_wbgt_row["relative_humidity_2m"]), 2),
            "peak_wbgt_wind": round(float(peak_wbgt_row["wind_speed_10m"]), 2),
            "peak_wbgt_solar": round(float(peak_wbgt_row["shortwave_radiation"]), 2),
            "natural_wet_bulb": round(float(peak_wbgt_row["natural_wet_bulb"]), 2),
            "globe_temperature": round(float(peak_wbgt_row["globe_temperature"]), 2),
            "risk": str(peak_wbgt_row["risk"]),
        })

    return records


def load_3day_model_bundle(model_path: Path | str = MODEL_3DAY_PATH) -> dict | None:
    """Load the separate Phase 2A 3-day model bundle if present."""
    path = Path(model_path)
    if not path.is_file():
        logger.warning("3-day ML model bundle not found at %s; provisional forecast fallback active.", path)
        return None
    bundle = joblib.load(path)
    return bundle


def generate_3day_heat_forecast(
    model_bundle: dict | None,
    latitude: float = LATITUDE,
    longitude: float = LONGITUDE,
    location_name: str = LOCATION_NAME,
    timeout: int = 15,
    today_date=None,
) -> dict:
    """Fetch Open-Meteo 14-day history + 3-day forecast and produce structured 3-day response."""
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "hourly": [
            "temperature_2m",
            "relative_humidity_2m",
            "wind_speed_10m",
            "shortwave_radiation",
            "precipitation",
        ],
        "past_days": 15,
        "forecast_days": 4,
        "timezone": TIMEZONE,
    }

    response = requests.get(OPEN_METEO_FORECAST_URL, params=params, timeout=timeout)
    response.raise_for_status()
    payload = response.json()

    if "hourly" not in payload or "time" not in payload["hourly"]:
        raise ValueError("Open-Meteo response missing 'hourly' weather data.")

    current_date = today_date if today_date is not None else pd.Timestamp.now(tz=TIMEZONE).date()
    hourly_df = pd.DataFrame(payload["hourly"])

    recent_completed = prepare_recent_completed_days(
        hourly_df,
        timezone=TIMEZONE,
        today_date=current_date,
        min_days=7,
        max_days=14,
    )
    future_days = extract_3day_future_forecast(
        hourly_df,
        today_date=current_date,
        timezone=TIMEZONE,
    )

    ml_available = (
        model_bundle is not None
        and "models" in model_bundle
        and "feature_names" in model_bundle
        and len(recent_completed) >= 7
    )

    forecast_records: list[dict] = []
    for day_info in future_days:
        horizon = day_info["horizon_day"]
        om_tmax = day_info["openmeteo_forecast_tmax"]

        if ml_available and horizon in model_bundle["models"]:
            feat_dict = build_feature_dict_from_history(
                recent_completed,
                target_date=day_info["date"],
                nwp_tmax=om_tmax,
            )
            feature_names = model_bundle["feature_names"]
            X = pd.DataFrame([[feat_dict[col] for col in feature_names]], columns=feature_names)
            if X.isna().any().any():
                raise ValueError(f"Missing values detected in 3-day ML features for Day +{horizon}.")

            ml_tmax = round(float(model_bundle["models"][horizon].predict(X)[0]), 2)
            horizon_metrics = model_bundle.get("validation_metrics", {}).get(str(horizon)) or model_bundle.get("validation_metrics", {}).get(horizon, {})
            mae_val = horizon_metrics.get("mae")
            rmse_val = horizon_metrics.get("rmse")
            confidence = (
                {
                    "validated_mae_c": round(float(mae_val), 2),
                    "validated_rmse_c": round(float(rmse_val), 2),
                    "basis": "Chronological out-of-sample validation (2025-2026)",
                }
                if mae_val is not None and rmse_val is not None
                else None
            )
            prediction_source = model_bundle.get(
                "model_name",
                "Hybrid Direct Multi-Horizon Ridge (Open-Meteo NWP + 14-Day Observations)",
            )
        else:
            ml_tmax = om_tmax
            confidence = None
            prediction_source = "Open-Meteo Provisional Forecast (ML fallback)"

        record = {
            "day": horizon,
            "date": day_info["date"],
            "predicted_max_temperature": ml_tmax,
            "min_temperature": day_info["openmeteo_forecast_tmin"],
            "openmeteo_forecast_max_temperature": om_tmax,
            "peak_wbgt": day_info["peak_wbgt"],
            "peak_wbgt_time": day_info["peak_wbgt_time"],
            "heat_risk_category": day_info["risk"],
            "prediction_source": prediction_source,
            "wbgt_inputs": {
                "temperature": day_info["peak_wbgt_temperature"],
                "humidity": day_info["peak_wbgt_humidity"],
                "wind": day_info["peak_wbgt_wind"],
                "solar_radiation": day_info["peak_wbgt_solar"],
                "natural_wet_bulb": day_info["natural_wet_bulb"],
                "globe_temperature": day_info["globe_temperature"],
                "source": "Open-Meteo Hourly Forecast",
            },
        }
        if confidence is not None:
            record["uncertainty"] = confidence
        forecast_records.append(record)

    return {
        "success": True,
        "location": {
            "name": location_name,
            "latitude": latitude,
            "longitude": longitude,
        },
        "data_source": {
            "observations": "Open-Meteo Recent Completed Days (Asia/Kolkata)",
            "weather_forecast": "Open-Meteo Forecast API",
            "ml_model": model_bundle.get("model_name") if ml_available else "Open-Meteo Provisional Forecast",
            "recent_observation_window": {
                "days_used": int(len(recent_completed)),
                "start_date": str(recent_completed["date"].min()),
                "end_date": str(recent_completed["date"].max()),
            },
        },
        "retrieved_at": datetime.now(ZoneInfo(TIMEZONE)).isoformat(timespec="seconds"),
        "forecast_horizon": 3,
        "forecast": forecast_records,
    }
