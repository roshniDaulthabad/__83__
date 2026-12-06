"""Automated validation tests for Phase 2A 3-day heatwave forecasting."""

from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd
import requests

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import api  # noqa: E402
import forecast_3day_pipeline as f3d  # noqa: E402

EXPECTED_PHASE1_MODEL_SHA256 = "0EC4DD614E821E22DFA5AC52ED3D0400AEAD1211565402D2783C269480E5878D"


def _make_mock_open_meteo_3day_payload(today_ist):
    """Build synthetic 15 past days + today + 3 forecast days (19 days * 24 hours)."""
    start_day = today_ist - pd.Timedelta(days=15)
    times = pd.date_range(start=pd.Timestamp(start_day), periods=19 * 24, freq="h")

    temps, rhs, winds, solars, precips = [], [], [], [], []
    for ts in times:
        day_offset = (ts.date() - start_day).days
        hour = ts.hour
        # Make Day 1..3 progressively warmer so WBGT and risk tiers can be verified cleanly
        future_boost = max(0, day_offset - 15) * 3.0
        diurnal = 8.0 if 12 <= hour <= 15 else 0.0
        temps.append(22.0 + diurnal + future_boost + (day_offset % 3) * 0.4)
        rhs.append(55.0 + (2.0 if day_offset >= 17 else 0.0))
        winds.append(10.0)
        solars.append(500.0 if 6 <= hour < 18 else 0.0)
        precips.append(0.0)

    return {
        "current": {
            "time": f"{today_ist}T14:00",
            "temperature_2m": 31.0,
            "relative_humidity_2m": 55.0,
            "wind_speed_10m": 10.0,
            "shortwave_radiation": 500.0,
        },
        "hourly": {
            "time": [ts.strftime("%Y-%m-%dT%H:%M") for ts in times],
            "temperature_2m": temps,
            "relative_humidity_2m": rhs,
            "wind_speed_10m": winds,
            "shortwave_radiation": solars,
            "precipitation": precips,
        },
    }


