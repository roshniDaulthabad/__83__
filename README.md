# KAVACH — National Multi-Hazard Intelligence & Response Platform

> **ONE NATION. ONE VIEW. COORDINATED RESPONSE.**  
> *Understand Risk. Prepare Early. Coordinate Action.*  
> India-focused Multi-Hazard Disaster Intelligence, Prevention, Operational Alerting, and Response Coordination Platform (default thermal ML calibration site: **Yamnampet, Ghatkesar, Telangana**, `17.4547, 78.6611`, `Asia/Kolkata`).

KAVACH unifies validated heatwave predictive modelling (`temperature_model.pkl`, `temperature_3day_model.pkl`), automated multi-hazard ingestion across **9 tracked hazards** (`Heatwave`, `Flood`, `Cyclone`, `Earthquake`, `Landslide`, `Drought`, `Forest Fire`, `Severe Storm`, `Tsunami`), interactive Indian ADM1/ADM2 geospatial boundary verification, dedicated per-hazard intelligence & preparedness pages, an audited **Authority Action Implementation Tracker**, and role-based emergency operations workflows.

---

## 1. Capability Status Matrix (Strict Honesty)

| Capability | Status | Details |
|---|---|---|
| KAVACH Brand & Vector Identity (`public/brand/*`) | **Implemented & Verified** | GeoBoundaries `IND-ADM1` India silhouette combined with protective shield, intelligence nodes, and restrained tricolour ribbons (`kavach-logo.svg`, `kavach-mark.svg`, `kavach-logo-white.svg`, `kavach-favicon.svg`) |
| National Multi-Hazard Overview (`/`) | **Implemented & Tested** | National KPI metrics, 9 clickable primary hazard cards (`Heatwave` through `Tsunami`), explicit `LIVE` / `STALE DATA` / `DATA UNAVAILABLE` / `SOURCE NOT CONFIGURED` states, Leaflet India GIS map, recent ingested events |
| Dedicated Hazard Intelligence Pages (`/hazards/<slug>`) | **Implemented & Tested** | Sections A–F: Hazard Overview, Current Conditions & Sources, Future Conditions & Limitations (1–3 day Heatwave ML vs explicit non-prediction disclosure for Earthquake/Cyclone/etc.), Risk & Impact, 4-phase Prevention Guidance, Recommended Actions + Tracked Implementation |
| Authority Implementation Tracker (`/api/authority-actions*`) | **Implemented & Tested** | DB-persisted v5 tables (`authority_actions`, `authority_action_history`), department-scoped RBAC, append-only audit trail, strict separation between advisory recommendations, `Administrator Recorded`, `Evidence Submitted`, `Officer Verified`, and `Official Source Confirmed` |
| Live current weather & WBGT (`/api/heat-risk`, optional `?location_id=`) | **Implemented & Preserved** | Real-time Open-Meteo telemetry + Stull WBGT across Indian monitoring sites (`model_location_match` disclosed explicitly) |
| 1-Day ML Max Temp (`/api/heat-risk`) | **Implemented & Preserved** | `RandomForestRegressor` (`temperature_model.pkl`, 30 features, SHA-256 unchanged) |
| 3-Day Heatwave Forecast (`/api/heat-forecast`) | **Implemented & Preserved** | Direct multi-horizon Hybrid `RidgeCV` (`temperature_3day_model.pkl`) + Open-Meteo 3-day peak WBGT |
| Multi-Hazard Data Ingestion & Scheduler | **Implemented & Live-Tested** | Background SQLite-lease scheduler (`backend/scheduler.py`) with exponential backoff, per-source toggle & interval controls, deduplication, expiry/staleness, cross-source correlation |
| India Multi-Hazard GIS Map (`NationalOverview`) | **Implemented (Frontend + Backend)** | Interactive `leaflet` + OpenStreetMap India map backed by GeoBoundaries `IND-ADM1` (36 states/UTs) and `IND-ADM2` (735 districts) |
| Alerts, Incidents, Resources, Tasks, Field Reports & Notifications | **Implemented & Tested** | Role-scoped operational workflows grouped cleanly into the 7 KAVACH navigation sections |
| Credentialed Official Feeds (IMD, FIRMS, CWC, INCOIS, NCS, FSI) | **Adapters Implemented (`NOT_CONFIGURED`)** | Credentialed adapters check env vars and honestly report `NOT_CONFIGURED` until official API keys are configured |

---

## 2. Starting & Developing Locally (Windows CMD / PowerShell)

### Prerequisites
- Python `3.13` (tested on `3.13.5`)
- Node.js & npm (Vite `8.3.0`, React `19.2.8`, Leaflet)

### Backend (`http://127.0.0.1:5000`)
```cmd
cd C:\Users\SHEKAR\Prototype(s)\UDSS
pip install -r backend\requirements.txt
python backend\api.py
```

### Frontend (`http://localhost:5173`)
```cmd
cd C:\Users\SHEKAR\Prototype(s)\UDSS
npm.cmd install
npm.cmd run dev
```

First-time admin bootstrap on an empty database:
```cmd
python backend\bootstrap_admin.py
```

---

## 3. Navigation & Application Routes

1. `/` — **Overview**: National KAVACH situational dashboard, 9 primary clickable Hazard Cards, National India GIS map, recent events, coordination queue snapshot.
2. `/hazards/<slug>` — **Hazard Intelligence**: `heatwave`, `flood`, `cyclone`, `earthquake`, `landslide`, `drought`, `forest-fire`, `severe-storm`, `tsunami`.
3. `/alerts-incidents` — **Alerts & Incidents**: Unified Alert Centre (Admin / DMO) + Incident Management Desk.
4. `/response` — **Response Operations**: Emergency Resource Registry & Inter-Department Task Coordination.
5. `/field-reports` — **Field Reports**: Field observation submissions & verified evidence attachments.
6. `/notifications` — **Notifications**: In-app inbox, channel preferences, and adapter delivery audit ledger.
7. `/admin` — **Administration** (`ADMIN` / `DISASTER_MANAGEMENT_OFFICER`): Source health/ingestion controls, regional summary audit, RBAC user management.
8. `/brand-preview` — **Brand Specification**: Live KAVACH SVG lockups & design tokens.

---

## 4. Database Schema Migrations (`backend/migrations.py`)

- **v1**: `geographic_regions`, `source_registry`, `ingestion_runs`, `hazard_events`, additive alert columns.
- **v2**: `resources`, `resource_assignments`, `response_tasks`, `task_history`, `field_reports`, `evidence_metadata`, `notifications`, `notification_preferences`.
- **v3**: Expanded alert/incident hazard check constraints (`Tsunami`, `Expired`).
- **v4**: Scheduler retry/enable columns, ingestion duration/trigger audit, geographic verification & correlation columns, `notification_deliveries`.
- **v5 (`kavach_authority_action_tracker`)**: `authority_actions` and `authority_action_history` with strict FK constraints and audit trail indexing.

---

## 5. Preserved ML Model Checksums

- `backend/temperature_model.pkl` SHA-256: `0EC4DD614E821E22DFA5AC52ED3D0400AEAD1211565402D2783C269480E5878D`
- `backend/temperature_3day_model.pkl` SHA-256: `A97420DE0DBE8A8C20494A6474865A66441B1A588438344270054FD2FFB45B74`

---

## 6. Verification Commands

```cmd
python -W always -m unittest discover -s backend -p "test_*.py" -v
npm.cmd run lint
npm.cmd run build
```
