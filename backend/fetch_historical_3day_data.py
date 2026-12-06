"""Retrieve and validate Layer 1 historical daily weather observations for 3-day modeling.

Fetches multi-year daily observations from Open-Meteo Historical Weather API
(ERA5/reanalysis archive) without modifying existing Phase 1 datasets or models.
"""

from __future__ import annotations

from pathlib import Path
import pandas as pd
import requests

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_CSV = BASE_DIR / "historical_3day_weather.csv"

LATITUDE = 17.4547
LONGITUDE = 78.6611
TIMEZONE = "Asia/Kolkata"
START_DATE = "2015-01-01"

DAILY_VARIABLES = [
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "relative_humidity_2m_mean",
    "wind_speed_10m_max",
    "shortwave_radiation_sum",
    "precipitation_sum",
]


def fetch_and_validate_historical_weather(
    start_date: str = START_DATE,
    end_date: str | None = None,
    output_path: Path = OUTPUT_CSV,
) -> pd.DataFrame:
    """Fetch historical daily weather from Open-Meteo Archive API and validate quality."""
    if end_date is None:
        yesterday = pd.Timestamp.now(tz=TIMEZONE).date() - pd.Timedelta(days=1)
        end_date = str(yesterday)

    url = "https://archive-api.open-meteo.com/v1/archive"
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "start_date": start_date,
        "end_date": end_date,
        "daily": DAILY_VARIABLES,
        "timezone": TIMEZONE,
    }

    response = requests.get(url, params=params, timeout=30)
    response.raise_for_status()
    payload = response.json()

    if "daily" not in payload or "time" not in payload["daily"]:
        raise ValueError("Open-Meteo Archive API response missing 'daily' payload.")

    df = pd.DataFrame(payload["daily"])
    df["date"] = pd.to_datetime(df["time"]).dt.date
    df = df.drop(columns=["time"]).sort_values("date").reset_index(drop=True)

    # Trim trailing incomplete days if archive lags by 1-2 days
    df = df.dropna(subset=DAILY_VARIABLES).reset_index(drop=True)

    # Validation checks
    if df.empty:
        raise ValueError("Validated historical dataset is empty.")

    if df["date"].duplicated().any():
        dup_count = int(df["date"].duplicated().sum())
        raise ValueError(f"Found {dup_count} duplicate dates in historical dataset.")

    # Check continuous daily date coverage
    expected_dates = pd.date_range(start=df["date"].min(), end=df["date"].max(), freq="D").date
    missing_dates = sorted(set(expected_dates) - set(df["date"]))
    if missing_dates:
        raise ValueError(f"Missing {len(missing_dates)} dates in historical dataset, first: {missing_dates[:5]}")

    # Unit & physical consistency checks
    if (df["temperature_2m_min"] > df["temperature_2m_max"]).any():
        raise ValueError("Physical inconsistency: temperature_2m_min > temperature_2m_max.")
    if ((df["relative_humidity_2m_mean"] < 0) | (df["relative_humidity_2m_mean"] > 100)).any():
        raise ValueError("Invalid relative_humidity_2m_mean outside [0, 100].")
    if (df["wind_speed_10m_max"] < 0).any():
        raise ValueError("Invalid negative wind_speed_10m_max.")
    if (df["shortwave_radiation_sum"] < 0).any():
        raise ValueError("Invalid negative shortwave_radiation_sum.")
    if (df["precipitation_sum"] < 0).any():
        raise ValueError("Invalid negative precipitation_sum.")

    units = payload.get("daily_units", {})
    if units.get("shortwave_radiation_sum") != "MJ/m²":
        raise ValueError(f"Unexpected shortwave_radiation_sum unit: {units.get('shortwave_radiation_sum')}")

    cols = ["date"] + DAILY_VARIABLES
    df = df[cols]
    df.to_csv(output_path, index=False)
    return df


if __name__ == "__main__":
    hist_df = fetch_and_validate_historical_weather()
    print(f"Saved: {OUTPUT_CSV}")
    print(f"Rows: {len(hist_df)} | Date range: {hist_df['date'].min()} to {hist_df['date'].max()}")
    print("Null count:", int(hist_df.isna().sum().sum()))
    print(hist_df.describe().T[["min", "mean", "max"]].round(2))