class TestPhase2APipeline(unittest.TestCase):
    def test_1_historical_dataset_integrity(self):
        hist_path = BACKEND_DIR / "historical_3day_weather.csv"
        self.assertTrue(hist_path.is_file())
        df = pd.read_csv(hist_path)
        self.assertGreaterEqual(len(df), 365 * 5)
        self.assertEqual(int(df.isna().sum().sum()), 0)
        dates = pd.to_datetime(df["date"]).dt.date
        self.assertFalse(dates.duplicated().any())
        self.assertTrue((df["temperature_2m_min"] <= df["temperature_2m_max"]).all())
        self.assertTrue(((df["relative_humidity_2m_mean"] >= 0) & (df["relative_humidity_2m_mean"] <= 100)).all())
        self.assertTrue((df["shortwave_radiation_sum"] >= 0).all())
        self.assertTrue((df["precipitation_sum"] >= 0).all())

    def test_2_and_3_recent_completed_days_and_ist_timezone(self):
        today_ist = pd.Timestamp.now(tz="Asia/Kolkata").date()
        payload = _make_mock_open_meteo_3day_payload(today_ist)
        recent = f3d.prepare_recent_completed_days(
            payload["hourly"],
            timezone="Asia/Kolkata",
            today_date=today_ist,
            min_days=7,
            max_days=14,
        )
        self.assertEqual(len(recent), 14)
        self.assertTrue((recent["date"] < today_ist).all())
        self.assertEqual(recent["date"].iloc[-1], today_ist - pd.Timedelta(days=1))
        # 12 hours * 500 W/m^2 = 6000 -> 6000 * 0.0036 = 21.6 MJ/m^2
        self.assertAlmostEqual(float(recent["shortwave_radiation_sum"].iloc[-1]), 21.6, places=6)

    def test_4_future_forecast_dates(self):
        today_ist = pd.Timestamp.now(tz="Asia/Kolkata").date()
        payload = _make_mock_open_meteo_3day_payload(today_ist)
        future = f3d.extract_3day_future_forecast(payload["hourly"], today_date=today_ist)
        self.assertEqual(len(future), 3)
        expected_dates = [str(today_ist + pd.Timedelta(days=h)) for h in (1, 2, 3)]
        self.assertEqual([d["date"] for d in future], expected_dates)
        self.assertEqual([d["horizon_day"] for d in future], [1, 2, 3])

    def test_5_missing_and_invalid_weather_data(self):
        today_ist = pd.Timestamp.now(tz="Asia/Kolkata").date()
        payload = _make_mock_open_meteo_3day_payload(today_ist)

        # Missing required column
        bad_df = pd.DataFrame(payload["hourly"]).drop(columns=["precipitation"])
        with self.assertRaises(ValueError):
            f3d.prepare_recent_completed_days(bad_df, today_date=today_ist)

        # Truncated future horizon (missing Day +3)
        truncated = pd.DataFrame(payload["hourly"])
        day3_str = str(today_ist + pd.Timedelta(days=3))
        truncated = truncated[~truncated["time"].str.startswith(day3_str)]
        with self.assertRaises(ValueError):
            f3d.extract_3day_future_forecast(truncated, today_date=today_ist)

    def test_6_and_7_three_day_output_structure_and_ordering(self):
        today_ist = pd.Timestamp.now(tz="Asia/Kolkata").date()
        payload = _make_mock_open_meteo_3day_payload(today_ist)
        mock_resp = MagicMock()
        mock_resp.json.return_value = payload
        mock_resp.raise_for_status.return_value = None

        with patch("forecast_3day_pipeline.requests.get", return_value=mock_resp):
            client = api.app.test_client()
            resp = client.get("/api/heat-forecast")

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(body["forecast_horizon"], 3)
        self.assertIn("data_source", body)
        self.assertIn("retrieved_at", body)
        self.assertEqual(len(body["forecast"]), 3)
        self.assertEqual([r["day"] for r in body["forecast"]], [1, 2, 3])

        expected_dates = [str(today_ist + pd.Timedelta(days=h)) for h in (1, 2, 3)]
        self.assertEqual([r["date"] for r in body["forecast"]], expected_dates)

        required_fields = {
            "day",
            "date",
            "predicted_max_temperature",
            "min_temperature",
            "openmeteo_forecast_max_temperature",
            "peak_wbgt",
            "peak_wbgt_time",
            "heat_risk_category",
            "prediction_source",
        }
        for rec in body["forecast"]:
            self.assertTrue(required_fields.issubset(rec.keys()))
            self.assertIn(rec["heat_risk_category"], {"LOW", "MODERATE", "HIGH", "EXTREME"})

    def test_8_wbgt_calculation_and_risk_thresholds(self):
        low = f3d.calculate_wbgt_and_risk(24.0, 50.0, 10.0, 200.0)
        self.assertLess(low["wbgt"], 27.0)
        self.assertEqual(low["risk"], "LOW")

        moderate = f3d.calculate_wbgt_and_risk(32.0, 55.0, 8.0, 400.0)
        self.assertGreaterEqual(moderate["wbgt"], 27.0)
        self.assertLess(moderate["wbgt"], 29.0)
        self.assertEqual(moderate["risk"], "MODERATE")

        high = f3d.calculate_wbgt_and_risk(34.0, 55.0, 6.0, 500.0)
        self.assertGreaterEqual(high["wbgt"], 29.0)
        self.assertLess(high["wbgt"], 31.0)
        self.assertEqual(high["risk"], "HIGH")

        extreme = f3d.calculate_wbgt_and_risk(39.0, 55.0, 4.0, 750.0)
        self.assertGreaterEqual(extreme["wbgt"], 31.0)
        self.assertEqual(extreme["risk"], "EXTREME")

    def test_9_api_error_handling_and_provisional_fallback(self):
        client = api.app.test_client()

        with patch("forecast_3day_pipeline.requests.get", side_effect=requests.Timeout("Open-Meteo timeout")):
            resp = client.get("/api/heat-forecast")
        self.assertEqual(resp.status_code, 502)
        self.assertFalse(resp.get_json()["success"])

        # Fallback to provisional Open-Meteo forecast if 3-day ML bundle is unavailable
        today_ist = pd.Timestamp.now(tz="Asia/Kolkata").date()
        payload = _make_mock_open_meteo_3day_payload(today_ist)
        mock_resp = MagicMock()
        mock_resp.json.return_value = payload
        mock_resp.raise_for_status.return_value = None

        with patch.object(api, "MODEL_3DAY_BUNDLE", None), patch(
            "forecast_3day_pipeline.requests.get", return_value=mock_resp
        ):
            resp_fb = client.get("/api/heat-forecast")
        self.assertEqual(resp_fb.status_code, 200)
        fb_body = resp_fb.get_json()
        for rec in fb_body["forecast"]:
            self.assertEqual(rec["predicted_max_temperature"], rec["openmeteo_forecast_max_temperature"])
            self.assertIn("Provisional", rec["prediction_source"])

    def test_10_heat_risk_backward_compatibility(self):
        today_ist = pd.Timestamp.now(tz="Asia/Kolkata").date()
        payload = _make_mock_open_meteo_3day_payload(today_ist)
        mock_resp = MagicMock()
        mock_resp.json.return_value = payload
        mock_resp.raise_for_status.return_value = None

        with patch("api.requests.get", return_value=mock_resp):
            client = api.app.test_client()
            resp = client.get("/api/heat-risk")

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(
            set(body.keys()),
            {"success", "location", "current", "prediction", "forecast", "thermal_stress"},
        )

    def test_12_phase1_model_integrity_unchanged(self):
        model_path = BACKEND_DIR / "temperature_model.pkl"
        digest = hashlib.sha256(model_path.read_bytes()).hexdigest().upper()
        self.assertEqual(digest, EXPECTED_PHASE1_MODEL_SHA256)


if __name__ == "__main__":
    unittest.main(verbosity=2)
