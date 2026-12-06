# AAROH Production Readiness & Deployment Guide

This document describes the operational architecture, security hardening, multi-worker deployment considerations, and disaster recovery procedures for AAROH.

---

## 1. Background Ingestion Architecture & Concurrency

### Development / Single-Process Mode (`python backend/api.py`)
- `backend/api.py` attaches `IngestionScheduler` (`backend/scheduler.py`) and calls `should_start_scheduler(app)`.
- Under Flask `debug=True`, the Werkzeug reloader starts two processes; `should_start_scheduler()` checks `WERKZEUG_RUN_MAIN == "true"` so only the serving child starts the scheduler thread.

### Production Multi-Worker Deployment (Waitress / Gunicorn)
When running multiple web workers (for example behind Nginx/IIS reverse proxy):
1. Set `AAROH_ENABLE_SCHEDULER=false` on the web worker processes so HTTP workers focus strictly on request serving.
2. Run **exactly one** dedicated scheduler worker process:
   ```cmd
   python -m backend.worker
   ```
3. Even if multiple scheduler instances start accidentally, `scheduler_locks` in SQLite (`acquired_at` / `expires_at` / `owner_id`) enforces a single active advisory lease.

---

## 2. Database Concurrency & PostgreSQL Migration Path

### Current SQLite Hardening
- `SQLiteOperationsRepository` configures `PRAGMA foreign_keys = ON;`, `PRAGMA journal_mode = WAL;`, `PRAGMA synchronous = NORMAL;`, and `PRAGMA busy_timeout = 15000;`.
- WAL mode allows concurrent API reads alongside background scheduler writes within a single host.

### When to Migrate to PostgreSQL + PostGIS
Migrate from SQLite (`backend/data/aaroh_ops.db`) to PostgreSQL when scaling beyond a single application server, high concurrent write volume (`> 50` concurrent field teams submitting reports/attachments), or full vector GIS spatial indexing (`PostGIS`) is needed.
- Both `operations_repository.py` and `platform_repository.py` encapsulate all SQL behind repository methods using parameterized queries, allowing a `PostgresOperationsRepository` / `PostgresPlatformRepository` drop-in replacement without rewriting Flask routes.
- Replace in-memory `LoginRateLimiter` (`auth_service.py`) with Redis-backed rate limiting when scaling horizontally across multiple nodes.

---

## 3. Secret Management, CORS & Cookie Hardening

Set these mandatory variables in production (`AAROH_ENV=production`):
- `AAROH_JWT_SECRET`: cryptographically random secret (`>= 32` characters). Startup fails closed if missing or using placeholder text.
- `AAROH_COOKIE_SECURE=true`: required in production over HTTPS (`HttpOnly`, `SameSite=Lax`, `Path=/api/auth`).
- `AAROH_CORS_ORIGINS`: exact comma-separated origin allowlist (never `*` with `supports_credentials=true`).
- `AAROH_NOTIFICATION_DEV_MODE=false`: keep `true` in staging/dev/CI to prevent real email/SMS sends; enable SMTP credentials (`AAROH_SMTP_HOST`, `AAROH_SMTP_FROM`, `AAROH_SMTP_PORT`, `AAROH_SMTP_USER`, `AAROH_SMTP_PASSWORD`) only in production.

Security headers applied via `@app.after_request`:
- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `Referrer-Policy: strict-origin-when-cross-origin`
- Upload size cap: `MAX_CONTENT_LENGTH = 4 MB` (JSON 413 handler) and 2 MB per evidence attachment with whitelisted extensions (`.jpg`, `.jpeg`, `.png`, `.pdf`, `.txt`) and SHA-256 checksums stored in `evidence_metadata`.

---

## 4. Database Backup & Recovery

Create an online consistent SQLite snapshot safely even while the backend/scheduler is running:

```cmd
python backend\backup_db.py
```

The script uses `sqlite3.Connection.backup()` and executes `PRAGMA integrity_check;` on the backup before exiting. Schedule daily OS Task Scheduler runs and store snapshots plus `backend/data/evidence/` on separate durable storage.

---

## 5. Geospatial Boundary Licensing & Attribution

AAROH validates coordinates locally against cached simplified GeoBoundaries datasets:
- **Indian States / UTs (`ADM1`, 36 units):** `backend/data/india_boundaries_adm1.json` — GeoBoundaries `IND-ADM1-93758946`, DataMeet India Community, licensed under **Creative Commons Attribution 2.5 India (CC BY 2.5 IN)**.
- **Indian Districts (`ADM2`, 735 units):** `backend/data/india_boundaries_adm2.json` — GeoBoundaries `IND-ADM2-76128533`, Pathways Data Pvt. Ltd. / `lgdirectory.gov.in`, licensed under **Open Data Commons Open Database License 1.0 (ODbL)**.

Events outside India boundaries (e.g., cross-border USGS earthquakes or NASA EONET fires in neighboring countries) are tagged `OUTSIDE_INDIA` cleanly rather than misattributed to an Indian state or district.
