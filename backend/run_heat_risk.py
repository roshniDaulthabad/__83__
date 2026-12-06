import requests
import math

try:
    from .inference_utils import load_temperature_model, prepare_5day_ml_input
except ImportError:
    from inference_utils import load_temperature_model, prepare_5day_ml_input

# -----------------------------
# LOCATION
# -----------------------------
# Yamnampet, Ghatkesar, Telangana
latitude = 17.4547
longitude = 78.6611

# -----------------------------
# FETCH WEATHER
# -----------------------------
url = "https://api.open-meteo.com/v1/forecast"

params = {
    "latitude": latitude,
    "longitude": longitude,

    # CURRENT WEATHER
    "current": [
        "temperature_2m",
        "relative_humidity_2m",
        "wind_speed_10m",
        "shortwave_radiation"
    ],

    # HOURLY WEATHER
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

# -----------------------------
# LOAD MODEL & PREPARE 5-DAY ML INPUT
# -----------------------------
model, _ = load_temperature_model()
X, latest_5 = prepare_5day_ml_input(data["hourly"], model=model, timezone="Asia/Kolkata")

print("\nLATEST 5 DAYS USED FOR ML")
print("-------------------------")
print(latest_5)

# Predict next-day maximum temperature
predicted_temperature = model.predict(X)[0]

# -----------------------------
# CURRENT WEATHER
# -----------------------------
# Use Open-Meteo's CURRENT data directly.
# Do NOT select the hottest hour from the past 6 days.

current = data["current"]

current_time = current["time"]

ta = float(current["temperature_2m"])
rh = float(current["relative_humidity_2m"])
wind = float(current["wind_speed_10m"])
solar = float(current["shortwave_radiation"])

# -----------------------------
# NATURAL WET-BULB ESTIMATE
# -----------------------------
tnwb = (
    ta * math.atan(
        0.151977 * math.sqrt(rh + 8.313659)
    )
    + math.atan(ta + rh)
    - math.atan(rh - 1.676331)
    + 0.00391838 * rh ** 1.5
    * math.atan(0.023101 * rh)
    - 4.686035
)

# -----------------------------
# GLOBE TEMPERATURE ESTIMATE
# -----------------------------
tg = ta + (0.018 * solar) - (0.3 * wind)

# -----------------------------
# WBGT
# -----------------------------
wbgt_value = (
    0.7 * tnwb
    + 0.2 * tg
    + 0.1 * ta
)

# -----------------------------
# RISK CLASSIFICATION
# -----------------------------
if wbgt_value < 27:
    risk = "LOW"
elif wbgt_value < 29:
    risk = "MODERATE"
elif wbgt_value < 31:
    risk = "HIGH"
else:
    risk = "EXTREME"

# -----------------------------
# FINAL OUTPUT
# -----------------------------
print("\n================================")
print(" UDSS HEAT RISK ENGINE")
print("================================")

print("\nLOCATION")
print("Yamnampet, Ghatkesar, Telangana")

print("\nML PREDICTION")
print("----------------")
print(
    "Predicted next-day maximum temperature:",
    round(predicted_temperature, 2),
    "°C"
)

print("\nCURRENT HEAT CONDITIONS")
print("-----------------------")
print("Time:", current_time)
print("Temperature:", round(ta, 2), "°C")
print("Humidity:", round(rh, 2), "%")
print("Wind:", round(wind, 2), "km/h")
print("Solar Radiation:", round(solar, 2), "W/m²")

print("\nTHERMAL STRESS")
print("----------------")
print("Natural Wet-Bulb:", round(tnwb, 2), "°C")
print("Estimated Globe Temperature:", round(tg, 2), "°C")
print("Estimated WBGT:", round(wbgt_value, 2), "°C")
print("RISK LEVEL:", risk)

print("\n================================")
print(" DECISION ENGINE COMPLETE")
print("================================")