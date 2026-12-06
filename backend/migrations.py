"""Additive, versioned SQLite migrations for AAROH Master Platform.

Preserves all existing Phase 1A-3B tables and records without resetting the database.
"""

from __future__ import annotations

from datetime import datetime
import json
import sqlite3
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("Asia/Kolkata")

INDIAN_REGIONS_SEED = [
    ("REG-IN", "NATIONAL", "India", None, "India (National)", 22.5937, 78.9629, None, "IN"),
    # States & UTs
    ("REG-TS", "STATE", "Telangana", None, "Telangana", 18.1124, 79.0193, "REG-IN", "36"),
    ("REG-MH", "STATE", "Maharashtra", None, "Maharashtra", 19.7515, 75.7139, "REG-IN", "27"),
    ("REG-KL", "STATE", "Kerala", None, "Kerala", 10.8505, 76.2711, "REG-IN", "32"),
    ("REG-TN", "STATE", "Tamil Nadu", None, "Tamil Nadu", 11.1271, 78.6569, "REG-IN", "33"),
    ("REG-AP", "STATE", "Andhra Pradesh", None, "Andhra Pradesh", 15.9129, 79.7400, "REG-IN", "28"),
    ("REG-OD", "STATE", "Odisha", None, "Odisha", 20.9517, 85.0985, "REG-IN", "21"),
    ("REG-AS", "STATE", "Assam", None, "Assam", 26.2006, 92.9376, "REG-IN", "18"),
    ("REG-BR", "STATE", "Bihar", None, "Bihar", 25.0961, 85.3131, "REG-IN", "10"),
    ("REG-DL", "STATE", "Delhi", None, "Delhi", 28.7041, 77.1025, "REG-IN", "07"),
    ("REG-GJ", "STATE", "Gujarat", None, "Gujarat", 22.2587, 71.1924, "REG-IN", "24"),
    ("REG-KA", "STATE", "Karnataka", None, "Karnataka", 15.3173, 75.7139, "REG-IN", "29"),
    ("REG-WB", "STATE", "West Bengal", None, "West Bengal", 22.9868, 87.8550, "REG-IN", "19"),
    ("REG-UK", "STATE", "Uttarakhand", None, "Uttarakhand", 30.0668, 79.0193, "REG-IN", "05"),
    ("REG-HP", "STATE", "Himachal Pradesh", None, "Himachal Pradesh", 31.1048, 77.1734, "REG-IN", "02"),
    ("REG-RJ", "STATE", "Rajasthan", None, "Rajasthan", 27.0238, 74.2179, "REG-IN", "08"),
    ("REG-MP", "STATE", "Madhya Pradesh", None, "Madhya Pradesh", 22.9734, 78.6569, "REG-IN", "23"),
    ("REG-UP", "STATE", "Uttar Pradesh", None, "Uttar Pradesh", 26.8467, 80.9462, "REG-IN", "09"),
    ("REG-SK", "STATE", "Sikkim", None, "Sikkim", 27.5330, 88.5122, "REG-IN", "11"),
    ("REG-JK", "STATE", "Jammu and Kashmir", None, "Jammu and Kashmir", 33.7782, 76.5762, "REG-IN", "01"),
    # Districts & Local Nodes
    ("REG-TS-MDL", "DISTRICT", "Telangana", "Medchal-Malkajgiri", "Medchal-Malkajgiri District", 17.6290, 78.4814, "REG-TS", "689"),
    ("REG-TS-YMN", "LOCAL", "Telangana", "Medchal-Malkajgiri", "Yamnampet, Ghatkesar", 17.4547, 78.6611, "REG-TS-MDL", None),
    ("REG-TS-HYD", "DISTRICT", "Telangana", "Hyderabad", "Hyderabad District", 17.3850, 78.4867, "REG-TS", "536"),
    ("REG-MH-MUM", "DISTRICT", "Maharashtra", "Mumbai", "Mumbai District", 19.0760, 72.8777, "REG-MH", "485"),
    ("REG-MH-STR", "DISTRICT", "Maharashtra", "Satara", "Satara District", 17.6805, 74.0183, "REG-MH", "494"),
    ("REG-MH-SLP", "DISTRICT", "Maharashtra", "Solapur", "Solapur District", 17.6599, 75.9064, "REG-MH", "496"),
    ("REG-KL-KSD", "DISTRICT", "Kerala", "Kasaragod", "Kasaragod District", 12.4996, 74.9869, "REG-KL", "556"),
    ("REG-TN-CHN", "DISTRICT", "Tamil Nadu", "Chennai", "Chennai District", 13.0827, 80.2707, "REG-TN", "578"),
    ("REG-AP-VSP", "DISTRICT", "Andhra Pradesh", "Visakhapatnam", "Visakhapatnam District", 17.6868, 83.2185, "REG-AP", "520"),
    ("REG-AP-KKD", "DISTRICT", "Andhra Pradesh", "Kakinada", "Kakinada District", 16.9891, 82.2475, "REG-AP", "746"),
    ("REG-OD-KHD", "DISTRICT", "Odisha", "Khordha", "Khordha (Bhubaneswar)", 20.2961, 85.8245, "REG-OD", "357"),
    ("REG-AS-KMP", "DISTRICT", "Assam", "Kamrup Metropolitan", "Kamrup Metro (Guwahati)", 26.1445, 91.7362, "REG-AS", "618"),
    ("REG-BR-PTN", "DISTRICT", "Bihar", "Patna", "Patna District", 25.5941, 85.1376, "REG-BR", "212"),
    ("REG-SK-MNG", "DISTRICT", "Sikkim", "Mangan", "Mangan District", 27.5060, 88.5221, "REG-SK", "226"),
    ("REG-MH-NGP", "DISTRICT", "Maharashtra", "Nagpur", "Nagpur District", 21.1458, 79.0882, "REG-MH", "487"),
    ("REG-GJ-AMD", "DISTRICT", "Gujarat", "Ahmedabad", "Ahmedabad District", 23.0225, 72.5714, "REG-GJ", "438"),
]

SOURCE_REGISTRY_SEED = [
    (
        "SRC-NDMA-SACHET",
        "NDMA SACHET CAP Alert Feed",
        "National Disaster Management Authority (NDMA) / IMD / SDMA / CWC / INCOIS / FSI",
        "Heatwave,Flood,Cyclone,Landslide,Forest Fire,Severe Storm,Tsunami,Drought",
        "Public CAP 1.2 RSS + XML (ETag cached)",
        0,
        "NOT_CONFIGURED",
        180,
        15,
        "https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml",
        "Public NDMA SACHET CAP RSS/XML feeds; requires ETag/If-None-Match conditional polling and attribution.",
    ),
    (
        "SRC-USGS-EQ",
        "USGS FDSN Earthquake GeoJSON API (India BBox)",
        "U.S. Geological Survey (USGS)",
        "Earthquake,Tsunami",
        "Public REST GeoJSON API (bbox 6N-38N, 68E-98E)",
        0,
        "NOT_CONFIGURED",
        360,
        15,
        "https://earthquake.usgs.gov/fdsnws/event/1/query",
        "Public domain open feed; no API key required. Supplements NCS seismic visibility.",
    ),
    (
        "SRC-GDACS-IND",
        "GDACS Global Disaster Alerts (India Filtered)",
        "UN OCHA / European Commission (GDACS)",
        "Cyclone,Flood,Earthquake,Tsunami,Drought,Forest Fire",
        "Public REST GeoJSON API (ISO3=IND)",
        0,
        "NOT_CONFIGURED",
        720,
        30,
        "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH",
        "Open humanitarian alert feed; strictly filtered to India events.",
    ),
    (
        "SRC-OM-FLOOD",
        "Open-Meteo GloFAS River Discharge Monitor",
        "Open-Meteo / Copernicus GloFAS",
        "Flood",
        "Public REST JSON API (Indian river basin nodes)",
        0,
        "NOT_CONFIGURED",
        720,
        60,
        "https://flood-api.open-meteo.com/v1/flood",
        "CC-BY 4.0 open hydrological model output; advisory screening only, not official CWC flood warning.",
    ),
    (
        "SRC-IMD-API",
        "IMD Official API Management Platform",
        "India Meteorological Department (IMD)",
        "Heatwave,Cyclone,Flood,Severe Storm",
        "Credentialed REST API (API Key + JWT + Static IP Whitelist)",
        1,
        "NOT_CONFIGURED",
        180,
        30,
        "https://api.imd.gov.in/public/index.php",
        "Requires portal registration, static IP whitelisting, AAROH_IMD_API_KEY, and AAROH_IMD_JWT_TOKEN.",
    ),
    (
        "SRC-NASA-FIRMS",
        "NASA FIRMS Active Fire API (VIIRS SNPP India)",
        "NASA EOSDIS FIRMS",
        "Forest Fire",
        "Credentialed REST CSV API (MAP_KEY)",
        1,
        "NOT_CONFIGURED",
        360,
        30,
        "https://firms.modaps.eosdis.nasa.gov/api/",
        "Requires free NASA MAP_KEY set in AAROH_NASA_FIRMS_MAP_KEY.",
    ),
    (
        "SRC-CWC-WRIS",
        "CWC / India-WRIS Hydrological Feed",
        "Central Water Commission (CWC) / NWIC",
        "Flood",
        "Agency portal / NWIC API registration",
        1,
        "NOT_CONFIGURED",
        360,
        30,
        "https://indiawris.gov.in/",
        "Direct station API requires NWIC/CWC onboarding; official CWC flood CAP alerts also appear via NDMA SACHET.",
    ),
    (
        "SRC-INCOIS-ITEWC",
        "INCOIS Tsunami & Ocean State Feed",
        "Indian National Centre for Ocean Information Services (INCOIS)",
        "Tsunami,Cyclone",
        "ITEWC bulletin / institutional feed",
        1,
        "NOT_CONFIGURED",
        180,
        15,
        "https://tsunami.incois.gov.in/",
        "Official tsunami bulletins distributed via INCOIS/ITEWC and NDMA SACHET CAP.",
    ),
    (
        "SRC-NCS-SEISMO",
        "National Center for Seismology (NCS) Portal",
        "National Center for Seismology, Ministry of Earth Sciences",
        "Earthquake",
        "Portal catalog / formal institutional access",
        1,
        "NOT_CONFIGURED",
        360,
        30,
        "https://seismo.gov.in/",
        "No open unauthenticated public JSON REST API; USGS FDSN + NDMA SACHET used for open seismic ingestion.",
    ),
    (
        "SRC-FSI-FIRE",
        "Forest Survey of India (FSI) Fire Alert System",
        "Forest Survey of India (FSI)",
        "Forest Fire",
        "Registered forest department SMS/Email feed",
        1,
        "NOT_CONFIGURED",
        360,
        30,
        "https://fsiforestfire.gov.in/",
        "Disseminated to registered nodal forest officers; open satellite hotspots use NASA FIRMS MAP_KEY / GDACS.",
    ),
]

