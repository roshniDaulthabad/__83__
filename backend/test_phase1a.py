"""Validation tests for Phase 1A heatwave prediction pipeline fixes."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch
import warnings

import pandas as pd

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import api  # noqa: E402
import inference_utils  # noqa: E402


def _make_synthetic_open_meteo_payload(today_kolkata):
    """Create 8 days (6 past + today + tomorrow) of deterministic hourly weather."""
    start_day = today_kolkata - pd.Timedelta(days=6)
    times = pd.date_range(
        start=pd.Timestamp(start_day),
        periods=8 * 24,
        freq="h",
    )
    temps = []
    hums = []
    winds = []
    solars = []
    for idx, ts in enumerate(times):
        day_offset = (ts.date() - start_day).days
        hour = ts.hour
        temps.append(20.0 + day_offset * 0.5 + (8.0 if 12 <= hour <= 15 else 0.0))
        hums.append(60.0 - day_offset)
        winds.append(10.0 + (hour % 6))
        # 12 daytime hours at 400 W/m^2 = 4800 W/m^2*h = 17.28 MJ/m^2/day
        solars.append(400.0 if 6 <= hour < 18 else 0.0)

    return {
        "current": {
            "time": f"{today_kolkata}T14:00",
            "temperature_2m": 31.0,
            "relative_humidity_2m": 50.0,
            "wind_speed_10m": 12.0,
            "shortwave_radiation": 400.0,
        },
        "hourly": {
            "time": [ts.strftime("%Y-%m-%dT%H:%M") for ts in times],
            "temperature_2m": temps,
            "relative_humidity_2m": hums,
            "wind_speed_10m": winds,
            "shortwave_radiation": solars,
        },
    }


class TestPhase1APipeline(unittest.TestCase):
    def test_model_loaded_once_at_startup_and_version_aligned(self):
        self.assertIsNotNone(api.MODEL)
        self.assertEqual(api.MODEL_COMPATIBILITY["installed_sklearn_version"], "1.9.1")
        self.assertEqual(api.MODEL_COMPATIBILITY["saved_sklearn_versions"], ["1.9.1"])
        self.assertTrue(api.MODEL_COMPATIBILITY["is_compatible"])
        self.assertFalse(api.MODEL_COMPATIBILITY["retraining_recommended"])

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            _, compat = inference_utils.load_temperature_model()
        self.assertEqual(len(caught), 0, f"Unexpected warnings on model load: {[str(w.message) for w in caught]}")
        self.assertTrue(compat["is_compatible"])
        self.assertFalse(compat["retraining_recommended"])

    def test_model_loads_regardless_of_cwd(self):
        parent_dir = str(BACKEND_DIR.parent.parent)
        cmd = [
            sys.executable,
            "-c",
            (
                f"import sys; sys.path.insert(0, r'{BACKEND_DIR}'); "
                "import inference_utils; m, c = inference_utils.load_temperature_model(); "
                "print(m.n_features_in_, len(c['saved_sklearn_versions']))"
            ),
        ]
        result = subprocess.run(cmd, cwd=parent_dir, capture_output=True, text=True, check=True)
        self.assertIn("30 1", result.stdout)

    def test_feature_count_names_order_units_and_5day_window(self):
        today = pd.Timestamp.now(tz="Asia/Kolkata").date()
        payload = _make_synthetic_open_meteo_payload(today)

        X, latest_5 = inference_utils.prepare_5day_ml_input(
            payload["hourly"],
            model=api.MODEL,
            timezone="Asia/Kolkata",
            today_date=today,
        )

        # Feature count, names, exact ordering, and zero NaNs
        self.assertEqual(X.shape, (1, 30))
        self.assertEqual(list(X.columns), inference_utils.EXPECTED_FEATURE_NAMES)
        self.assertEqual(list(X.columns), list(api.MODEL.feature_names_in_))
        self.assertFalse(X.isna().any().any())

        # Five latest completed days strictly < today in chronological order
        expected_dates = [today - pd.Timedelta(days=d) for d in range(5, 0, -1)]
        self.assertEqual(list(latest_5["date"]), expected_dates)

        # Solar radiation units: 12 * 400 W/m^2 = 4800 -> 4800 * 0.0036 = 17.28 MJ/m^2
        for day in range(1, 6):
            self.assertAlmostEqual(
                X.loc[0, f"day_{day}_shortwave_radiation_sum"],
                17.28,
                places=6,
            )

        # Prediction output sanity
        pred = float(api.MODEL.predict(X)[0])
        self.assertTrue(10.0 <= pred <= 55.0)

    def test_missing_values_and_insufficient_days_raise(self):
        today = pd.Timestamp.now(tz="Asia/Kolkata").date()
        payload = _make_synthetic_open_meteo_payload(today)
        bad_hourly = pd.DataFrame(payload["hourly"])
        bad_hourly.loc[bad_hourly["time"].str.startswith(str(today - pd.Timedelta(days=1))), "temperature_2m"] = float("nan")

        with self.assertRaises(ValueError):
            inference_utils.prepare_5day_ml_input(bad_hourly, model=api.MODEL, today_date=today)

        short_hourly = pd.DataFrame(payload["hourly"]).tail(48)
        with self.assertRaises(ValueError):
            inference_utils.prepare_5day_ml_input(short_hourly, model=api.MODEL, today_date=today)

    def test_api_heat_risk_does_not_reload_model_and_returns_expected_schema(self):
        today = pd.Timestamp.now(tz="Asia/Kolkata").date()
        payload = _make_synthetic_open_meteo_payload(today)
        mock_resp = MagicMock()
        mock_resp.json.return_value = payload
        mock_resp.raise_for_status.return_value = None

        with patch("api.requests.get", return_value=mock_resp), patch(
            "inference_utils.joblib.load", side_effect=AssertionError("Model reloaded during request!")
        ):
            client = api.app.test_client()
            resp = client.get("/api/heat-risk")

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(set(body.keys()), {"success", "location", "current", "prediction", "forecast", "thermal_stress"})
        self.assertEqual(body["prediction"]["date"], str(today + pd.Timedelta(days=1)))
        self.assertIsInstance(body["prediction"]["temperature"], float)


if __name__ == "__main__":
    unittest.main(verbosity=2)
