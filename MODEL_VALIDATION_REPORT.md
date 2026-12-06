# KAVACH — Hazard Model Feasibility, Coverage & Validation Report

Generated from direct inspection of `backend/*.csv`, `backend/model_3day_metrics.json`, and existing model artifacts.
Neither `temperature_model.pkl` nor `temperature_3day_model.pkl` was modified or retrained.

## 1. Preserved Model Artifact Checksums

- `backend/temperature_model.pkl`: `0EC4DD614E821E22DFA5AC52ED3D0400AEAD1211565402D2783C269480E5878D`
- `backend/temperature_3day_model.pkl`: `A97420DE0DBE8A8C20494A6474865A66441B1A588438344270054FD2FFB45B74`

## 2. Local Dataset Inventory Audited

- **historical_3day_weather.csv**: `4345` rows (`2015-01-01` to `2026-11-23`), location: Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana (17.4547, 78.6611), columns: `date, temperature_2m_max, temperature_2m_min, temperature_2m_mean, relative_humidity_2m_mean, wind_speed_10m_max, shortwave_radiation_sum, precipitation_sum`
- **openmeteo_previous_runs_2022_2026.csv**: `1788` rows (`2022-01-01` to `2026-11-23`), location: Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana (17.4547, 78.6611), columns: `date, om_d1_tmax, om_d2_tmax, om_d3_tmax`
- **historical_ml_training_data.csv**: `969` rows (`None` to `None`), location: Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana (17.4547, 78.6611), columns: `day_1_temperature_2m_max, day_1_temperature_2m_min, day_1_temperature_2m_mean, day_1_relative_humidity_2m_mean, day_1_wind_speed_10m_max, day_1_shortwave_radiation_sum, day_2_temperature_2m_max, day_2_temperature_2m_min`...
- **yamnampet_weather.csv**: `974` rows (`2024-01-01` to `2026-08-31`), location: Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana (17.4547, 78.6611), columns: `time, temperature_2m_max, temperature_2m_min, temperature_2m_mean, relative_humidity_2m_mean, wind_speed_10m_max, shortwave_radiation_sum`

No regional/national historical labelled datasets exist in the repository for Flood river gauge stages, Landslide slope failure inventories, Drought SPI/NDVI/soil moisture indices, Forest Fire ground-truth burn confirmations, or Severe Storm radar/lightning nowcasts.

## 3. Per-Hazard Model Status & Scientific Justification

| Hazard | Model ID | Status | Geographic Scope | Real-World Basis / Missing Data |
|---|---|---|---|---|
| **Heatwave** | `MOD-HW-1D-RF` | `DEPLOYED_LOCAL_ONLY` | `Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana` | Trained on `historical_ml_training_data.csv` (969 rows). Blocked automatically for Hyderabad urban grid, Patna, Nagpur, and other districts to prevent uncalibrated bias-correction leakage. |
| **Heatwave** | `MOD-HW-3D-RIDGE` | `DEPLOYED_LOCAL_ONLY` | `Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana` | Chronological out-of-sample validation (`2025-2026` test split) beats Open-Meteo NWP baseline across Day+1/2/3 (`model_3day_metrics.json`). Blocked outside Yamnampet; external districts fall back cleanly to raw Open-Meteo NWP forecasts. |
| **Flood** | `MOD-FL-BASIN-01` | `MODEL_NOT_READY` | None | GloFAS/Open-Meteo river discharge provides uncalibrated ensemble m3/s, but CWC physical danger/warning stage thresholds (HFL/DL) and multi-year basin stage-discharge gauge observations are missing. |
| **Landslide** | `MOD-LS-RAIN-01` | `MODEL_NOT_READY` | None | Antecedent rainfall-triggered landslide threshold modeling requires GSI Bhusanket / historical dated landslide event inventory + slope/soil susceptibility layers, which are not publicly downloadable via API here. |
| **Drought** | `MOD-DR-SPI-01` | `MODEL_NOT_READY` | None | Requires multi-decade IMD gridded rainfall baseline (30-year climatology) + IMD/MNCFC Combined Drought Indicator (CDI) & reservoir storage ground truth. |
| **Forest Fire** | `MOD-FF-FWI-01` | `MODEL_NOT_READY` | None | NASA EONET provides satellite event alerts, but fire-weather spread/ignition probability modeling requires VIIRS/MODIS FRP history, FSI forest fuel moisture masks, and verified non-agricultural burn labels. |
| **Severe Storm** | `MOD-ST-NOWCAST-01` | `MODEL_NOT_READY` | None | Convective hail/lightning nowcasting requires 10-minute IMD Doppler Weather Radar reflectivity & lightning strike network feeds (closed API). |
| **Earthquake** | `MOD-EQ-NO-PRED` | `NO_PREDICTION_MODEL` | All India | Deterministic short-term earthquake prediction is not scientifically feasible; platform relies strictly on real-time USGS + NCS/NDMA SACHET seismic event telemetry. |
| **Cyclone** | `MOD-CY-OFFICIAL-01` | `OFFICIAL_FEED_ONLY` | Indian Coasts | Track/cone/landfall intensity forecasts must come exclusively from IMD RSMC New Delhi & GDACS/NDMA SACHET official advisories, not uncalibrated custom ML. |
| **Tsunami** | `MOD-TS-OFFICIAL-01` | `OFFICIAL_FEED_ONLY` | Indian Ocean Rim | Tsunami travel-time & coastal threat zones require ITEWC INCOIS deep-ocean BPR buoys + official CAP bulletins. |

## 4. 3-Day Yamnampet Chronological Validation Metrics (`model_3day_metrics.json`)

- **Day 1**: Hybrid RidgeCV Holdout MAE `0.8066°C`, RMSE `1.0523°C`, R² `0.8932` (vs Open-Meteo NWP MAE `0.8086°C`, Persistence MAE `1.2206°C`)
- **Day 2**: Hybrid RidgeCV Holdout MAE `0.9065°C`, RMSE `1.1933°C`, R² `0.8625` (vs Open-Meteo NWP MAE `0.92°C`, Persistence MAE `1.4157°C`)
- **Day 3**: Hybrid RidgeCV Holdout MAE `1.0054°C`, RMSE `1.2916°C`, R² `0.8387` (vs Open-Meteo NWP MAE `1.0424°C`, Persistence MAE `1.5106°C`)

## 5. Why No New Regional ML Models Were Trained in This Release

Per scientific integrity requirements, KAVACH does **not** train models on synthetic data, single-snapshot weather pulls, or unlabelled proxy feeds. Each `MODEL_NOT_READY` hazard displays its exact missing ground-truth dataset and operational authority feed requirements directly inside the UI `FutureOutlook` and `Sources & Methodology` sections.