DEMO_RESOURCES_SEED = [
    ("RES-DEMO-001", "Ambulance", "ALS Ambulance Unit 108-Ghatkesar (DEMO DATA)", "District Medical Unit (Demo)", "Telangana", "Medchal-Malkajgiri", "Ghatkesar CHC Staging Bay", 17.4480, 78.6840, "AVAILABLE", 2, "vehicles", "Demo Control Desk Ext. 108", "Manual Demo Seed", "DEMO"),
    ("RES-DEMO-002", "Hospital", "Ghatkesar Area Hospital Heat Ward (DEMO DATA)", "District Health Dept (Demo)", "Telangana", "Medchal-Malkajgiri", "Ghatkesar Main Road", 17.4495, 78.6815, "AVAILABLE", 12, "beds", "Demo Casualty Desk", "Manual Demo Seed", "DEMO"),
    ("RES-DEMO-003", "Shelter", "Yamnampet Community Cooling Shelter (DEMO DATA)", "Mandal Revenue Office (Demo)", "Telangana", "Medchal-Malkajgiri", "Yamnampet Panchayat Hall", 17.4547, 78.6611, "AVAILABLE", 150, "capacity", "Demo Shelter Coordinator", "Manual Demo Seed", "DEMO"),
    ("RES-DEMO-004", "Fire & Rescue Team", "Uppal Fire & Rescue Tender Unit-02 (DEMO DATA)", "Fire Services Demo Registry", "Telangana", "Medchal-Malkajgiri", "Uppal Ring Road Station", 17.4058, 78.5591, "AVAILABLE", 8, "personnel", "Demo Fire Desk", "Manual Demo Seed", "DEMO"),
    ("RES-DEMO-005", "Boats", "Inflatable Flood Rescue Boat Set (DEMO DATA)", "State Disaster Demo Pool", "Bihar", "Patna", "Gandhi Ghat Staging Yard", 25.6207, 85.1665, "AVAILABLE", 4, "boats", "Demo River Rescue Desk", "Manual Demo Seed", "DEMO"),
    ("RES-DEMO-006", "Medical Team", "Mobile Heatstroke & ORS Medical Team (DEMO DATA)", "Health Dept Demo Pool", "Maharashtra", "Nagpur", "Nagpur Civil Hospital Depot", 21.1498, 79.0806, "AVAILABLE", 6, "personnel", "Demo Health Nodal", "Manual Demo Seed", "DEMO"),
]


