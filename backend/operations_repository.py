"""Repository layer and SQLite backend for AAROH operations, auth, and RBAC.

Provides an abstract OperationsRepository interface so SQLite can be swapped for
PostgreSQL in a future phase without modifying Flask API routes.
Preserves all Phase 3A records using non-destructive migrations.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
from pathlib import Path
import os
import re
import sqlite3
from typing import Any, Protocol
import uuid
from zoneinfo import ZoneInfo

from werkzeug.security import check_password_hash, generate_password_hash

try:
    from .ingestion.geo import district_match_candidates, state_match_candidates
except ImportError:
    from ingestion.geo import district_match_candidates, state_match_candidates

BASE_DIR = Path(__file__).resolve().parent
_ENV_DB_PATH = os.getenv("AAROH_DB_PATH", "").strip()
DEFAULT_DB_PATH = Path(_ENV_DB_PATH) if _ENV_DB_PATH else BASE_DIR / "data" / "aaroh_ops.db"
TIMEZONE = ZoneInfo("Asia/Kolkata")

HAZARD_CATEGORIES = (
    "Heatwave",
    "Flood",
    "Cyclone",
    "Earthquake",
    "Landslide",
    "Drought",
    "Forest Fire",
    "Severe Storm",
)

ALL_HAZARD_CATEGORIES = HAZARD_CATEGORIES + ("Tsunami",)

SEVERITY_LEVELS = ("Low", "Moderate", "High", "Critical")

ALERT_STATUSES = ("New", "Under Review", "Approved", "Active", "Resolved", "Expired")
OFFICER_REVIEW_STATUSES = ("Pending Review", "Under Review", "Approved", "Rejected")
REVIEW_ACTIONS = ("start_review", "approve", "reject", "activate_response", "resolve")

INCIDENT_STATUSES = (
    "Reported",
    "Verified",
    "Response Initiated",
    "In Progress",
    "Resolved",
    "Closed",
)

ALLOWED_INCIDENT_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "Reported": ("Verified", "Closed"),
    "Verified": ("Response Initiated", "In Progress", "Resolved", "Closed"),
    "Response Initiated": ("In Progress", "Resolved", "Closed"),
    "In Progress": ("Resolved", "Closed"),
    "Resolved": ("Closed", "In Progress"),
    "Closed": (),
}

USER_ROLES = (
    "ADMIN",
    "DISASTER_MANAGEMENT_OFFICER",
    "DEPARTMENT_OFFICER",
    "FIELD_RESPONDER",
)

ACCOUNT_STATUSES = ("ACTIVE", "DISABLED")
PROGRESS_UPDATE_TYPES = ("DEPARTMENT_UPDATE", "FIELD_REPORT", "EVIDENCE")

WORKFLOW_DISCLAIMER = (
    "Incoming alerts represent informational telemetry only and do not constitute official "
    "government warnings. Officer approval activates an internal AAROH operational workflow "
    "only."
)

_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,39}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DUMMY_PASSWORD_HASH = generate_password_hash("dummy-timing-equalizer-secret")


class ValidationError(ValueError):
    """Raised when user input fails validation rules (HTTP 400)."""


class AuthenticationError(PermissionError):
    """Raised when authentication fails (HTTP 401)."""


class ForbiddenError(PermissionError):
    """Raised when an authenticated user lacks permission (HTTP 403)."""


class NotFoundError(LookupError):
    """Raised when a requested resource does not exist (HTTP 404)."""


class ConflictError(RuntimeError):
    """Raised when a workflow or uniqueness state conflict occurs (HTTP 409)."""


class OperationsRepository(Protocol):
    """Storage-agnostic interface for Alert Centre, Incidents, Auth, and Users."""

    def list_alerts(
        self,
        hazard: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        location: str | None = None,
        query: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def get_alert(self, alert_id: str) -> dict[str, Any]: ...

    def review_alert(
        self,
        alert_id: str,
        action: str,
        actor_user: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]: ...

    def list_incidents_for_user(
        self,
        current_user: dict[str, Any],
        hazard: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        location: str | None = None,
        query: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def create_incident(
        self,
        hazard_category: str,
        title: str,
        location: str,
        description: str,
        severity: str,
        actor_user: dict[str, Any],
        linked_alert_id: str | None = None,
        assigned_department: str | None = None,
        assigned_user_id: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> dict[str, Any]: ...

    def get_incident_for_user(
        self,
        incident_id: str,
        current_user: dict[str, Any],
    ) -> dict[str, Any]: ...

    def get_incident_history_for_user(
        self,
        incident_id: str,
        current_user: dict[str, Any],
    ) -> list[dict[str, Any]]: ...

    def update_incident_status(
        self,
        incident_id: str,
        new_status: str,
        actor_user: dict[str, Any],
        note: str,
    ) -> dict[str, Any]: ...

    def assign_incident(
        self,
        incident_id: str,
        assigned_department: str | None,
        assigned_user_id: str | None,
        actor_user: dict[str, Any],
        note: str,
    ) -> dict[str, Any]: ...

    def add_incident_progress_update(
        self,
        incident_id: str,
        update_type: str,
        note: str,
        actor_user: dict[str, Any],
    ) -> dict[str, Any]: ...


def _now_ist_iso() -> str:
    return datetime.now(TIMEZONE).isoformat(timespec="seconds")


def _clean_required_text(value: Any, field_name: str, min_len: int = 2, max_len: int = 500) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"'{field_name}' must be a string.")
    cleaned = value.strip()
    if len(cleaned) < min_len:
        raise ValidationError(f"'{field_name}' must be at least {min_len} characters.")
    if len(cleaned) > max_len:
        raise ValidationError(f"'{field_name}' must not exceed {max_len} characters.")
    return cleaned


def _validate_enum(value: Any, allowed: tuple[str, ...], field_name: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"'{field_name}' must be one of: {', '.join(allowed)}.")
    cleaned = value.strip()
    if cleaned not in allowed:
        raise ValidationError(f"Invalid '{field_name}': '{cleaned}'. Allowed: {', '.join(allowed)}.")
    return cleaned


def _validate_username(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("'username' must be a string.")
    cleaned = value.strip().lower()
    if not _USERNAME_RE.match(cleaned):
        raise ValidationError(
            "'username' must be 3-40 lowercase characters (a-z, 0-9, ., _, -) starting with a letter or digit."
        )
    return cleaned


def _validate_email(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("'email' must be a string.")
    cleaned = value.strip().lower()
    if len(cleaned) > 160 or not _EMAIL_RE.match(cleaned):
        raise ValidationError("'email' must be a valid email address.")
    return cleaned


def _validate_password(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("'password' must be a string.")
    if len(value) < 8 or len(value) > 128:
        raise ValidationError("'password' must be between 8 and 128 characters.")
    return value


def _sql_in_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def hash_refresh_token(raw_token: str) -> str:
    """Hash a refresh token with SHA-256 before persistence."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


