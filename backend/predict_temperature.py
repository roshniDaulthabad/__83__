import requests
import pandas as pd

try:
    from .inference_utils import load_temperature_model, prepare_5day_ml_input
except ImportError:
    from inference_utils import load_temperature_model, prepare_5day_ml_input

# Yamnampet, Ghatkesar, Telangana
latitude = 17.4547
longitude = 78.6611

# Open-Meteo API
url = "https://api.open-meteo.com/v1/forecast"

params = {
    "latitude": latitude,
    "longitude": longitude,
    "hourly": [
        "temperature_2m",
        "relative_humidity_2m",
        "wind_speed_10m",
        "shortwave_radiation"
    ],
    "past_days": 6,
    "forecast_days": 1,
    "timezone": "Asia/Kolkata"
}

response = requests.get(url, params=params)
response.raise_for_status()

data = response.json()

# Load trained model
model, _ = load_temperature_model()

# Prepare validated 5-day ML input in Asia/Kolkata timezone with MJ/m² radiation units
X, latest_5 = prepare_5day_ml_input(data["hourly"], model=model, timezone="Asia/Kolkata")

print("\nLATEST 5 DAYS")
print("-------------")
print(latest_5)

# Predict next day's maximum temperature
prediction = model.predict(X)[0]

print("\nTEMPERATURE PREDICTION")
print("----------------------")
print("Location: Yamnampet, Ghatkesar")
print("Predicted next-day maximum temperature:",
      round(prediction, 2), "°C")