def _now_ist_iso() -> str:
    return datetime.now(TIMEZONE).isoformat(timespec="seconds")


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def apply_master_migrations(conn: sqlite3.Connection) -> None:
    """Apply additive Master AAROH migrations safely without touching existing records."""
    now = _now_ist_iso()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        );
        """
    )
    applied = {
        r["version"]
        for r in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }

    if 1 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS geographic_regions (
                region_id TEXT PRIMARY KEY,
                level TEXT NOT NULL CHECK (level IN ('NATIONAL', 'STATE', 'DISTRICT', 'LOCAL')),
                state TEXT NOT NULL,
                district TEXT,
                name TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                parent_region_id TEXT REFERENCES geographic_regions(region_id),
                lgd_code TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_regions_state_district
                ON geographic_regions (level, state, district);

            CREATE TABLE IF NOT EXISTS source_registry (
                source_id TEXT PRIMARY KEY,
                source_name TEXT NOT NULL,
                authority TEXT NOT NULL,
                hazard_categories TEXT NOT NULL,
                access_method TEXT NOT NULL,
                auth_required INTEGER NOT NULL CHECK (auth_required IN (0, 1)),
                config_status TEXT NOT NULL CHECK (config_status IN ('CONNECTED', 'NOT_CONFIGURED', 'DEGRADED', 'FAILED', 'STALE')),
                freshness_threshold_minutes INTEGER NOT NULL,
                retrieval_frequency_minutes INTEGER NOT NULL,
                last_attempted_at TEXT,
                last_success_at TEXT,
                latest_event_at TEXT,
                records_ingested INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                source_url TEXT,
                terms_note TEXT
            );

            CREATE TABLE IF NOT EXISTS ingestion_runs (
                run_id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL REFERENCES source_registry(source_id) ON DELETE RESTRICT,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                status TEXT NOT NULL,
                fetched_count INTEGER NOT NULL DEFAULT 0,
                inserted_count INTEGER NOT NULL DEFAULT 0,
                updated_count INTEGER NOT NULL DEFAULT 0,
                duplicate_count INTEGER NOT NULL DEFAULT 0,
                error_message TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_ingestion_runs_source
                ON ingestion_runs (source_id, started_at);

            CREATE TABLE IF NOT EXISTS hazard_events (
                event_id TEXT PRIMARY KEY,
                hazard_type TEXT NOT NULL CHECK (hazard_type IN (
                    'Heatwave', 'Flood', 'Cyclone', 'Earthquake', 'Landslide',
                    'Drought', 'Forest Fire', 'Severe Storm', 'Tsunami'
                )),
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                severity TEXT NOT NULL CHECK (severity IN ('Low', 'Moderate', 'High', 'Critical')),
                original_severity TEXT,
                issuing_authority TEXT NOT NULL,
                source_id TEXT NOT NULL REFERENCES source_registry(source_id) ON DELETE RESTRICT,
                source_name TEXT NOT NULL,
                source_url TEXT,
                source_event_id TEXT NOT NULL,
                published_at TEXT,
                updated_at TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT,
                latitude REAL,
                longitude REAL,
                state TEXT,
                district TEXT,
                location_description TEXT NOT NULL,
                data_classification TEXT NOT NULL CHECK (data_classification IN ('LIVE', 'HISTORICAL', 'DEMO', 'UNVERIFIED', 'STALE')),
                verification_status TEXT NOT NULL CHECK (verification_status IN ('OFFICIAL_SOURCE', 'OPEN_AUTHORITATIVE', 'UNVERIFIED', 'DEMO')),
                ingested_at TEXT NOT NULL,
                raw_reference TEXT,
                dedup_key TEXT NOT NULL UNIQUE,
                linked_alert_id TEXT REFERENCES alerts(alert_id) ON DELETE RESTRICT
            );
            CREATE INDEX IF NOT EXISTS idx_hazard_events_filters
                ON hazard_events (hazard_type, severity, data_classification);
            CREATE INDEX IF NOT EXISTS idx_hazard_events_geo
                ON hazard_events (state, district);
            CREATE INDEX IF NOT EXISTS idx_hazard_events_time
                ON hazard_events (published_at, ingested_at);
            """
        )

        # Additive columns on alerts for hazard event linkage, geography & expiry
        alert_cols = _table_columns(conn, "alerts")
        for col_def in (
            ("event_id", "TEXT REFERENCES hazard_events(event_id) ON DELETE RESTRICT"),
            ("state", "TEXT"),
            ("district", "TEXT"),
            ("latitude", "REAL"),
            ("longitude", "REAL"),
            ("original_severity", "TEXT"),
            ("issuing_authority", "TEXT"),
            ("valid_until", "TEXT"),
            ("is_expired", "INTEGER NOT NULL DEFAULT 0"),
            ("data_classification", "TEXT NOT NULL DEFAULT 'DEMO'"),
        ):
            if col_def[0] not in alert_cols:
                conn.execute(f"ALTER TABLE alerts ADD COLUMN {col_def[0]} {col_def[1]}")

        # Backfill geography/classification cleanly on existing seeded demo alerts
        conn.execute(
            """
            UPDATE alerts
            SET data_classification = CASE WHEN is_demo = 1 THEN 'DEMO' ELSE 'LIVE' END
            WHERE data_classification IS NULL OR data_classification = ''
            """
        )
        conn.execute(
            """
            UPDATE alerts
            SET state = 'Telangana', district = 'Medchal-Malkajgiri', latitude = 17.4547, longitude = 78.6611
            WHERE state IS NULL AND affected_location LIKE '%Telangana%'
            """
        )

        # Seed geographic_regions idempotently
        for reg in INDIAN_REGIONS_SEED:
            conn.execute(
                """
                INSERT OR IGNORE INTO geographic_regions (
                    region_id, level, state, district, name, latitude, longitude, parent_region_id, lgd_code
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                reg,
            )

        # Seed source_registry idempotently
        for src in SOURCE_REGISTRY_SEED:
            conn.execute(
                """
                INSERT OR IGNORE INTO source_registry (
                    source_id, source_name, authority, hazard_categories, access_method,
                    auth_required, config_status, freshness_threshold_minutes,
                    retrieval_frequency_minutes, source_url, terms_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                src,
            )

        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (1, 'master_ingestion_and_regions', ?)",
            (now,),
        )

    if 2 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS resources (
                resource_id TEXT PRIMARY KEY,
                resource_type TEXT NOT NULL,
                resource_name TEXT NOT NULL,
                organization TEXT NOT NULL,
                state TEXT NOT NULL,
                district TEXT,
                location TEXT NOT NULL,
                latitude REAL,
                longitude REAL,
                availability_status TEXT NOT NULL CHECK (availability_status IN ('AVAILABLE', 'DEPLOYED', 'UNAVAILABLE', 'MAINTENANCE', 'UNKNOWN')),
                quantity INTEGER NOT NULL DEFAULT 1,
                unit TEXT NOT NULL DEFAULT 'units',
                contact_info TEXT,
                last_verified_at TEXT NOT NULL,
                source_label TEXT NOT NULL,
                verification_status TEXT NOT NULL CHECK (verification_status IN ('VERIFIED', 'UNVERIFIED', 'DEMO')),
                is_demo INTEGER NOT NULL DEFAULT 1 CHECK (is_demo IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_resources_filters
                ON resources (resource_type, availability_status, state, district);

            CREATE TABLE IF NOT EXISTS resource_assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                resource_id TEXT NOT NULL REFERENCES resources(resource_id) ON DELETE RESTRICT,
                incident_id TEXT REFERENCES incidents(incident_id) ON DELETE RESTRICT,
                action TEXT NOT NULL CHECK (action IN ('registered', 'assigned', 'deployed', 'returned', 'status_updated')),
                quantity_allocated INTEGER NOT NULL DEFAULT 1,
                actor_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                actor_label TEXT NOT NULL,
                note TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_resource_assignments_res
                ON resource_assignments (resource_id, id);

            CREATE TABLE IF NOT EXISTS response_tasks (
                task_id TEXT PRIMARY KEY,
                incident_id TEXT NOT NULL REFERENCES incidents(incident_id) ON DELETE RESTRICT,
                department TEXT NOT NULL,
                assigned_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                priority TEXT NOT NULL CHECK (priority IN ('Low', 'Moderate', 'High', 'Critical')),
                due_at TEXT,
                status TEXT NOT NULL CHECK (status IN ('PENDING', 'ACCEPTED', 'IN_PROGRESS', 'BLOCKED', 'COMPLETED', 'CANCELLED')),
                completion_notes TEXT,
                created_by_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_scope
                ON response_tasks (department, assigned_user_id, status, incident_id);

            CREATE TABLE IF NOT EXISTS task_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES response_tasks(task_id) ON DELETE RESTRICT,
                action TEXT NOT NULL,
                previous_status TEXT,
                new_status TEXT NOT NULL,
                actor_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                actor_label TEXT NOT NULL,
                note TEXT NOT NULL,
                changed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_task_history_task
                ON task_history (task_id, id);

            CREATE TABLE IF NOT EXISTS field_reports (
                report_id TEXT PRIMARY KEY,
                incident_id TEXT NOT NULL REFERENCES incidents(incident_id) ON DELETE RESTRICT,
                reporter_user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
                reporter_label TEXT NOT NULL,
                report_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                observations TEXT NOT NULL,
                resource_needs TEXT,
                location_text TEXT,
                latitude REAL,
                longitude REAL,
                verification_status TEXT NOT NULL CHECK (verification_status IN ('UNVERIFIED', 'VERIFIED', 'REJECTED')) DEFAULT 'UNVERIFIED',
                verified_by_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                verified_at TEXT,
                verification_note TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_field_reports_inc
                ON field_reports (incident_id, verification_status);

            CREATE TABLE IF NOT EXISTS evidence_metadata (
                evidence_id TEXT PRIMARY KEY,
                report_id TEXT NOT NULL REFERENCES field_reports(report_id) ON DELETE RESTRICT,
                incident_id TEXT NOT NULL REFERENCES incidents(incident_id) ON DELETE RESTRICT,
                original_filename TEXT NOT NULL,
                stored_filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                uploaded_by_user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_evidence_report
                ON evidence_metadata (report_id, incident_id);

            CREATE TABLE IF NOT EXISTS notifications (
                notification_id TEXT PRIMARY KEY,
                notification_type TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                recipient_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                recipient_role TEXT,
                recipient_department TEXT,
                entity_type TEXT,
                entity_id TEXT,
                is_read INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
                read_at TEXT,
                channel TEXT NOT NULL DEFAULT 'IN_APP',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_notifications_recipient
                ON notifications (recipient_user_id, recipient_role, is_read, created_at);

            CREATE TABLE IF NOT EXISTS notification_preferences (
                user_id TEXT PRIMARY KEY REFERENCES users(user_id) ON DELETE RESTRICT,
                in_app_enabled INTEGER NOT NULL DEFAULT 1 CHECK (in_app_enabled IN (0, 1)),
                email_enabled INTEGER NOT NULL DEFAULT 0 CHECK (email_enabled IN (0, 1)),
                sms_enabled INTEGER NOT NULL DEFAULT 0 CHECK (sms_enabled IN (0, 1)),
                push_enabled INTEGER NOT NULL DEFAULT 0 CHECK (push_enabled IN (0, 1)),
                updated_at TEXT NOT NULL
            );
            """
        )

        # Seed clearly labeled DEMO resources only when resources table is empty
        if conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0] == 0:
            for r in DEMO_RESOURCES_SEED:
                conn.execute(
                    """
                    INSERT INTO resources (
                        resource_id, resource_type, resource_name, organization,
                        state, district, location, latitude, longitude,
                        availability_status, quantity, unit, contact_info,
                        last_verified_at, source_label, verification_status,
                        is_demo, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (*r[:13], now, r[13], r[14], now, now),
                )
                conn.execute(
                    """
                    INSERT INTO resource_assignments (
                        resource_id, incident_id, action, quantity_allocated,
                        actor_user_id, actor_label, note, created_at
                    ) VALUES (?, NULL, 'registered', ?, NULL, 'System Demo Seed', 'Initial DEMO resource inventory entry.', ?)
                    """,
                    (r[0], r[10], now),
                )

        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (2, 'resources_tasks_field_notifications', ?)",
            (now,),
        )

    if 3 not in applied:
        # Upgrade alerts and incidents CHECK constraints non-destructively to support Tsunami and Expired
        alerts_sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='alerts'"
        ).fetchone()
        inc_sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='incidents'"
        ).fetchone()
        needs_alerts_upgrade = alerts_sql_row and "'Tsunami'" not in (alerts_sql_row["sql"] or "")
        needs_inc_upgrade = inc_sql_row and "'Tsunami'" not in (inc_sql_row["sql"] or "")

        if needs_alerts_upgrade or needs_inc_upgrade:
            conn.commit()
            conn.execute("PRAGMA foreign_keys = OFF;")
            if needs_alerts_upgrade:
                conn.executescript(
                    """
                    CREATE TABLE alerts_v3 (
                        alert_id TEXT PRIMARY KEY,
                        hazard_category TEXT NOT NULL CHECK (hazard_category IN (
                            'Heatwave','Flood','Cyclone','Earthquake','Landslide',
                            'Drought','Forest Fire','Severe Storm','Tsunami'
                        )),
                        title TEXT NOT NULL,
                        description TEXT NOT NULL,
                        affected_location TEXT NOT NULL,
                        severity TEXT NOT NULL CHECK (severity IN ('Low','Moderate','High','Critical')),
                        source TEXT NOT NULL,
                        is_demo INTEGER NOT NULL DEFAULT 1 CHECK (is_demo IN (0, 1)),
                        created_at TEXT NOT NULL,
                        alert_status TEXT NOT NULL CHECK (alert_status IN ('New','Under Review','Approved','Active','Resolved','Expired')),
                        officer_review_status TEXT NOT NULL CHECK (officer_review_status IN ('Pending Review','Under Review','Approved','Rejected')),
                        reviewed_by TEXT,
                        reviewed_at TEXT,
                        review_reason TEXT,
                        operational_response_active INTEGER NOT NULL DEFAULT 0 CHECK (operational_response_active IN (0, 1)),
                        updated_at TEXT NOT NULL,
                        reviewed_by_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                        review_auth_verified INTEGER NOT NULL DEFAULT 0,
                        event_id TEXT REFERENCES hazard_events(event_id) ON DELETE RESTRICT,
                        state TEXT,
                        district TEXT,
                        latitude REAL,
                        longitude REAL,
                        original_severity TEXT,
                        issuing_authority TEXT,
                        valid_until TEXT,
                        is_expired INTEGER NOT NULL DEFAULT 0,
                        data_classification TEXT NOT NULL DEFAULT 'DEMO'
                    );
                    INSERT INTO alerts_v3 (
                        alert_id, hazard_category, title, description, affected_location,
                        severity, source, is_demo, created_at, alert_status,
                        officer_review_status, reviewed_by, reviewed_at, review_reason,
                        operational_response_active, updated_at, reviewed_by_user_id,
                        review_auth_verified, event_id, state, district, latitude, longitude,
                        original_severity, issuing_authority, valid_until, is_expired, data_classification
                    )
                    SELECT
                        alert_id, hazard_category, title, description, affected_location,
                        severity, source, is_demo, created_at, alert_status,
                        officer_review_status, reviewed_by, reviewed_at, review_reason,
                        operational_response_active, updated_at, reviewed_by_user_id,
                        review_auth_verified, event_id, state, district, latitude, longitude,
                        original_severity, issuing_authority, valid_until, is_expired, data_classification
                    FROM alerts;
                    DROP TABLE alerts;
                    ALTER TABLE alerts_v3 RENAME TO alerts;
                    CREATE INDEX IF NOT EXISTS idx_alerts_filters ON alerts (hazard_category, severity, alert_status);
                    CREATE INDEX IF NOT EXISTS idx_alerts_location ON alerts (affected_location);
                    """
                )
            if needs_inc_upgrade:
                conn.executescript(
                    """
                    CREATE TABLE incidents_v3 (
                        incident_id TEXT PRIMARY KEY,
                        hazard_category TEXT NOT NULL CHECK (hazard_category IN (
                            'Heatwave','Flood','Cyclone','Earthquake','Landslide',
                            'Drought','Forest Fire','Severe Storm','Tsunami'
                        )),
                        title TEXT NOT NULL,
                        location TEXT NOT NULL,
                        description TEXT NOT NULL,
                        severity TEXT NOT NULL CHECK (severity IN ('Low','Moderate','High','Critical')),
                        status TEXT NOT NULL CHECK (status IN ('Reported','Verified','Response Initiated','In Progress','Resolved','Closed')),
                        reported_by TEXT NOT NULL,
                        reported_by_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                        assigned_department TEXT,
                        assigned_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                        linked_alert_id TEXT REFERENCES alerts(alert_id) ON DELETE RESTRICT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    INSERT INTO incidents_v3 (
                        incident_id, hazard_category, title, location, description,
                        severity, status, reported_by, reported_by_user_id,
                        assigned_department, assigned_user_id, linked_alert_id, created_at, updated_at
                    )
                    SELECT
                        incident_id, hazard_category, title, location, description,
                        severity, status, reported_by, reported_by_user_id,
                        assigned_department, assigned_user_id, linked_alert_id, created_at, updated_at
                    FROM incidents;
                    DROP TABLE incidents;
                    ALTER TABLE incidents_v3 RENAME TO incidents;
                    CREATE INDEX IF NOT EXISTS idx_incidents_filters ON incidents (hazard_category, severity, status);
                    CREATE INDEX IF NOT EXISTS idx_incidents_scope ON incidents (assigned_department, assigned_user_id, reported_by_user_id);
                    """
                )
            conn.execute("PRAGMA foreign_keys = ON;")

        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (3, 'support_tsunami_and_expired_alerts', ?)",
            (now,),
        )

    if 4 not in applied:
        # Additive columns on source_registry for background scheduler & per-source toggle
        src_cols = _table_columns(conn, "source_registry")
        for col_def in (
            ("enabled", "INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))"),
            ("retry_count", "INTEGER NOT NULL DEFAULT 0"),
            ("next_run_at", "TEXT"),
            ("last_duration_ms", "INTEGER"),
        ):
            if col_def[0] not in src_cols:
                conn.execute(f"ALTER TABLE source_registry ADD COLUMN {col_def[0]} {col_def[1]}")

        # Additive columns on ingestion_runs for retry/duration/trigger auditing
        run_cols = _table_columns(conn, "ingestion_runs")
        for col_def in (
            ("attempts", "INTEGER NOT NULL DEFAULT 1"),
            ("duration_ms", "INTEGER"),
            ("trigger_mode", "TEXT NOT NULL DEFAULT 'MANUAL'"),
        ):
            if col_def[0] not in run_cols:
                conn.execute(f"ALTER TABLE ingestion_runs ADD COLUMN {col_def[0]} {col_def[1]}")

        # Additive columns on hazard_events for geographic verification & cross-source correlation
        ev_cols = _table_columns(conn, "hazard_events")
        for col_def in (
            ("geo_verification_status", "TEXT NOT NULL DEFAULT 'UNVERIFIED'"),
            ("correlation_group_id", "TEXT"),
            ("correlation_note", "TEXT"),
            ("source_confidence", "TEXT NOT NULL DEFAULT 'MEDIUM'"),
            ("raw_payload_excerpt", "TEXT"),
        ):
            if col_def[0] not in ev_cols:
                conn.execute(f"ALTER TABLE hazard_events ADD COLUMN {col_def[0]} {col_def[1]}")

        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_hazard_events_corr
                ON hazard_events (correlation_group_id, hazard_type, published_at);
            CREATE INDEX IF NOT EXISTS idx_hazard_events_geo_ver
                ON hazard_events (geo_verification_status, state);

            CREATE TABLE IF NOT EXISTS scheduler_locks (
                lock_name TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                acquired_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_heartbeat_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS notification_deliveries (
                delivery_id TEXT PRIMARY KEY,
                notification_id TEXT NOT NULL REFERENCES notifications(notification_id) ON DELETE RESTRICT,
                user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                channel TEXT NOT NULL CHECK (channel IN ('IN_APP', 'EMAIL', 'SMS', 'PUSH')),
                recipient_address TEXT,
                status TEXT NOT NULL CHECK (status IN ('DELIVERED', 'QUEUED', 'RETRYING', 'FAILED', 'NOT_CONFIGURED', 'SIMULATED_DEV', 'SKIPPED_PREF')),
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                last_error TEXT,
                provider_response TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                delivered_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_notif_deliveries_notif
                ON notification_deliveries (notification_id, channel, status);
            CREATE INDEX IF NOT EXISTS idx_notif_deliveries_user
                ON notification_deliveries (user_id, created_at);
            """
        )

        # Register NASA EONET public open feed (verified HTTP 200 keyless GeoJSON)
        conn.execute(
            """
            INSERT OR IGNORE INTO source_registry (
                source_id, source_name, authority, hazard_categories, access_method,
                auth_required, config_status, freshness_threshold_minutes,
                retrieval_frequency_minutes, source_url, terms_note
            ) VALUES (
                'SRC-NASA-EONET',
                'NASA EONET Open Natural Events Feed (India BBox)',
                'NASA Earth Observatory (EONET v3)',
                'Forest Fire,Severe Storm,Flood,Landslide,Drought',
                'Public REST GeoJSON API v3 (no API key required, bbox filtered)',
                0,
                'NOT_CONFIGURED',
                360,
                30,
                'https://eonet.gsfc.nasa.gov/api/v3/events/geojson',
                'Open NASA Earthdata natural events API; filtered client/server-side by India boundary.'
            )
            """
        )

        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (4, 'phase2_ops_scheduler_geo_corr_delivery', ?)",
            (now,),
        )

    if 5 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS authority_actions (
                action_id TEXT PRIMARY KEY,
                hazard_type TEXT NOT NULL CHECK (hazard_type IN (
                    'Heatwave', 'Flood', 'Cyclone', 'Earthquake', 'Landslide',
                    'Drought', 'Forest Fire', 'Severe Storm', 'Tsunami'
                )),
                recommended_action_code TEXT,
                action_title TEXT NOT NULL,
                purpose TEXT NOT NULL,
                state TEXT,
                district TEXT,
                responsible_department TEXT NOT NULL,
                assigned_officer_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                assigned_officer_label TEXT,
                priority TEXT NOT NULL CHECK (priority IN ('Low', 'Moderate', 'High', 'Critical')),
                due_date TEXT,
                implementation_status TEXT NOT NULL CHECK (implementation_status IN (
                    'Not Started', 'In Progress', 'Completed', 'Pending Verification', 'Verified', 'Delayed'
                )) DEFAULT 'Not Started',
                verification_badge TEXT NOT NULL CHECK (verification_badge IN (
                    'Administrator Recorded', 'Evidence Submitted', 'Officer Verified', 'Official Source Confirmed'
                )) DEFAULT 'Administrator Recorded',
                progress_remarks TEXT,
                supporting_evidence TEXT,
                created_by_user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
                created_by_label TEXT NOT NULL,
                last_modified_by_user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
                last_modified_by_label TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_authority_actions_filters
                ON authority_actions (hazard_type, implementation_status, responsible_department, state);

            CREATE TABLE IF NOT EXISTS authority_action_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action_id TEXT NOT NULL REFERENCES authority_actions(action_id) ON DELETE RESTRICT,
                event_action TEXT NOT NULL,
                previous_status TEXT,
                new_status TEXT NOT NULL,
                verification_badge TEXT NOT NULL,
                actor_user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
                actor_label TEXT NOT NULL,
                remarks TEXT,
                supporting_evidence TEXT,
                changed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_authority_action_history_act
                ON authority_action_history (action_id, id);
            """
        )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (5, 'kavach_authority_action_tracker', ?)",
            (now,),
        )

    if 6 not in applied:
        inc_cols = _table_columns(conn, "incidents")
        for col_def in (
            ("state", "TEXT"),
            ("district", "TEXT"),
        ):
            if col_def[0] not in inc_cols:
                conn.execute(f"ALTER TABLE incidents ADD COLUMN {col_def[0]} {col_def[1]}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_incidents_geo ON incidents (state, district)"
        )
        # Backfill state/district strictly from linked_alert_id when linked alert carries verified geo fields
        conn.execute(
            """
            UPDATE incidents
            SET state = (SELECT a.state FROM alerts a WHERE a.alert_id = incidents.linked_alert_id),
                district = (SELECT a.district FROM alerts a WHERE a.alert_id = incidents.linked_alert_id)
            WHERE linked_alert_id IS NOT NULL
              AND state IS NULL
              AND EXISTS (
                  SELECT 1 FROM alerts a
                  WHERE a.alert_id = incidents.linked_alert_id AND a.state IS NOT NULL
              )
            """
        )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (6, 'kavach_incident_geo_columns', ?)",
            (now,),
        )

    if 7 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS location_registry (
                location_id TEXT PRIMARY KEY,
                location_type TEXT NOT NULL CHECK (location_type IN (
                    'COUNTRY', 'STATE', 'DISTRICT', 'CITY_TOWN', 'MONITORING_STATION',
                    'RIVER_GAUGE', 'WEATHER_STATION', 'SATELLITE_POINT', 'COASTAL_POINT'
                )),
                canonical_name TEXT NOT NULL,
                state TEXT,
                district TEXT,
                parent_location_id TEXT REFERENCES location_registry(location_id) ON DELETE RESTRICT,
                latitude REAL,
                longitude REAL,
                geographic_precision TEXT NOT NULL DEFAULT 'DISTRICT',
                source_provider TEXT,
                is_verified_boundary INTEGER NOT NULL DEFAULT 1 CHECK (is_verified_boundary IN (0, 1)),
                notes TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_loc_registry_geo
                ON location_registry (location_type, state, district);

            CREATE TABLE IF NOT EXISTS hazard_observations (
                observation_id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL REFERENCES source_registry(source_id) ON DELETE RESTRICT,
                hazard_type TEXT NOT NULL CHECK (hazard_type IN (
                    'Heatwave', 'Flood', 'Cyclone', 'Earthquake', 'Landslide',
                    'Drought', 'Forest Fire', 'Severe Storm', 'Tsunami'
                )),
                observation_type TEXT NOT NULL,
                canonical_location_id TEXT REFERENCES location_registry(location_id) ON DELETE RESTRICT,
                source_location_name TEXT NOT NULL,
                state TEXT,
                district TEXT,
                latitude REAL,
                longitude REAL,
                distance_km REAL,
                geographic_precision TEXT NOT NULL,
                metric_name TEXT NOT NULL,
                metric_value REAL,
                metric_text TEXT,
                unit TEXT,
                observed_at TEXT NOT NULL,
                retrieved_at TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT,
                data_classification TEXT NOT NULL CHECK (data_classification IN ('LIVE', 'HISTORICAL', 'DEMO', 'UNVERIFIED', 'STALE')),
                quality_status TEXT NOT NULL DEFAULT 'VERIFIED',
                methodology_note TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_obs_hazard_geo
                ON hazard_observations (hazard_type, state, district, observed_at);

            CREATE TABLE IF NOT EXISTS unresolved_locations_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id TEXT NOT NULL,
                source_event_id TEXT,
                source_location_text TEXT NOT NULL,
                latitude REAL,
                longitude REAL,
                hazard_type TEXT,
                reason TEXT NOT NULL,
                resolution_status TEXT NOT NULL CHECK (resolution_status IN ('UNRESOLVED', 'MAPPED', 'IGNORED')) DEFAULT 'UNRESOLVED',
                mapped_state TEXT,
                mapped_district TEXT,
                recorded_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_unresolved_loc_status
                ON unresolved_locations_queue (resolution_status, source_id);

            CREATE TABLE IF NOT EXISTS model_registry (
                model_id TEXT PRIMARY KEY,
                model_name TEXT NOT NULL,
                model_version TEXT NOT NULL,
                hazard_type TEXT NOT NULL CHECK (hazard_type IN (
                    'Heatwave', 'Flood', 'Cyclone', 'Earthquake', 'Landslide',
                    'Drought', 'Forest Fire', 'Severe Storm', 'Tsunami'
                )),
                training_dataset TEXT NOT NULL,
                training_period TEXT NOT NULL,
                geographic_coverage TEXT NOT NULL,
                validated_location_ids TEXT NOT NULL,
                spatial_resolution TEXT NOT NULL,
                target_variable TEXT NOT NULL,
                evaluation_metrics_json TEXT NOT NULL,
                validation_method TEXT NOT NULL,
                known_limitations TEXT NOT NULL,
                artifact_path TEXT,
                artifact_sha256 TEXT,
                deployment_status TEXT NOT NULL CHECK (deployment_status IN (
                    'DEPLOYED_LOCAL_ONLY', 'MODEL_NOT_READY', 'NO_PREDICTION_MODEL', 'OFFICIAL_FEED_ONLY'
                )),
                updated_at TEXT NOT NULL
            );
            """
        )

        # Extend source_registry with Section 4 rich provenance columns
        src_cols = _table_columns(conn, "source_registry")
        for col_def in (
            ("data_type", "TEXT NOT NULL DEFAULT 'warning'"),
            ("geographic_coverage", "TEXT NOT NULL DEFAULT 'India'"),
            ("spatial_resolution", "TEXT NOT NULL DEFAULT 'State / District CAP'"),
            ("known_limitations", "TEXT"),
            ("last_error_at", "TEXT"),
        ):
            if col_def[0] not in src_cols:
                conn.execute(f"ALTER TABLE source_registry ADD COLUMN {col_def[0]} {col_def[1]}")

        # Extend hazard_events with explicit geographic_precision
        ev_cols = _table_columns(conn, "hazard_events")
        if "geographic_precision" not in ev_cols:
            conn.execute(
                "ALTER TABLE hazard_events ADD COLUMN geographic_precision TEXT NOT NULL DEFAULT 'COORDINATE_POINT'"
            )

        # Register verified Open-Meteo Weather, GSI Bhusanket, and India Drought Monitor metadata in source_registry
        conn.execute(
            """
            INSERT OR IGNORE INTO source_registry (
                source_id, source_name, authority, hazard_categories, access_method,
                auth_required, config_status, freshness_threshold_minutes,
                retrieval_frequency_minutes, source_url, terms_note,
                data_type, geographic_coverage, spatial_resolution, known_limitations
            ) VALUES (
                'SRC-OPENMETEO-WEATHER',
                'Open-Meteo Surface Weather & NWP Forecast API',
                'Open-Meteo / DWD ICON / ECMWF IFS',
                'Heatwave,Severe Storm',
                'Public REST JSON API (per-coordinate surface & hourly NWP)',
                0, 'CONNECTED', 120, 60,
                'https://api.open-meteo.com/v1/forecast',
                'CC-BY 4.0 open meteorological grid API; computes estimated outdoor WBGT via Stull (2011) + empirical solar/wind Tg.',
                'observation,forecast',
                'All-India per-coordinate (~11 km NWP grid)',
                '~11 km gridded surface telemetry (not physical AWS ground sensor)',
                'Gridded NWP surface values may differ from micro-scale urban heat islands or official IMD station maxima.'
            )
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO source_registry (
                source_id, source_name, authority, hazard_categories, access_method,
                auth_required, config_status, freshness_threshold_minutes,
                retrieval_frequency_minutes, source_url, terms_note,
                data_type, geographic_coverage, spatial_resolution, known_limitations
            ) VALUES (
                'SRC-GSI-BHUSANKET',
                'GSI National Landslide Forecasting Centre (Bhusanket)',
                'Geological Survey of India (GSI)',
                'Landslide',
                'Public web portal (no documented open REST JSON API)',
                0, 'NOT_CONFIGURED', 720, 180,
                'https://bhusanket.gsi.gov.in/',
                'Reference portal for field-validated landslide inventory, susceptibility zones, and regional rainfall-threshold bulletins.',
                'forecast,historical inventory,guidance',
                'Himalayan states, Northeast hills, Western Ghats',
                'Susceptibility polygon / regional bulletin',
                'Portal serves web views/apps (Bhooskhalan) without an unauthenticated JSON feed; automated ingestion awaits GSI API provisioning.'
            )
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO source_registry (
                source_id, source_name, authority, hazard_categories, access_method,
                auth_required, config_status, freshness_threshold_minutes,
                retrieval_frequency_minutes, source_url, terms_note,
                data_type, geographic_coverage, spatial_resolution, known_limitations
            ) VALUES (
                'SRC-IDM-DROUGHT',
                'India Drought Monitor (IIT Gandhinagar WCL)',
                'Water & Climate Lab, IIT Gandhinagar / IMD / CWC',
                'Drought',
                'Web visualization / spatial raster files (weekly CDI update)',
                0, 'NOT_CONFIGURED', 10080, 1440,
                'https://indiadroughtmonitor.in/',
                'Weekly Combined Drought Index (SPI, SRI, SSMI) referencing IMD rainfall & VIC soil moisture.',
                'observation,forecast',
                'All-India district & grid',
                'District / 0.25 deg weekly CDI grid',
                'No documented stable REST JSON API endpoint; direct SPI/SRI/SSMI integration awaits structured feed adapter.'
            )
            """
        )

        # Enrich existing source_registry rows cleanly
        source_meta_updates = (
            (
                "SRC-NDMA-SACHET",
                "warning",
                "All-India (36 States/UTs)",
                "CAP 1.2 Alert Polygon / State & District text",
                "Polygons are authoritative where <cap:polygon> exists; summary RSS items without polygon resolve strictly to STATE_LEVEL_DATA or remain unattributed.",
            ),
            (
                "SRC-USGS-EQ",
                "observation,historical inventory",
                "India & Tectonic Margin (6N-38N, 68E-98E)",
                "Point Epicentre (lat, lon, depth km)",
                "Earthquake occurrence prediction is scientifically unsupported. Offshore/cross-border events retain OUTSIDE_INDIA / BORDER_OR_OFFSHORE classification.",
            ),
            (
                "SRC-GDACS-IND",
                "warning,historical inventory",
                "India (ISO3=IND filtered)",
                "Event point / alert level",
                "Global rapid alerts; older completed historical archives decay cleanly into HISTORICAL/STALE classification.",
            ),
            (
                "SRC-OM-FLOOD",
                "observation,forecast",
                "Selected Indian River Basin Nodes (Ganga, Brahmaputra, Godavari, Krishna, Musi)",
                "Basin hydrological discharge (m3/s, GloFAS 0.05 deg)",
                "Modeled river discharge screening index ONLY. Does not replace physical CWC stage/danger-level gauges.",
            ),
            (
                "SRC-NASA-EONET",
                "observation",
                "India BBox (68E-98E, 6N-38N)",
                "Satellite event coordinate / polygon",
                "Satellite thermal/event screening; requires boundary verification inside India and ground confirmation.",
            ),
            (
                "SRC-IMD-API",
                "observation,warning,forecast",
                "All-India Districts, Stations, Coasts",
                "AWS/ARG Station & District Level",
                "Requires official IMD portal registration, static public IP whitelisting, X-API-KEY, and dynamic JWT token.",
            ),
            (
                "SRC-NASA-FIRMS",
                "observation",
                "All-India VIIRS SNPP / MODIS thermal pixels",
                "375m VIIRS / 1km MODIS thermal pixel",
                "A satellite thermal anomaly is NOT automatically a confirmed forest fire; requires repeat detection correlation and FSI/forest beat verification. Requires AAROH_NASA_FIRMS_MAP_KEY.",
            ),
            (
                "SRC-CWC-WRIS",
                "observation,forecast",
                "All-India CWC River Gauge & Flood Forecast Stations",
                "River gauge station & basin inflow",
                "Public FFS web portal requires interactive/token onboarding; automated gauge ingestion awaits AAROH_CWC_API_TOKEN.",
            ),
            (
                "SRC-INCOIS-ITEWC",
                "warning,observation",
                "Indian Ocean Coastal Belts & Island Territories",
                "Tide Gauge / BPR Ocean Buoy / Coastal Zone",
                "Direct TLS endpoint fails standard handshake / relies on stakeholder ITEWC push. Never substitute synthetic tsunami warnings.",
            ),
            (
                "SRC-NCS-SEISMO",
                "observation",
                "India National Seismological Network",
                "Seismic station waveform / epicentre",
                "Direct TLS/API access restricted; supplemented by open USGS FDSN + NDMA SACHET CAP.",
            ),
            (
                "SRC-FSI-FIRE",
                "warning,observation",
                "Indian Forest Cover & Fire-Prone Beats",
                "Beat / Forest Compartment alert",
                "Alert dissemination restricted to registered nodal forest officers; fire danger ratings distinct from satellite hotspots.",
            ),
        )
        for sid, dtype, gcov, sres, lim in source_meta_updates:
            conn.execute(
                """
                UPDATE source_registry
                SET data_type = ?, geographic_coverage = ?, spatial_resolution = ?, known_limitations = ?
                WHERE source_id = ?
                """,
                (dtype, gcov, sres, lim, sid),
            )

        # Seed verified location_registry entries (Yamnampet strictly separated from Hyderabad district!)
        seeded_locations = (
            ("LOC-IN", "COUNTRY", "India (National)", None, None, None, 22.3511, 78.6677, "COUNTRY", "GeoBoundaries IND-ADM0", 1, "National India boundary root"),
            ("LOC-STATE-TG", "STATE", "Telangana", "Telangana", None, "LOC-IN", 17.8749, 79.1041, "STATE", "GeoBoundaries IND-ADM1", 1, "Telangana state boundary"),
            ("yamnampet-tg", "WEATHER_STATION", "Yamnampet AWS Pilot Sector, Ghatkesar", "Telangana", "Medchal-Malkajgiri", "LOC-STATE-TG", 17.4547, 78.6611, "STATION", "Open-Meteo / Pilot Site", 1, "Primary calibrated site for Phase 1A/2A heatwave ML models; NOT in Hyderabad district"),
            ("hyderabad-tg", "CITY_TOWN", "Hyderabad Urban Grid, Telangana", "Telangana", "Hyderabad", "LOC-STATE-TG", 17.3850, 78.4867, "DISTRICT_GRID", "Open-Meteo Grid", 1, "Hyderabad district coordinate point (outside Yamnampet ML training coverage)"),
            ("musi-hyderabad-tg", "RIVER_GAUGE", "Musi Sub-Basin Point (Hyderabad)", "Telangana", "Hyderabad", "LOC-STATE-TG", 17.3753, 78.4744, "BASIN_NODE", "Open-Meteo GloFAS", 1, "GloFAS modeled discharge grid point near Musi basin in Hyderabad"),
            ("godavari-eturnagaram-tg", "RIVER_GAUGE", "Godavari Basin Point (Eturnagaram, Mulugu)", "Telangana", "Mulugu", "LOC-STATE-TG", 18.3380, 80.4360, "BASIN_NODE", "Open-Meteo GloFAS", 1, "GloFAS modeled discharge grid point along Godavari basin in Telangana"),
            ("nagpur-mh", "CITY_TOWN", "Nagpur, Vidarbha, Maharashtra", "Maharashtra", "Nagpur", "LOC-IN", 21.1458, 79.0882, "DISTRICT_GRID", "Open-Meteo Grid", 1, "Nagpur meteorological telemetry point"),
            ("ahmedabad-gj", "CITY_TOWN", "Ahmedabad, Gujarat", "Gujarat", "Ahmedabad", "LOC-IN", 23.0225, 72.5714, "DISTRICT_GRID", "Open-Meteo Grid", 1, "Ahmedabad meteorological telemetry point"),
            ("jaipur-rj", "CITY_TOWN", "Jaipur, Rajasthan", "Rajasthan", "Jaipur", "LOC-IN", 26.9124, 75.7873, "DISTRICT_GRID", "Open-Meteo Grid", 1, "Jaipur meteorological telemetry point"),
            ("delhi-dl", "CITY_TOWN", "New Delhi, Delhi", "Delhi", "New Delhi", "LOC-IN", 28.6139, 77.2090, "DISTRICT_GRID", "Open-Meteo Grid", 1, "New Delhi meteorological telemetry point"),
            ("bhubaneswar-od", "CITY_TOWN", "Bhubaneswar, Khordha, Odisha", "Odisha", "Khordha", "LOC-IN", 20.2961, 85.8245, "DISTRICT_GRID", "Open-Meteo Grid", 1, "Bhubaneswar meteorological telemetry point"),
            ("chennai-tn", "COASTAL_POINT", "Chennai Coastal & City Point, Tamil Nadu", "Tamil Nadu", "Chennai", "LOC-IN", 13.0827, 80.2707, "DISTRICT_GRID", "Open-Meteo Grid", 1, "Chennai meteorological & coastal monitoring point"),
            ("patna-br", "CITY_TOWN", "Patna, Bihar", "Bihar", "Patna", "LOC-IN", 25.5941, 85.1376, "DISTRICT_GRID", "Open-Meteo Grid", 1, "Patna meteorological point; Bihar jurisdiction only"),
            ("guwahati-as", "CITY_TOWN", "Guwahati, Kamrup Metropolitan, Assam", "Assam", "Kamrup Metropolitan", "LOC-IN", 26.1445, 91.7362, "DISTRICT_GRID", "Open-Meteo Grid", 1, "Guwahati meteorological point; Assam jurisdiction only"),
            ("godavari-polavaram-ap", "RIVER_GAUGE", "Godavari Basin Point (Polavaram/Rajahmundry)", "Andhra Pradesh", "East Godavari", "LOC-IN", 17.0000, 81.7800, "BASIN_NODE", "Open-Meteo GloFAS", 1, "Lower Godavari GloFAS discharge point"),
            ("krishna-vijayawada-ap", "RIVER_GAUGE", "Krishna Basin Point (Vijayawada)", "Andhra Pradesh", "NTR", "LOC-IN", 16.5100, 80.6200, "BASIN_NODE", "Open-Meteo GloFAS", 1, "Lower Krishna GloFAS discharge point"),
        )
        for loc_row in seeded_locations:
            conn.execute(
                """
                INSERT OR IGNORE INTO location_registry (
                    location_id, location_type, canonical_name, state, district,
                    parent_location_id, latitude, longitude, geographic_precision,
                    source_provider, is_verified_boundary, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*loc_row, now),
            )

        # Seed honest 9-hazard model_registry (strict coverage & NOT READY disclosures)
        seeded_models = (
            (
                "MOD-HW-1D-RF",
                "Yamnampet 1-Day Random Forest Max Temp",
                "1.0 (Phase 1A)",
                "Heatwave",
                "backend/historical_ml_training_data.csv (969 rows, Yamnampet climate)",
                "Multi-year historical daily window (80/20 chronological split)",
                "Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana ONLY (17.4547, 78.6611)",
                json.dumps(["yamnampet-tg"]),
                "Single point station (Yamnampet)",
                "Next-day maximum air temperature (deg C)",
                json.dumps({"note": "Chronological 80/20 split evaluated in train_model.py for Yamnampet only"}),
                "Chronological 80/20 holdout (no geographic generalization test across cities)",
                "Valid ONLY at Yamnampet coordinates. Not re-calibrated or validated for Hyderabad city, other Telangana districts, or Patna/other states.",
                "backend/temperature_model.pkl",
                "0EC4DD614E821E22DFA5AC52ED3D0400AEAD1211565402D2783C269480E5878D",
                "DEPLOYED_LOCAL_ONLY",
            ),
            (
                "MOD-HW-3D-RIDGE",
                "Yamnampet 3-Day Hybrid RidgeCV Max Temp",
                "2.0 (Phase 2A)",
                "Heatwave",
                "backend/historical_3day_weather.csv (4,345 rows, 2015-2026) + openmeteo_previous_runs_2022_2026.csv (1,788 rows)",
                "2015-01-14 to 2026-11-23 (out-of-sample test 2025-01-01 to 2026-11-23, 689 rows)",
                "Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana ONLY (17.4547, 78.6611)",
                json.dumps(["yamnampet-tg"]),
                "Single point station (Yamnampet)",
                "Day +1, +2, +3 maximum air temperature (deg C)",
                json.dumps({
                    "day_1": {"mae": 0.8066, "rmse": 1.0523, "r2": 0.8932, "openmeteo_nwp_mae": 0.8086},
                    "day_2": {"mae": 0.9065, "rmse": 1.1933, "r2": 0.8625, "openmeteo_nwp_mae": 0.92},
                    "day_3": {"mae": 1.0054, "rmse": 1.2916, "r2": 0.8387, "openmeteo_nwp_mae": 1.0424},
                }),
                "Chronological 2025-2026 out-of-sample test + TimeSeriesSplit expanding CV vs Persistence & Open-Meteo NWP",
                "Marginal bias-correction gain over raw Open-Meteo NWP (~0.01-0.04 C MAE); trained solely on Yamnampet data. Blocked outside Yamnampet.",
                "backend/temperature_3day_model.pkl",
                "A97420DE0DBE8A8C20494A6474865A66441B1A588438344270054FD2FFB45B74",
                "DEPLOYED_LOCAL_ONLY",
            ),
            (
                "MOD-FL-NA",
                "Flood Hydrological Forecast Model",
                "0.0 (Not Ready)",
                "Flood",
                "Unavailable (lacks CWC gauge stage & discharge history + flooded inundation labels)",
                "None",
                "None validated",
                json.dumps([]),
                "River Gauge / Basin",
                "River water level / Flood exceedance",
                json.dumps({}),
                "Pending CWC/India-WRIS gauge & inundation dataset acquisition",
                "Rainfall alone is not a valid river flood predictor; uses live Open-Meteo GloFAS discharge screening + NDMA SACHET CWC CAP bulletins.",
                None,
                None,
                "MODEL_NOT_READY",
            ),
            (
                "MOD-CY-NA",
                "Tropical Cyclone Track & Intensity Model",
                "0.0 (Official IMD Feed Only)",
                "Cyclone",
                "Deferred to IMD RSMC New Delhi numerical & synoptic track bulletins",
                "None",
                "None local",
                json.dumps([]),
                "Cyclone track / Coastal zone",
                "Track & Wind Speed",
                json.dumps({}),
                "Uses authoritative IMD/NDMA SACHET/GDACS bulletins only",
                "Independent synthetic cyclone tracks are prohibited.",
                None,
                None,
                "OFFICIAL_FEED_ONLY",
            ),
            (
                "MOD-EQ-NA",
                "Earthquake Occurrence Prediction",
                "0.0 (Scientifically Unsupported)",
                "Earthquake",
                "Not Applicable — USGS FDSN & NCS provide post-rupture seismic catalogs only",
                "None",
                "None",
                json.dumps([]),
                "Seismic Epicentre",
                "None",
                json.dumps({}),
                "No prediction model permitted",
                "Earthquake date/time/magnitude prediction is scientifically unachievable; displays recorded seismic catalogs and BIS IS-1893 zone context only.",
                None,
                None,
                "NO_PREDICTION_MODEL",
            ),
            (
                "MOD-LS-NA",
                "Landslide Rainfall-Threshold & Susceptibility Model",
                "0.0 (Not Ready)",
                "Landslide",
                "Unavailable (requires GSI field-validated landslide event inventory & DEM slope/lithology layers)",
                "None",
                "None validated",
                json.dumps([]),
                "Slope / Hill corridor",
                "Landslide initiation probability",
                json.dumps({}),
                "Pending GSI Bhusanket labelled historical inventory",
                "Susceptibility maps cannot be framed as imminent warnings.",
                None,
                None,
                "MODEL_NOT_READY",
            ),
            (
                "MOD-DR-NA",
                "Combined Drought Index (CDI) & Outlook Model",
                "0.0 (Not Ready)",
                "Drought",
                "Unavailable (requires multi-year SPI/SRI/SSMI reference baseline & agricultural declaration labels)",
                "None",
                "None validated",
                json.dumps([]),
                "District / Block",
                "CDI / SPI drought class",
                json.dumps({}),
                "Pending IMD SPI / India Drought Monitor CDI historical series",
                "Requires documented reference climatology period (e.g., 30-year rainfall baseline).",
                None,
                None,
                "MODEL_NOT_READY",
            ),
            (
                "MOD-FF-NA",
                "Forest Fire Risk & Spread Model",
                "0.0 (Not Ready)",
                "Forest Fire",
                "Unavailable (requires FSI confirmed ground-fire logs correlated with VIIRS/MODIS FRP & fuel moisture)",
                "None",
                "None validated",
                json.dumps([]),
                "375m Pixel / Forest Beat",
                "Confirmed wildfire probability",
                json.dumps({}),
                "Pending NASA FIRMS + FSI ground confirmation labels",
                "Distinguishes unconfirmed satellite thermal hotspots from verified forest fires.",
                None,
                None,
                "MODEL_NOT_READY",
            ),
            (
                "MOD-SS-NA",
                "Severe Thunderstorm / Lightning Nowcast Model",
                "0.0 (Not Ready)",
                "Severe Storm",
                "Unavailable (requires Doppler radar reflectivity & lightning strike time-series)",
                "None",
                "None validated",
                json.dumps([]),
                "District Nowcast (2-3h)",
                "Convective storm / lightning occurrence",
                json.dumps({}),
                "Pending IMD radar/lightning feed integration",
                "Relies on NDMA SACHET CAP nowcasts and NASA EONET severe storm events.",
                None,
                None,
                "MODEL_NOT_READY",
            ),
            (
                "MOD-TS-NA",
                "Tsunami Inundation / Warning Model",
                "0.0 (Official INCOIS Only)",
                "Tsunami",
                "Deferred to INCOIS ITEWC deep-ocean BPR & tide gauge bulletins",
                "None",
                "None local",
                json.dumps([]),
                "Coastal Zone / Island",
                "None",
                json.dumps({}),
                "Uses authoritative INCOIS/SACHET/USGS tsunamigenic advisories only",
                "Never generate synthetic tsunami predictions or warnings.",
                None,
                None,
                "OFFICIAL_FEED_ONLY",
            ),
        )
        for mod_row in seeded_models:
            conn.execute(
                """
                INSERT OR IGNORE INTO model_registry (
                    model_id, model_name, model_version, hazard_type,
                    training_dataset, training_period, geographic_coverage,
                    validated_location_ids, spatial_resolution, target_variable,
                    evaluation_metrics_json, validation_method, known_limitations,
                    artifact_path, artifact_sha256, deployment_status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*mod_row, now),
            )

        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (7, 'kavach_location_obs_model_registry', ?)",
            (now,),
        )

    if 8 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS historical_weather_observations (
                weather_obs_id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL REFERENCES source_registry(source_id) ON DELETE RESTRICT,
                location_id TEXT NOT NULL REFERENCES location_registry(location_id) ON DELETE RESTRICT,
                location_name TEXT NOT NULL,
                state TEXT,
                district TEXT,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                observed_date TEXT NOT NULL,
                timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
                temperature_2m_max REAL NOT NULL,
                temperature_2m_min REAL NOT NULL,
                temperature_2m_mean REAL NOT NULL,
                relative_humidity_2m_mean REAL NOT NULL,
                wind_speed_10m_max REAL NOT NULL,
                shortwave_radiation_sum REAL NOT NULL,
                temperature_unit TEXT NOT NULL DEFAULT '°C',
                humidity_unit TEXT NOT NULL DEFAULT '%',
                wind_speed_unit TEXT NOT NULL DEFAULT 'km/h',
                radiation_unit TEXT NOT NULL DEFAULT 'MJ/m²',
                data_classification TEXT NOT NULL DEFAULT 'HISTORICAL'
                    CHECK (data_classification IN ('HISTORICAL', 'LIVE')),
                quality_status TEXT NOT NULL DEFAULT 'VERIFIED',
                provider_name TEXT NOT NULL DEFAULT 'Open-Meteo Historical Weather API',
                api_endpoint TEXT NOT NULL,
                is_forecast INTEGER NOT NULL DEFAULT 0 CHECK (is_forecast IN (0, 1)),
                retrieved_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (source_id, location_id, observed_date)
            );
            CREATE INDEX IF NOT EXISTS idx_hist_weather_loc_date
                ON historical_weather_observations (location_id, observed_date DESC);
            CREATE INDEX IF NOT EXISTS idx_hist_weather_geo_date
                ON historical_weather_observations (state, district, observed_date DESC);
            """
        )
        conn.execute(
            """
            UPDATE source_registry
            SET access_method = 'Open-Meteo Historical Weather API (ERA5 daily archive) + Forecast API',
                retrieval_frequency_minutes = 360,
                freshness_threshold_minutes = 4320,
                data_type = 'observation,historical'
            WHERE source_id = 'SRC-OPENMETEO-WEATHER'
            """
        )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (8, 'kavach_historical_weather_archival', ?)",
            (now,),
        )

    if 9 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS historical_dataset_versions (
                dataset_version_id TEXT PRIMARY KEY,
                dataset_name TEXT NOT NULL,
                hazard_type TEXT NOT NULL CHECK (hazard_type IN (
                    'Heatwave', 'Flood', 'Cyclone', 'Earthquake', 'Landslide',
                    'Drought', 'Forest Fire', 'Severe Storm', 'Tsunami', 'Multi-Hazard'
                )),
                version_tag TEXT NOT NULL,
                schema_version INTEGER NOT NULL DEFAULT 1,
                source_id TEXT REFERENCES source_registry(source_id) ON DELETE RESTRICT,
                collection_method TEXT NOT NULL,
                collected_at TEXT NOT NULL,
                geographic_coverage TEXT NOT NULL,
                date_start TEXT,
                date_end TEXT,
                valid_record_count INTEGER NOT NULL DEFAULT 0,
                rejected_record_count INTEGER NOT NULL DEFAULT 0,
                validation_status TEXT NOT NULL CHECK (validation_status IN (
                    'VALIDATED', 'PARTIAL', 'FAILED', 'DRAFT'
                )),
                checksum_sha256 TEXT,
                notes TEXT,
                created_at TEXT NOT NULL,
                UNIQUE (dataset_name, version_tag)
            );
            CREATE INDEX IF NOT EXISTS idx_hist_ds_versions_hazard
                ON historical_dataset_versions (hazard_type, collected_at DESC);

            CREATE TABLE IF NOT EXISTS historical_hazard_records (
                record_id TEXT PRIMARY KEY,
                dataset_version_id TEXT NOT NULL REFERENCES historical_dataset_versions(dataset_version_id) ON DELETE RESTRICT,
                hazard_type TEXT NOT NULL CHECK (hazard_type IN (
                    'Heatwave', 'Flood', 'Cyclone', 'Earthquake', 'Landslide',
                    'Drought', 'Forest Fire', 'Severe Storm', 'Tsunami'
                )),
                source_id TEXT NOT NULL REFERENCES source_registry(source_id) ON DELETE RESTRICT,
                source_record_id TEXT NOT NULL,
                location_id TEXT REFERENCES location_registry(location_id) ON DELETE RESTRICT,
                state TEXT,
                district TEXT,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                geo_verification_status TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                observed_date TEXT NOT NULL,
                timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
                data_classification TEXT NOT NULL DEFAULT 'HISTORICAL'
                    CHECK (data_classification = 'HISTORICAL'),
                quality_status TEXT NOT NULL CHECK (quality_status IN (
                    'VERIFIED', 'PROVISIONAL', 'UNVERIFIED_SCREENING'
                )),
                is_forecast INTEGER NOT NULL DEFAULT 0 CHECK (is_forecast = 0),
                measurements_json TEXT NOT NULL,
                attributes_json TEXT NOT NULL,
                dedup_key TEXT NOT NULL UNIQUE,
                retrieved_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_hist_hazard_geo_date
                ON historical_hazard_records (hazard_type, state, district, observed_date DESC);
            CREATE INDEX IF NOT EXISTS idx_hist_hazard_version
                ON historical_hazard_records (dataset_version_id, observed_date DESC);
            """
        )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (9, 'kavach_historical_dataset_foundation', ?)",
            (now,),
        )

    if 10 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS historical_nwp_forecast_runs (
                forecast_row_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                source_id TEXT NOT NULL REFERENCES source_registry(source_id) ON DELETE RESTRICT,
                model_id TEXT NOT NULL,
                model_cycle TEXT NOT NULL,
                location_id TEXT NOT NULL REFERENCES location_registry(location_id) ON DELETE RESTRICT,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                issue_time_utc TEXT NOT NULL,
                valid_time_utc TEXT NOT NULL,
                lead_time_hours INTEGER NOT NULL CHECK (lead_time_hours >= 0),
                variable_name TEXT NOT NULL,
                value REAL NOT NULL,
                unit TEXT NOT NULL,
                data_classification TEXT NOT NULL DEFAULT 'FORECAST_RUN'
                    CHECK (data_classification = 'FORECAST_RUN'),
                source_endpoint TEXT NOT NULL,
                raw_response_sha256 TEXT NOT NULL,
                retrieved_at_utc TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (source_id, model_id, location_id, issue_time_utc, valid_time_utc, variable_name)
            );
            CREATE INDEX IF NOT EXISTS idx_nwp_runs_loc_issue_valid
                ON historical_nwp_forecast_runs (location_id, issue_time_utc, valid_time_utc);
            CREATE INDEX IF NOT EXISTS idx_nwp_runs_run_id
                ON historical_nwp_forecast_runs (run_id, variable_name);
            """
        )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (10, 'kavach_nwp_forecast_run_archival', ?)",
            (now,),
        )

    if 11 not in applied:
        hwo_cols = _table_columns(conn, "historical_weather_observations")
        if "precipitation_sum" not in hwo_cols:
            conn.execute("ALTER TABLE historical_weather_observations ADD COLUMN precipitation_sum REAL")
        if "precipitation_unit" not in hwo_cols:
            conn.execute(
                "ALTER TABLE historical_weather_observations ADD COLUMN precipitation_unit TEXT NOT NULL DEFAULT 'mm'"
            )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (11, 'kavach_weather_precipitation_column', ?)",
            (now,),
        )