_DEMO_SEED_ALERTS = (
    {
        "alert_id": "ALT-2026-001",
        "hazard_category": "Heatwave",
        "title": "Elevated Afternoon Heat Index Advisory (DEMO DATA)",
        "description": "Simulated multi-hour thermal stress scenario above 30°C WBGT threshold for outdoor work zones.",
        "affected_location": "Yamnampet, Ghatkesar, Telangana",
        "severity": "High",
        "source": "AAROH Simulation Feed (DEMO DATA)",
        "is_demo": 1,
        "created_at": "2026-11-25T09:15:00+05:30",
        "alert_status": "New",
        "officer_review_status": "Pending Review",
    },
    {
        "alert_id": "ALT-2026-002",
        "hazard_category": "Flood",
        "title": "Low-Lying Drainage Runoff Watch (DEMO DATA)",
        "description": "Simulated localized stormwater accumulation notice near peri-urban culvert corridor.",
        "affected_location": "Ghatkesar East Basin, Telangana",
        "severity": "Moderate",
        "source": "AAROH Simulation Feed (DEMO DATA)",
        "is_demo": 1,
        "created_at": "2026-11-25T10:00:00+05:30",
        "alert_status": "Under Review",
        "officer_review_status": "Under Review",
        "reviewed_by": "Duty Officer (Demo)",
        "reviewed_at": "2026-11-25T10:20:00+05:30",
        "review_reason": "Initial triage started for simulated drainage monitoring.",
    },
    {
        "alert_id": "ALT-2026-003",
        "hazard_category": "Severe Storm",
        "title": "Convective Gust & Feeder Line Risk (DEMO DATA)",
        "description": "Simulated severe thunderstorm gust scenario affecting overhead 33/11kV distribution feeders.",
        "affected_location": "Uppal–Ghatkesar Corridor, Telangana",
        "severity": "High",
        "source": "AAROH Simulation Feed (DEMO DATA)",
        "is_demo": 1,
        "created_at": "2026-11-25T11:10:00+05:30",
        "alert_status": "New",
        "officer_review_status": "Pending Review",
    },
    {
        "alert_id": "ALT-2026-004",
        "hazard_category": "Cyclone",
        "title": "Coastal Feeder Squall Preparedness Drill (DEMO DATA)",
        "description": "Simulated cyclone outer-band wind and surge readiness alert for regional coordination drill.",
        "affected_location": "Kakinada Coastal Sector (Demo Zone)",
        "severity": "Critical",
        "source": "AAROH Simulation Feed (DEMO DATA)",
        "is_demo": 1,
        "created_at": "2026-11-25T11:45:00+05:30",
        "alert_status": "New",
        "officer_review_status": "Pending Review",
    },
    {
        "alert_id": "ALT-2026-005",
        "hazard_category": "Earthquake",
        "title": "Minor Tremor Inspection Notice (DEMO DATA)",
        "description": "Simulated post-tremor structural safety inspection checklist for critical facilities.",
        "affected_location": "Medchal–Malkajgiri Sector (Demo Zone)",
        "severity": "Low",
        "source": "AAROH Simulation Feed (DEMO DATA)",
        "is_demo": 1,
        "created_at": "2026-11-25T12:30:00+05:30",
        "alert_status": "New",
        "officer_review_status": "Pending Review",
    },
    {
        "alert_id": "ALT-2026-006",
        "hazard_category": "Landslide",
        "title": "Slope Stability Watch After Saturation (DEMO DATA)",
        "description": "Simulated slope moisture threshold alert along hillside transport arterial.",
        "affected_location": "Ananthagiri Ghat Corridor (Demo Zone)",
        "severity": "Moderate",
        "source": "AAROH Simulation Feed (DEMO DATA)",
        "is_demo": 1,
        "created_at": "2026-11-25T13:15:00+05:30",
        "alert_status": "New",
        "officer_review_status": "Pending Review",
    },
    {
        "alert_id": "ALT-2026-007",
        "hazard_category": "Drought",
        "title": "Reservoir & Borewell Stress Notice (DEMO DATA)",
        "description": "Simulated 30-day soil moisture deficit notification for rural water tanker scheduling.",
        "affected_location": "Nalgonda Outer Cluster (Demo Zone)",
        "severity": "Moderate",
        "source": "AAROH Simulation Feed (DEMO DATA)",
        "is_demo": 1,
        "created_at": "2026-11-25T14:00:00+05:30",
        "alert_status": "New",
        "officer_review_status": "Pending Review",
    },
    {
        "alert_id": "ALT-2026-008",
        "hazard_category": "Forest Fire",
        "title": "Dry Scrubland Thermal Hotspot Alert (DEMO DATA)",
        "description": "Simulated dry biomass ignition risk notice near reserve forest perimeter.",
        "affected_location": "Keesara Reserve Perimeter (Demo Zone)",
        "severity": "High",
        "source": "AAROH Simulation Feed (DEMO DATA)",
        "is_demo": 1,
        "created_at": "2026-11-25T15:05:00+05:30",
        "alert_status": "New",
        "officer_review_status": "Pending Review",
    },
)


