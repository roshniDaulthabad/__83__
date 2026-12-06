"""Shared utilities for reliable ML temperature inference in UDSS."""

from __future__ import annotations

import logging
from pathlib import Path
import re
import warnings

import joblib
import pandas as pd
import sklearn

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_MODEL_PATH = BASE_DIR / "temperature_model.pkl"
TIMEZONE = "Asia/Kolkata"

# Open-Meteo hourly shortwave_radiation is in W/m^2; daily training data
# (shortwave_radiation_sum) is in MJ/m^2. Over a 1-hour step:
# 1 W/m^2 * 3600 s / 1e6 J/MJ = 0.0036 MJ/m^2.
HOURLY_WM2_TO_MJM2 = 0.0036

DAILY_FEATURES = [
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "relative_humidity_2m_mean",
    "wind_speed_10m_max",
    "shortwave_radiation_sum",
]

EXPECTED_FEATURE_NAMES = [
    f"day_{day + 1}_{feature}"
    for day in range(5)
    for feature in DAILY_FEATURES
]

_VERSION_RE = re.compile(r"from version ([^\s]+) when using version ([^\s.]+(?:\.[^\s.]+)*)")


def load_temperature_model(model_path: str | Path | None = None):
    """Load the trained Random Forest model and report sklearn version compatibility.

    Returns:
        tuple: (model, compatibility_info dict)
    """
    resolved_path = Path(model_path) if model_path is not None else DEFAULT_MODEL_PATH
    if not resolved_path.is_file():
        raise FileNotFoundError(f"Trained model not found at: {resolved_path}")

    installed_version = sklearn.__version__
    saved_versions: set[str] = set()
    unique_warnings: list[warnings.WarningMessage] = []
    seen_messages: set[str] = set()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        model = joblib.load(resolved_path)

    for warning_item in caught:
        msg = str(warning_item.message)
        match = _VERSION_RE.search(msg)
        if match:
            saved_versions.add(match.group(1))
        if msg not in seen_messages:
            seen_messages.add(msg)
            unique_warnings.append(warning_item)

    # Re-emit unique compatibility/load warnings so they are never silently ignored.
    for warning_item in unique_warnings:
        warnings.warn(
            warning_item.message,
            category=warning_item.category,
            stacklevel=2,
        )

    is_compatible = len(saved_versions) == 0 or saved_versions == {installed_version}
    compatibility_info = {
        "model_path": str(resolved_path),
        "installed_sklearn_version": installed_version,
        "saved_sklearn_versions": sorted(saved_versions) if saved_versions else [installed_version],
        "is_compatible": is_compatible,
        "retraining_recommended": not is_compatible,
    }

    if not is_compatible:
        logger.warning(
            "scikit-learn version mismatch detected when loading %s: "
            "saved with %s, running %s. Retraining under %s (or aligning runtime version) "
            "is recommended.",
            resolved_path,
            ", ".join(compatibility_info["saved_sklearn_versions"]),
            installed_version,
            installed_version,
        )

    return model, compatibility_info


def aggregate_daily_weather(hourly_data: dict | pd.DataFrame) -> pd.DataFrame:
    """Aggregate Open-Meteo hourly weather records into daily ML summary features.

    Converts hourly shortwave_radiation (W/m^2) sum to MJ/m^2 using factor 0.0036.
    """
    hourly = hourly_data.copy() if isinstance(hourly_data, pd.DataFrame) else pd.DataFrame(hourly_data)
    if hourly.empty:
        raise ValueError("Hourly weather data is empty.")

    required_cols = {
        "time",
        "temperature_2m",
        "relative_humidity_2m",
        "wind_speed_10m",
        "shortwave_radiation",
    }
    missing_cols = required_cols - set(hourly.columns)
    if missing_cols:
        raise ValueError(f"Hourly weather data missing required columns: {sorted(missing_cols)}")

    hourly["time"] = pd.to_datetime(hourly["time"])
    hourly["date"] = hourly["time"].dt.date

    daily = (
        hourly.groupby("date", as_index=False)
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
        )
        .sort_values("date")
        .reset_index(drop=True)
    )
    return daily


def prepare_5day_ml_input(
    hourly_data: dict | pd.DataFrame,
    model=None,
    timezone: str = TIMEZONE,
    today_date=None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build and validate the 1x30 feature DataFrame from the 5 latest completed days.

    Args:
        hourly_data: Hourly Open-Meteo payload dict or DataFrame.
        model: Optional fitted estimator; when provided and exposing `feature_names_in_`,
            feature count, names, and exact order are validated against it.
        timezone: IANA timezone used to determine completed days (default Asia/Kolkata).
        today_date: Optional `datetime.date` override for deterministic testing.

    Returns:
        tuple: (X DataFrame of shape (1, 30), latest_5 DataFrame of shape (5, 7))
    """
    daily_history = aggregate_daily_weather(hourly_data)

    current_date = today_date if today_date is not None else pd.Timestamp.now(tz=timezone).date()
    completed_days = (
        daily_history[daily_history["date"] < current_date]
        .sort_values("date")
        .reset_index(drop=True)
    )

    latest_5 = completed_days.tail(5).reset_index(drop=True)
    if len(latest_5) < 5:
        raise ValueError("Not enough completed days for ML prediction.")

    input_data: dict[str, float] = {}
    for day in range(5):
        row = latest_5.iloc[day]
        for feature in DAILY_FEATURES:
            input_data[f"day_{day + 1}_{feature}"] = float(row[feature])

    X = pd.DataFrame([input_data], columns=EXPECTED_FEATURE_NAMES)

    if len(X.columns) != 30:
        raise ValueError(f"Expected 30 ML features, got {len(X.columns)}.")

    if list(X.columns) != EXPECTED_FEATURE_NAMES:
        raise ValueError("Inference feature names or ordering do not match expected schema.")

    if model is not None and hasattr(model, "feature_names_in_"):
        model_features = list(model.feature_names_in_)
        if list(X.columns) != model_features:
            raise ValueError(
                f"Inference features {list(X.columns)} do not match model features {model_features}."
            )

    if X.isna().any().any():
        na_cols = [col for col in X.columns if X[col].isna().any()]
        raise ValueError(f"Missing (NaN) values found in ML input features: {na_cols}")

    return X, latest_5