class SQLiteOperationsRepository:
    """SQLite-backed operational & auth store with parameterized SQL and transactions."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema_and_seed()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
        rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return {row["name"] for row in rows}

    def _init_schema_and_seed(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    username TEXT NOT NULL UNIQUE,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ({_sql_in_list(USER_ROLES)})),
                    department TEXT,
                    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ({_sql_in_list(ACCOUNT_STATUSES)})),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_login_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_users_role_status
                    ON users (role, status);

                CREATE TABLE IF NOT EXISTS refresh_tokens (
                    token_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
                    token_hash TEXT NOT NULL UNIQUE,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT,
                    replaced_by_token_id TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_refresh_tokens_user
                    ON refresh_tokens (user_id, revoked_at);

                CREATE TABLE IF NOT EXISTS alerts (
                    alert_id TEXT PRIMARY KEY,
                    hazard_category TEXT NOT NULL CHECK (hazard_category IN ({_sql_in_list(ALL_HAZARD_CATEGORIES)})),
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    affected_location TEXT NOT NULL,
                    severity TEXT NOT NULL CHECK (severity IN ({_sql_in_list(SEVERITY_LEVELS)})),
                    source TEXT NOT NULL,
                    is_demo INTEGER NOT NULL DEFAULT 1 CHECK (is_demo IN (0, 1)),
                    created_at TEXT NOT NULL,
                    alert_status TEXT NOT NULL CHECK (alert_status IN ({_sql_in_list(ALERT_STATUSES)})),
                    officer_review_status TEXT NOT NULL CHECK (officer_review_status IN ({_sql_in_list(OFFICER_REVIEW_STATUSES)})),
                    reviewed_by TEXT,
                    reviewed_at TEXT,
                    review_reason TEXT,
                    operational_response_active INTEGER NOT NULL DEFAULT 0 CHECK (operational_response_active IN (0, 1)),
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_alerts_filters
                    ON alerts (hazard_category, severity, alert_status);
                CREATE INDEX IF NOT EXISTS idx_alerts_location
                    ON alerts (affected_location);

                CREATE TABLE IF NOT EXISTS alert_review_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_id TEXT NOT NULL REFERENCES alerts(alert_id) ON DELETE RESTRICT,
                    action TEXT NOT NULL CHECK (action IN ({_sql_in_list(REVIEW_ACTIONS)})),
                    previous_alert_status TEXT NOT NULL,
                    new_alert_status TEXT NOT NULL,
                    previous_review_status TEXT NOT NULL,
                    new_review_status TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    actor_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                    auth_verified INTEGER NOT NULL DEFAULT 0 CHECK (auth_verified IN (0, 1)),
                    reason TEXT NOT NULL,
                    acted_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_alert_review_history_alert
                    ON alert_review_history (alert_id, id);

                CREATE TABLE IF NOT EXISTS incidents (
                    incident_id TEXT PRIMARY KEY,
                    hazard_category TEXT NOT NULL CHECK (hazard_category IN ({_sql_in_list(ALL_HAZARD_CATEGORIES)})),
                    title TEXT NOT NULL,
                    location TEXT NOT NULL,
                    description TEXT NOT NULL,
                    severity TEXT NOT NULL CHECK (severity IN ({_sql_in_list(SEVERITY_LEVELS)})),
                    status TEXT NOT NULL CHECK (status IN ({_sql_in_list(INCIDENT_STATUSES)})),
                    reported_by TEXT NOT NULL,
                    reported_by_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                    assigned_department TEXT,
                    assigned_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                    linked_alert_id TEXT REFERENCES alerts(alert_id) ON DELETE RESTRICT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_incidents_filters
                    ON incidents (hazard_category, severity, status);

                CREATE TABLE IF NOT EXISTS incident_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_id TEXT NOT NULL REFERENCES incidents(incident_id) ON DELETE RESTRICT,
                    action TEXT NOT NULL CHECK (action IN ('created', 'status_updated', 'assigned', 'progress_update')),
                    previous_status TEXT,
                    new_status TEXT NOT NULL CHECK (new_status IN ({_sql_in_list(INCIDENT_STATUSES)})),
                    actor TEXT NOT NULL,
                    actor_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT,
                    auth_verified INTEGER NOT NULL DEFAULT 0 CHECK (auth_verified IN (0, 1)),
                    update_type TEXT NOT NULL DEFAULT 'lifecycle',
                    note TEXT NOT NULL,
                    changed_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_incident_history_inc
                    ON incident_history (incident_id, id);
                """
            )

            # Non-destructive migrations for databases created during Phase 3A
            alerts_cols = self._table_columns(conn, "alerts")
            if "reviewed_by_user_id" not in alerts_cols:
                conn.execute(
                    "ALTER TABLE alerts ADD COLUMN reviewed_by_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT"
                )
            if "review_auth_verified" not in alerts_cols:
                conn.execute(
                    "ALTER TABLE alerts ADD COLUMN review_auth_verified INTEGER NOT NULL DEFAULT 0"
                )

            arh_cols = self._table_columns(conn, "alert_review_history")
            if "actor_user_id" not in arh_cols:
                conn.execute(
                    "ALTER TABLE alert_review_history ADD COLUMN actor_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT"
                )
            if "auth_verified" not in arh_cols:
                conn.execute(
                    "ALTER TABLE alert_review_history ADD COLUMN auth_verified INTEGER NOT NULL DEFAULT 0"
                )

            inc_cols = self._table_columns(conn, "incidents")
            if "reported_by_user_id" not in inc_cols:
                conn.execute(
                    "ALTER TABLE incidents ADD COLUMN reported_by_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT"
                )
            if "assigned_department" not in inc_cols:
                conn.execute("ALTER TABLE incidents ADD COLUMN assigned_department TEXT")
            if "assigned_user_id" not in inc_cols:
                conn.execute(
                    "ALTER TABLE incidents ADD COLUMN assigned_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_incidents_scope ON incidents (assigned_department, assigned_user_id, reported_by_user_id)"
            )

            ih_cols = self._table_columns(conn, "incident_history")
            if "actor_user_id" not in ih_cols:
                conn.execute(
                    "ALTER TABLE incident_history ADD COLUMN actor_user_id TEXT REFERENCES users(user_id) ON DELETE RESTRICT"
                )
            if "auth_verified" not in ih_cols:
                conn.execute(
                    "ALTER TABLE incident_history ADD COLUMN auth_verified INTEGER NOT NULL DEFAULT 0"
                )
            if "update_type" not in ih_cols:
                conn.execute(
                    "ALTER TABLE incident_history ADD COLUMN update_type TEXT NOT NULL DEFAULT 'lifecycle'"
                )

            existing_count = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
            if existing_count == 0:
                for seed in _DEMO_SEED_ALERTS:
                    conn.execute(
                        """
                        INSERT INTO alerts (
                            alert_id, hazard_category, title, description,
                            affected_location, severity, source, is_demo,
                            created_at, alert_status, officer_review_status,
                            reviewed_by, reviewed_at, review_reason,
                            review_auth_verified, operational_response_active, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)
                        """,
                        (
                            seed["alert_id"],
                            seed["hazard_category"],
                            seed["title"],
                            seed["description"],
                            seed["affected_location"],
                            seed["severity"],
                            seed["source"],
                            seed["is_demo"],
                            seed["created_at"],
                            seed["alert_status"],
                            seed["officer_review_status"],
                            seed.get("reviewed_by"),
                            seed.get("reviewed_at"),
                            seed.get("review_reason"),
                            seed.get("reviewed_at") or seed["created_at"],
                        ),
                    )
                    if seed.get("reviewed_by"):
                        conn.execute(
                        """
                        INSERT INTO alert_review_history (
                            alert_id, action, previous_alert_status, new_alert_status,
                            previous_review_status, new_review_status, actor, actor_user_id,
                            auth_verified, reason, acted_at
                        ) VALUES (?, 'start_review', 'New', 'Under Review', 'Pending Review', 'Under Review', ?, NULL, 0, ?, ?)
                        """,
                            (
                                seed["alert_id"],
                                seed["reviewed_by"],
                                seed["review_reason"],
                                seed["reviewed_at"],
                            ),
                        )

            try:
                from .migrations import apply_master_migrations
            except ImportError:
                from migrations import apply_master_migrations
            apply_master_migrations(conn)

    # ------------------------------------------------------------------
    # Row serializers (never expose password_hash or token_hash)
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "user_id": row["user_id"],
            "full_name": row["full_name"],
            "username": row["username"],
            "email": row["email"],
            "role": row["role"],
            "department": row["department"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_login_at": row["last_login_at"],
        }

    @staticmethod
    def _row_to_alert(row: sqlite3.Row) -> dict[str, Any]:
        is_demo = bool(row["is_demo"])
        op_active = bool(row["operational_response_active"])
        review_auth = bool(row["review_auth_verified"]) if "review_auth_verified" in row.keys() else False
        is_expired = bool(row["is_expired"]) if "is_expired" in row.keys() else False
        raw_class = (
            str(row["data_classification"]).strip().upper()
            if "data_classification" in row.keys() and row["data_classification"]
            else ("DEMO" if is_demo else "LIVE")
        )
        if is_demo or raw_class == "DEMO":
            record_class = "DEMO"
            compat_class = "DEMO DATA"
        elif raw_class == "HISTORICAL":
            record_class = "HISTORICAL"
            compat_class = "HISTORICAL"
        elif raw_class == "STALE" or is_expired or row["alert_status"] == "Expired":
            record_class = "STALE"
            compat_class = "STALE"
        else:
            record_class = raw_class
            compat_class = raw_class
        return {
            "alert_id": row["alert_id"],
            "hazard_category": row["hazard_category"],
            "title": row["title"],
            "description": row["description"],
            "affected_location": row["affected_location"],
            "severity": row["severity"],
            "source": row["source"],
            "is_demo": is_demo,
            "is_expired": is_expired,
            "valid_until": row["valid_until"] if "valid_until" in row.keys() else None,
            "event_id": row["event_id"] if "event_id" in row.keys() else None,
            "data_classification": compat_class,
            "record_classification": record_class,
            "created_at": row["created_at"],
            "alert_status": row["alert_status"],
            "officer_review_status": row["officer_review_status"],
            "reviewed_by": row["reviewed_by"],
            "reviewed_by_user_id": row["reviewed_by_user_id"] if "reviewed_by_user_id" in row.keys() else None,
            "reviewed_at": row["reviewed_at"],
            "review_reason": row["review_reason"],
            "identity_verified": review_auth,
            "review_provenance": (
                "Authenticated Officer"
                if review_auth
                else ("Unverified Pre-Auth Record" if row["reviewed_by"] else "Pending Review")
            ),
            "operational_response_active": op_active,
            "state": row["state"] if "state" in row.keys() else None,
            "district": row["district"] if "district" in row.keys() else None,
            "record_stage": (
                "Approved Internal AAROH Operational Response"
                if op_active or row["officer_review_status"] == "Approved"
                else "Incoming Information Alert (Not an Official Warning)"
            ),
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _row_to_review_entry(row: sqlite3.Row) -> dict[str, Any]:
        auth_verified = bool(row["auth_verified"]) if "auth_verified" in row.keys() else False
        return {
            "id": row["id"],
            "alert_id": row["alert_id"],
            "action": row["action"],
            "previous_alert_status": row["previous_alert_status"],
            "new_alert_status": row["new_alert_status"],
            "previous_review_status": row["previous_review_status"],
            "new_review_status": row["new_review_status"],
            "actor": row["actor"],
            "actor_user_id": row["actor_user_id"] if "actor_user_id" in row.keys() else None,
            "identity_verified": auth_verified,
            "provenance": "Authenticated Officer" if auth_verified else "Unverified Pre-Auth Record",
            "reason": row["reason"],
            "acted_at": row["acted_at"],
        }

    @staticmethod
    def _row_to_incident(row: sqlite3.Row) -> dict[str, Any]:
        reported_user_id = row["reported_by_user_id"] if "reported_by_user_id" in row.keys() else None
        auth_verified = reported_user_id is not None
        return {
            "incident_id": row["incident_id"],
            "hazard_category": row["hazard_category"],
            "title": row["title"],
            "location": row["location"],
            "description": row["description"],
            "severity": row["severity"],
            "status": row["status"],
            "reported_by": row["reported_by"],
            "reported_by_user_id": reported_user_id,
            "identity_verified": auth_verified,
            "provenance": "Authenticated User" if auth_verified else "Unverified Pre-Auth Record",
            "assigned_department": row["assigned_department"] if "assigned_department" in row.keys() else None,
            "assigned_user_id": row["assigned_user_id"] if "assigned_user_id" in row.keys() else None,
            "linked_alert_id": row["linked_alert_id"],
            "state": row["state"] if "state" in row.keys() else None,
            "district": row["district"] if "district" in row.keys() else None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _row_to_incident_history(row: sqlite3.Row) -> dict[str, Any]:
        auth_verified = bool(row["auth_verified"]) if "auth_verified" in row.keys() else False
        return {
            "id": row["id"],
            "incident_id": row["incident_id"],
            "action": row["action"],
            "previous_status": row["previous_status"],
            "new_status": row["new_status"],
            "actor": row["actor"],
            "actor_user_id": row["actor_user_id"] if "actor_user_id" in row.keys() else None,
            "identity_verified": auth_verified,
            "provenance": "Authenticated User" if auth_verified else "Unverified Pre-Auth Record",
            "update_type": row["update_type"] if "update_type" in row.keys() else "lifecycle",
            "note": row["note"],
            "changed_at": row["changed_at"],
        }

    # ------------------------------------------------------------------
    # Users, Auth & Refresh Token Management
    # ------------------------------------------------------------------

    def create_user(
        self,
        full_name: str,
        username: str,
        email: str,
        password: str,
        role: str = "FIELD_RESPONDER",
        department: str | None = None,
        status: str = "ACTIVE",
        allow_privileged: bool = False,
    ) -> dict[str, Any]:
        cleaned_name = _clean_required_text(full_name, "full_name", min_len=2, max_len=120)
        cleaned_username = _validate_username(username)
        cleaned_email = _validate_email(email)
        cleaned_password = _validate_password(password)
        cleaned_role = _validate_enum(role, USER_ROLES, "role")
        cleaned_status = _validate_enum(status, ACCOUNT_STATUSES, "status")

        if not allow_privileged:
            if cleaned_role != "FIELD_RESPONDER":
                raise ForbiddenError("Public registration only permits the FIELD_RESPONDER role.")
            if department is not None and str(department).strip():
                raise ForbiddenError("Public registration cannot assign a department.")

        cleaned_department: str | None = None
        if department is not None and str(department).strip():
            cleaned_department = _clean_required_text(department, "department", min_len=2, max_len=80)

        now = _now_ist_iso()
        user_id = f"USR-{uuid.uuid4().hex[:12].upper()}"
        password_hash = generate_password_hash(cleaned_password)

        with self._connect() as conn:
            dup = conn.execute(
                "SELECT 1 FROM users WHERE username = ? OR email = ?",
                (cleaned_username, cleaned_email),
            ).fetchone()
            if dup is not None:
                raise ConflictError("Username or email is already registered.")

            conn.execute(
                """
                INSERT INTO users (
                    user_id, full_name, username, email, password_hash,
                    role, department, status, created_at, updated_at, last_login_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    user_id,
                    cleaned_name,
                    cleaned_username,
                    cleaned_email,
                    password_hash,
                    cleaned_role,
                    cleaned_department,
                    cleaned_status,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return self._row_to_user(row)

    def bootstrap_admin(
        self,
        full_name: str,
        username: str,
        email: str,
        password: str,
    ) -> dict[str, Any]:
        cleaned_name = _clean_required_text(full_name, "full_name", min_len=2, max_len=120)
        cleaned_username = _validate_username(username)
        cleaned_email = _validate_email(email)
        cleaned_password = _validate_password(password)
        now = _now_ist_iso()
        user_id = f"USR-{uuid.uuid4().hex[:12].upper()}"
        password_hash = generate_password_hash(cleaned_password)

        with self._connect() as conn:
            active_admins = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'ADMIN' AND status = 'ACTIVE'"
            ).fetchone()[0]
            if active_admins > 0:
                raise ConflictError("An active administrator already exists; bootstrap refused.")

            dup = conn.execute(
                "SELECT 1 FROM users WHERE username = ? OR email = ?",
                (cleaned_username, cleaned_email),
            ).fetchone()
            if dup is not None:
                raise ConflictError("Username or email is already registered.")

            conn.execute(
                """
                INSERT INTO users (
                    user_id, full_name, username, email, password_hash,
                    role, department, status, created_at, updated_at, last_login_at
                ) VALUES (?, ?, ?, ?, ?, 'ADMIN', NULL, 'ACTIVE', ?, ?, NULL)
                """,
                (user_id, cleaned_name, cleaned_username, cleaned_email, password_hash, now, now),
            )
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return self._row_to_user(row)

    def authenticate_user(self, identifier: str, password: str) -> dict[str, Any] | None:
        if not isinstance(identifier, str) or not isinstance(password, str):
            return None
        cleaned = identifier.strip().lower()
        if not cleaned or not password:
            return None

        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? OR email = ?",
                (cleaned, cleaned),
            ).fetchone()
            if row is None:
                check_password_hash(_DUMMY_PASSWORD_HASH, password)
                return None

            valid_pw = check_password_hash(row["password_hash"], password)
            if not valid_pw or row["status"] != "ACTIVE":
                return None

            now = _now_ist_iso()
            conn.execute(
                "UPDATE users SET last_login_at = ?, updated_at = ? WHERE user_id = ?",
                (now, now, row["user_id"]),
            )
            updated = conn.execute(
                "SELECT * FROM users WHERE user_id = ?",
                (row["user_id"],),
            ).fetchone()
        return self._row_to_user(updated)

    def get_user(self, user_id: str) -> dict[str, Any]:
        cleaned_id = _clean_required_text(user_id, "user_id", min_len=3, max_len=40)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (cleaned_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"User '{cleaned_id}' not found.")
        return self._row_to_user(row)

    def list_users(
        self,
        role: str | None = None,
        status: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if role:
            clauses.append("role = ?")
            params.append(_validate_enum(role, USER_ROLES, "role"))
        if status:
            clauses.append("status = ?")
            params.append(_validate_enum(status, ACCOUNT_STATUSES, "status"))
        if query and query.strip():
            q = f"%{query.strip().lower()}%"
            clauses.append(
                "(LOWER(user_id) LIKE ? OR LOWER(full_name) LIKE ? OR LOWER(username) LIKE ? OR LOWER(email) LIKE ? OR LOWER(COALESCE(department, '')) LIKE ?)"
            )
            params.extend([q, q, q, q, q])

        sql = "SELECT * FROM users"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC, user_id ASC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_user(r) for r in rows]

    def list_assignees(self) -> list[dict[str, Any]]:
        """Return minimal active-user directory for incident assignment (no email/hash)."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_id, full_name, username, role, department
                FROM users
                WHERE status = 'ACTIVE'
                ORDER BY role ASC, full_name ASC
                """
            ).fetchall()
        return [
            {
                "user_id": r["user_id"],
                "full_name": r["full_name"],
                "username": r["username"],
                "role": r["role"],
                "department": r["department"],
            }
            for r in rows
        ]

    def update_user_role(
        self,
        target_user_id: str,
        new_role: str,
        acting_admin_id: str,
        department: str | None = None,
    ) -> dict[str, Any]:
        cleaned_target = _clean_required_text(target_user_id, "user_id", min_len=3, max_len=40)
        cleaned_role = _validate_enum(new_role, USER_ROLES, "role")
        cleaned_dept: str | None = None
        if department is not None and str(department).strip():
            cleaned_dept = _clean_required_text(department, "department", min_len=2, max_len=80)

        if cleaned_target == acting_admin_id:
            raise ForbiddenError("Administrators cannot change their own role.")

        now = _now_ist_iso()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (cleaned_target,)).fetchone()
            if row is None:
                raise NotFoundError(f"User '{cleaned_target}' not found.")

            if row["role"] == "ADMIN" and row["status"] == "ACTIVE" and cleaned_role != "ADMIN":
                active_admins = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE role = 'ADMIN' AND status = 'ACTIVE'"
                ).fetchone()[0]
                if active_admins <= 1:
                    raise ConflictError("Cannot demote the last active administrator.")

            conn.execute(
                "UPDATE users SET role = ?, department = ?, updated_at = ? WHERE user_id = ?",
                (cleaned_role, cleaned_dept, now, cleaned_target),
            )
            updated = conn.execute("SELECT * FROM users WHERE user_id = ?", (cleaned_target,)).fetchone()
        return self._row_to_user(updated)

    def set_user_status(
        self,
        target_user_id: str,
        new_status: str,
        acting_admin_id: str,
    ) -> dict[str, Any]:
        cleaned_target = _clean_required_text(target_user_id, "user_id", min_len=3, max_len=40)
        cleaned_status = _validate_enum(new_status, ACCOUNT_STATUSES, "status")

        if cleaned_target == acting_admin_id and cleaned_status == "DISABLED":
            raise ForbiddenError("Administrators cannot disable their own active account.")

        now = _now_ist_iso()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (cleaned_target,)).fetchone()
            if row is None:
                raise NotFoundError(f"User '{cleaned_target}' not found.")

            if row["role"] == "ADMIN" and row["status"] == "ACTIVE" and cleaned_status == "DISABLED":
                active_admins = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE role = 'ADMIN' AND status = 'ACTIVE'"
                ).fetchone()[0]
                if active_admins <= 1:
                    raise ConflictError("Cannot disable the last active administrator.")

            conn.execute(
                "UPDATE users SET status = ?, updated_at = ? WHERE user_id = ?",
                (cleaned_status, now, cleaned_target),
            )
            if cleaned_status == "DISABLED":
                conn.execute(
                    "UPDATE refresh_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (now, cleaned_target),
                )
            updated = conn.execute("SELECT * FROM users WHERE user_id = ?", (cleaned_target,)).fetchone()
        return self._row_to_user(updated)

    def store_refresh_token(
        self,
        token_id: str,
        user_id: str,
        raw_token: str,
        expires_at: str,
    ) -> None:
        now = _now_ist_iso()
        token_hash = hash_refresh_token(raw_token)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO refresh_tokens (
                    token_id, user_id, token_hash, expires_at, created_at, revoked_at, replaced_by_token_id
                ) VALUES (?, ?, ?, ?, ?, NULL, NULL)
                """,
                (token_id, user_id, token_hash, expires_at, now),
            )

    def rotate_refresh_token(
        self,
        old_token_id: str,
        old_raw_token: str,
        new_token_id: str,
        new_raw_token: str,
        new_expires_at: str,
    ) -> dict[str, Any]:
        """Validate, detect reuse, and atomically rotate a refresh token."""
        old_hash = hash_refresh_token(old_raw_token)
        new_hash = hash_refresh_token(new_raw_token)
        now = _now_ist_iso()

        with self._connect() as conn:
            tok_row = conn.execute(
                "SELECT * FROM refresh_tokens WHERE token_id = ?",
                (old_token_id,),
            ).fetchone()
            if tok_row is None or tok_row["token_hash"] != old_hash:
                raise AuthenticationError("Invalid refresh token.")

            # Reuse detection: if token was already revoked or rotated, revoke entire family for user
            if tok_row["revoked_at"] is not None or tok_row["replaced_by_token_id"] is not None:
                conn.execute(
                    "UPDATE refresh_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (now, tok_row["user_id"]),
                )
                raise AuthenticationError("Refresh token reuse detected; all sessions revoked.")

            user_row = conn.execute(
                "SELECT * FROM users WHERE user_id = ?",
                (tok_row["user_id"],),
            ).fetchone()
            if user_row is None or user_row["status"] != "ACTIVE":
                conn.execute(
                    "UPDATE refresh_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (now, tok_row["user_id"]),
                )
                raise AuthenticationError("Account is disabled or unavailable.")

            conn.execute(
                """
                UPDATE refresh_tokens
                SET revoked_at = ?, replaced_by_token_id = ?
                WHERE token_id = ?
                """,
                (now, new_token_id, old_token_id),
            )
            conn.execute(
                """
                INSERT INTO refresh_tokens (
                    token_id, user_id, token_hash, expires_at, created_at, revoked_at, replaced_by_token_id
                ) VALUES (?, ?, ?, ?, ?, NULL, NULL)
                """,
                (new_token_id, user_row["user_id"], new_hash, new_expires_at, now),
            )
        return self._row_to_user(user_row)

    def revoke_refresh_token(self, token_id: str) -> None:
        now = _now_ist_iso()
        with self._connect() as conn:
            conn.execute(
                "UPDATE refresh_tokens SET revoked_at = ? WHERE token_id = ? AND revoked_at IS NULL",
                (now, token_id),
            )

    # ------------------------------------------------------------------
    # Alerts & Officer Review
    # ------------------------------------------------------------------

    def list_alerts(
        self,
        hazard: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        location: str | None = None,
        query: str | None = None,
        state: str | None = None,
        district: str | None = None,
        classification: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if hazard:
            clauses.append("hazard_category = ?")
            params.append(_validate_enum(hazard, ALL_HAZARD_CATEGORIES, "hazard"))
        if severity:
            clauses.append("severity = ?")
            params.append(_validate_enum(severity, SEVERITY_LEVELS, "severity"))
        if status:
            clauses.append("alert_status = ?")
            params.append(_validate_enum(status, ALERT_STATUSES, "status"))
        if classification and classification.strip():
            cls_norm = classification.strip().upper()
            if cls_norm == "DEMO":
                clauses.append("is_demo = 1")
            elif cls_norm == "HISTORICAL":
                clauses.append("is_demo = 0 AND UPPER(COALESCE(data_classification, '')) = 'HISTORICAL'")
            elif cls_norm == "STALE":
                clauses.append(
                    "is_demo = 0 AND UPPER(COALESCE(data_classification, '')) != 'HISTORICAL' "
                    "AND (UPPER(COALESCE(data_classification, '')) = 'STALE' OR COALESCE(is_expired, 0) = 1 OR alert_status = 'Expired')"
                )
            elif cls_norm == "LIVE":
                clauses.append(
                    "is_demo = 0 AND UPPER(COALESCE(data_classification, 'LIVE')) IN ('LIVE', 'UNVERIFIED') "
                    "AND COALESCE(is_expired, 0) = 0 AND alert_status != 'Expired'"
                )
            elif cls_norm == "OPERATIONAL":
                clauses.append("is_demo = 0 AND UPPER(COALESCE(data_classification, 'LIVE')) != 'HISTORICAL'")
            else:
                raise ValidationError(f"Unsupported classification filter '{classification}'.")
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)
        if location and location.strip():
            clauses.append("LOWER(affected_location) LIKE ?")
            params.append(f"%{location.strip().lower()}%")
        if query and query.strip():
            q = f"%{query.strip().lower()}%"
            clauses.append(
                "(LOWER(alert_id) LIKE ? OR LOWER(title) LIKE ? OR LOWER(description) LIKE ? OR LOWER(affected_location) LIKE ?)"
            )
            params.extend([q, q, q, q])

        sql = "SELECT * FROM alerts"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC, alert_id ASC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_alert(r) for r in rows]

    def get_alert(self, alert_id: str) -> dict[str, Any]:
        cleaned_id = _clean_required_text(alert_id, "alert_id", min_len=3, max_len=40)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM alerts WHERE alert_id = ?", (cleaned_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Alert '{cleaned_id}' not found.")
            history_rows = conn.execute(
                "SELECT * FROM alert_review_history WHERE alert_id = ? ORDER BY id ASC",
                (cleaned_id,),
            ).fetchall()

        alert = self._row_to_alert(row)
        alert["review_history"] = [self._row_to_review_entry(h) for h in history_rows]
        return alert

    def review_alert(
        self,
        alert_id: str,
        action: str,
        actor_user: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]:
        cleaned_id = _clean_required_text(alert_id, "alert_id", min_len=3, max_len=40)
        cleaned_action = _validate_enum(action, REVIEW_ACTIONS, "action")
        cleaned_reason = _clean_required_text(reason, "reason", min_len=3, max_len=500)
        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"
        actor_user_id = actor_user["user_id"]
        now = _now_ist_iso()

        with self._connect() as conn:
            row = conn.execute("SELECT * FROM alerts WHERE alert_id = ?", (cleaned_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Alert '{cleaned_id}' not found.")

            cur_alert_status = row["alert_status"]
            cur_review_status = row["officer_review_status"]

            if cleaned_action == "start_review":
                if cur_alert_status != "New":
                    raise ConflictError(
                        f"Cannot start review on alert in status '{cur_alert_status}'."
                    )
                new_alert_status = "Under Review"
                new_review_status = "Under Review"
                new_op_active = 0
            elif cleaned_action == "approve":
                if cur_alert_status not in ("New", "Under Review"):
                    raise ConflictError(
                        f"Cannot approve alert from status '{cur_alert_status}'."
                    )
                new_alert_status = "Approved"
                new_review_status = "Approved"
                new_op_active = 0
            elif cleaned_action == "reject":
                if cur_alert_status not in ("New", "Under Review"):
                    raise ConflictError(
                        f"Cannot reject alert from status '{cur_alert_status}'."
                    )
                new_alert_status = "Resolved"
                new_review_status = "Rejected"
                new_op_active = 0
            elif cleaned_action == "activate_response":
                if cur_alert_status != "Approved" or cur_review_status != "Approved":
                    raise ConflictError(
                        "Officer approval is required before activating an internal operational response."
                    )
                new_alert_status = "Active"
                new_review_status = "Approved"
                new_op_active = 1
            elif cleaned_action == "resolve":
                if cur_alert_status not in ("Approved", "Active"):
                    raise ConflictError(
                        f"Cannot resolve alert from status '{cur_alert_status}'."
                    )
                new_alert_status = "Resolved"
                new_review_status = cur_review_status
                new_op_active = 0
            else:  # pragma: no cover
                raise ValidationError(f"Unsupported review action: {cleaned_action}")

            conn.execute(
                """
                UPDATE alerts
                SET alert_status = ?,
                    officer_review_status = ?,
                    reviewed_by = ?,
                    reviewed_by_user_id = ?,
                    review_auth_verified = 1,
                    reviewed_at = ?,
                    review_reason = ?,
                    operational_response_active = ?,
                    updated_at = ?
                WHERE alert_id = ?
                """,
                (
                    new_alert_status,
                    new_review_status,
                    actor_label,
                    actor_user_id,
                    now,
                    cleaned_reason,
                    new_op_active,
                    now,
                    cleaned_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO alert_review_history (
                    alert_id, action, previous_alert_status, new_alert_status,
                    previous_review_status, new_review_status, actor, actor_user_id,
                    auth_verified, reason, acted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    cleaned_id,
                    cleaned_action,
                    cur_alert_status,
                    new_alert_status,
                    cur_review_status,
                    new_review_status,
                    actor_label,
                    actor_user_id,
                    cleaned_reason,
                    now,
                ),
            )

        return self.get_alert(cleaned_id)

    # ------------------------------------------------------------------
    # Incidents & Scoped Visibility / Progress Updates
    # ------------------------------------------------------------------

    @staticmethod
    def _can_user_view_incident(row: sqlite3.Row, current_user: dict[str, Any]) -> bool:
        role = current_user["role"]
        if role in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            return True
        user_id = current_user["user_id"]
        if role == "DEPARTMENT_OFFICER":
            user_dept = (current_user.get("department") or "").strip().lower()
            inc_dept = (row["assigned_department"] or "").strip().lower()
            return row["assigned_user_id"] == user_id or (bool(user_dept) and inc_dept == user_dept)
        if role == "FIELD_RESPONDER":
            return row["assigned_user_id"] == user_id or row["reported_by_user_id"] == user_id
        return False

    def list_incidents_for_user(
        self,
        current_user: dict[str, Any],
        hazard: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        location: str | None = None,
        query: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        role = current_user["role"]
        user_id = current_user["user_id"]
        if role == "DEPARTMENT_OFFICER":
            dept = (current_user.get("department") or "").strip().lower()
            if dept:
                clauses.append("(assigned_user_id = ? OR LOWER(COALESCE(assigned_department, '')) = ?)")
                params.extend([user_id, dept])
            else:
                clauses.append("assigned_user_id = ?")
                params.append(user_id)
        elif role == "FIELD_RESPONDER":
            clauses.append("(assigned_user_id = ? OR reported_by_user_id = ?)")
            params.extend([user_id, user_id])
        elif role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Insufficient permissions to view incidents.")

        if hazard:
            clauses.append("hazard_category = ?")
            params.append(_validate_enum(hazard, ALL_HAZARD_CATEGORIES, "hazard"))
        if severity:
            clauses.append("severity = ?")
            params.append(_validate_enum(severity, SEVERITY_LEVELS, "severity"))
        if status:
            clauses.append("status = ?")
            params.append(_validate_enum(status, INCIDENT_STATUSES, "status"))
        if state and state.strip():
            scands = state_match_candidates(state)
            clauses.append(f"LOWER(COALESCE(state, '')) IN ({','.join('?' for _ in scands)})")
            params.extend(scands)
        if district and district.strip():
            dcands = district_match_candidates(district)
            clauses.append(f"LOWER(COALESCE(district, '')) IN ({','.join('?' for _ in dcands)})")
            params.extend(dcands)
        if location and location.strip():
            clauses.append("LOWER(location) LIKE ?")
            params.append(f"%{location.strip().lower()}%")
        if query and query.strip():
            q = f"%{query.strip().lower()}%"
            clauses.append(
                "(LOWER(incident_id) LIKE ? OR LOWER(title) LIKE ? OR LOWER(description) LIKE ? OR LOWER(location) LIKE ?)"
            )
            params.extend([q, q, q, q])

        sql = "SELECT * FROM incidents"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC, incident_id DESC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_incident(r) for r in rows]

    def create_incident(
        self,
        hazard_category: str,
        title: str,
        location: str,
        description: str,
        severity: str,
        actor_user: dict[str, Any],
        linked_alert_id: str | None = None,
        assigned_department: str | None = None,
        assigned_user_id: str | None = None,
        state: str | None = None,
        district: str | None = None,
    ) -> dict[str, Any]:
        cleaned_hazard = _validate_enum(hazard_category, ALL_HAZARD_CATEGORIES, "hazard_category")
        cleaned_severity = _validate_enum(severity, SEVERITY_LEVELS, "severity")
        cleaned_title = _clean_required_text(title, "title", min_len=3, max_len=160)
        cleaned_location = _clean_required_text(location, "location", min_len=2, max_len=160)
        cleaned_description = _clean_required_text(description, "description", min_len=5, max_len=1000)
        cleaned_state = str(state).strip()[:80] if state and str(state).strip() else None
        cleaned_district = str(district).strip()[:80] if district and str(district).strip() else None

        cleaned_alert_id: str | None = None
        if linked_alert_id is not None and str(linked_alert_id).strip():
            cleaned_alert_id = _clean_required_text(linked_alert_id, "linked_alert_id", min_len=3, max_len=40)

        can_assign = actor_user["role"] in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
        cleaned_dept: str | None = None
        if assigned_department is not None and str(assigned_department).strip():
            if not can_assign:
                raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can assign departments.")
            cleaned_dept = _clean_required_text(assigned_department, "assigned_department", min_len=2, max_len=80)

        cleaned_assignee: str | None = None
        if assigned_user_id is not None and str(assigned_user_id).strip():
            if not can_assign:
                raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can assign responders.")
            cleaned_assignee = _clean_required_text(assigned_user_id, "assigned_user_id", min_len=3, max_len=40)

        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"
        actor_user_id = actor_user["user_id"]
        now = _now_ist_iso()
        year = datetime.now(TIMEZONE).year

        with self._connect() as conn:
            if cleaned_alert_id is not None:
                if not can_assign:
                    raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can link alerts.")
                alert_exists = conn.execute(
                    "SELECT state, district FROM alerts WHERE alert_id = ?",
                    (cleaned_alert_id,),
                ).fetchone()
                if alert_exists is None:
                    raise NotFoundError(f"Linked alert '{cleaned_alert_id}' not found.")
                if not cleaned_state and alert_exists["state"]:
                    cleaned_state = alert_exists["state"]
                if not cleaned_district and alert_exists["district"]:
                    cleaned_district = alert_exists["district"]

            if cleaned_assignee is not None:
                assignee_exists = conn.execute(
                    "SELECT 1 FROM users WHERE user_id = ? AND status = 'ACTIVE'",
                    (cleaned_assignee,),
                ).fetchone()
                if assignee_exists is None:
                    raise NotFoundError(f"Assigned active user '{cleaned_assignee}' not found.")

            seq_row = conn.execute("SELECT COUNT(*) FROM incidents").fetchone()
            next_num = int(seq_row[0]) + 1
            incident_id = f"INC-{year}-{next_num:04d}"
            while conn.execute(
                "SELECT 1 FROM incidents WHERE incident_id = ?",
                (incident_id,),
            ).fetchone():
                next_num += 1
                incident_id = f"INC-{year}-{next_num:04d}"

            conn.execute(
                """
                INSERT INTO incidents (
                    incident_id, hazard_category, title, location, description,
                    severity, status, reported_by, reported_by_user_id,
                    assigned_department, assigned_user_id, linked_alert_id,
                    state, district, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'Reported', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    incident_id,
                    cleaned_hazard,
                    cleaned_title,
                    cleaned_location,
                    cleaned_description,
                    cleaned_severity,
                    actor_label,
                    actor_user_id,
                    cleaned_dept,
                    cleaned_assignee,
                    cleaned_alert_id,
                    cleaned_state,
                    cleaned_district,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO incident_history (
                    incident_id, action, previous_status, new_status, actor,
                    actor_user_id, auth_verified, update_type, note, changed_at
                ) VALUES (?, 'created', NULL, 'Reported', ?, ?, 1, 'lifecycle', ?, ?)
                """,
                (
                    incident_id,
                    actor_label,
                    actor_user_id,
                    f"Incident registered ({cleaned_hazard}, severity {cleaned_severity}).",
                    now,
                ),
            )

        return self.get_incident_for_user(incident_id, actor_user)

    def get_incident_for_user(
        self,
        incident_id: str,
        current_user: dict[str, Any],
    ) -> dict[str, Any]:
        cleaned_id = _clean_required_text(incident_id, "incident_id", min_len=3, max_len=40)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM incidents WHERE incident_id = ?",
                (cleaned_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Incident '{cleaned_id}' not found.")
            if not self._can_user_view_incident(row, current_user):
                raise ForbiddenError("You do not have permission to view this incident.")
            history_rows = conn.execute(
                "SELECT * FROM incident_history WHERE incident_id = ? ORDER BY id ASC",
                (cleaned_id,),
            ).fetchall()

        incident = self._row_to_incident(row)
        incident["history"] = [self._row_to_incident_history(h) for h in history_rows]
        return incident

    def get_incident_history_for_user(
        self,
        incident_id: str,
        current_user: dict[str, Any],
    ) -> list[dict[str, Any]]:
        cleaned_id = _clean_required_text(incident_id, "incident_id", min_len=3, max_len=40)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM incidents WHERE incident_id = ?",
                (cleaned_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Incident '{cleaned_id}' not found.")
            if not self._can_user_view_incident(row, current_user):
                raise ForbiddenError("You do not have permission to view this incident's history.")
            rows = conn.execute(
                "SELECT * FROM incident_history WHERE incident_id = ? ORDER BY id ASC",
                (cleaned_id,),
            ).fetchall()
        return [self._row_to_incident_history(r) for r in rows]

    def update_incident_status(
        self,
        incident_id: str,
        new_status: str,
        actor_user: dict[str, Any],
        note: str,
    ) -> dict[str, Any]:
        if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can update incident status.")

        cleaned_id = _clean_required_text(incident_id, "incident_id", min_len=3, max_len=40)
        target_status = _validate_enum(new_status, INCIDENT_STATUSES, "status")
        cleaned_note = _clean_required_text(note, "note", min_len=3, max_len=500)
        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"
        actor_user_id = actor_user["user_id"]
        now = _now_ist_iso()

        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM incidents WHERE incident_id = ?",
                (cleaned_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Incident '{cleaned_id}' not found.")

            current_status = row["status"]
            if target_status == current_status:
                raise ConflictError(f"Incident is already in status '{current_status}'.")

            allowed_next = ALLOWED_INCIDENT_TRANSITIONS.get(current_status, ())
            if target_status not in allowed_next:
                raise ConflictError(
                    f"Cannot transition incident from '{current_status}' to '{target_status}'. "
                    f"Allowed next statuses: {', '.join(allowed_next) or 'none'}."
                )

            conn.execute(
                "UPDATE incidents SET status = ?, updated_at = ? WHERE incident_id = ?",
                (target_status, now, cleaned_id),
            )
            conn.execute(
                """
                INSERT INTO incident_history (
                    incident_id, action, previous_status, new_status, actor,
                    actor_user_id, auth_verified, update_type, note, changed_at
                ) VALUES (?, 'status_updated', ?, ?, ?, ?, 1, 'lifecycle', ?, ?)
                """,
                (
                    cleaned_id,
                    current_status,
                    target_status,
                    actor_label,
                    actor_user_id,
                    cleaned_note,
                    now,
                ),
            )

        return self.get_incident_for_user(cleaned_id, actor_user)

    def assign_incident(
        self,
        incident_id: str,
        assigned_department: str | None,
        assigned_user_id: str | None,
        actor_user: dict[str, Any],
        note: str,
    ) -> dict[str, Any]:
        if actor_user["role"] not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can assign incidents.")

        cleaned_id = _clean_required_text(incident_id, "incident_id", min_len=3, max_len=40)
        cleaned_note = _clean_required_text(note, "note", min_len=3, max_len=500)
        cleaned_dept = (
            _clean_required_text(assigned_department, "assigned_department", min_len=2, max_len=80)
            if assigned_department is not None and str(assigned_department).strip()
            else None
        )
        cleaned_assignee = (
            _clean_required_text(assigned_user_id, "assigned_user_id", min_len=3, max_len=40)
            if assigned_user_id is not None and str(assigned_user_id).strip()
            else None
        )
        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"
        actor_user_id = actor_user["user_id"]
        now = _now_ist_iso()

        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM incidents WHERE incident_id = ?",
                (cleaned_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Incident '{cleaned_id}' not found.")

            if cleaned_assignee is not None:
                assignee = conn.execute(
                    "SELECT 1 FROM users WHERE user_id = ? AND status = 'ACTIVE'",
                    (cleaned_assignee,),
                ).fetchone()
                if assignee is None:
                    raise NotFoundError(f"Active user '{cleaned_assignee}' not found.")

            conn.execute(
                """
                UPDATE incidents
                SET assigned_department = ?, assigned_user_id = ?, updated_at = ?
                WHERE incident_id = ?
                """,
                (cleaned_dept, cleaned_assignee, now, cleaned_id),
            )
            conn.execute(
                """
                INSERT INTO incident_history (
                    incident_id, action, previous_status, new_status, actor,
                    actor_user_id, auth_verified, update_type, note, changed_at
                ) VALUES (?, 'assigned', ?, ?, ?, ?, 1, 'assignment', ?, ?)
                """,
                (
                    cleaned_id,
                    row["status"],
                    row["status"],
                    actor_label,
                    actor_user_id,
                    f"Assigned (dept={cleaned_dept or 'none'}, user={cleaned_assignee or 'none'}): {cleaned_note}",
                    now,
                ),
            )

        return self.get_incident_for_user(cleaned_id, actor_user)

    def add_incident_progress_update(
        self,
        incident_id: str,
        update_type: str,
        note: str,
        actor_user: dict[str, Any],
    ) -> dict[str, Any]:
        cleaned_id = _clean_required_text(incident_id, "incident_id", min_len=3, max_len=40)
        cleaned_type = _validate_enum(update_type, PROGRESS_UPDATE_TYPES, "update_type")
        cleaned_note = _clean_required_text(note, "note", min_len=3, max_len=500)

        role = actor_user["role"]
        if role == "DEPARTMENT_OFFICER" and cleaned_type != "DEPARTMENT_UPDATE":
            raise ForbiddenError("DEPARTMENT_OFFICER can only submit DEPARTMENT_UPDATE entries.")
        if role == "FIELD_RESPONDER" and cleaned_type not in ("FIELD_REPORT", "EVIDENCE"):
            raise ForbiddenError("FIELD_RESPONDER can only submit FIELD_REPORT or EVIDENCE entries.")

        actor_label = f"{actor_user['full_name']} ({actor_user['username']})"
        actor_user_id = actor_user["user_id"]
        now = _now_ist_iso()

        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM incidents WHERE incident_id = ?",
                (cleaned_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Incident '{cleaned_id}' not found.")
            if not self._can_user_view_incident(row, actor_user):
                raise ForbiddenError("You can only submit updates on incidents assigned to or reported by you.")
            if row["status"] == "Closed":
                raise ConflictError("Cannot submit updates on a Closed incident.")

            conn.execute(
                "UPDATE incidents SET updated_at = ? WHERE incident_id = ?",
                (now, cleaned_id),
            )
            conn.execute(
                """
                INSERT INTO incident_history (
                    incident_id, action, previous_status, new_status, actor,
                    actor_user_id, auth_verified, update_type, note, changed_at
                ) VALUES (?, 'progress_update', ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (
                    cleaned_id,
                    row["status"],
                    row["status"],
                    actor_label,
                    actor_user_id,
                    cleaned_type,
                    cleaned_note,
                    now,
                ),
            )

        return self.get_incident_for_user(cleaned_id, actor_user)
