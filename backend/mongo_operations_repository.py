"""MongoDB Atlas runtime implementation of OperationsRepository for KAVACH.

Implements the exact 21-method contract, return dictionary structures, RBAC,
validation, IST timestamps, and exception hierarchy of SQLiteOperationsRepository
without modifying SQLite or requiring changes to Flask routes.
"""

from __future__ import annotations

from datetime import datetime
import os
import re
import threading
from typing import Any, Callable, TypeVar
import uuid

from werkzeug.security import check_password_hash, generate_password_hash

try:
    from .ingestion.geo import district_match_candidates, state_match_candidates
    from .mongo_migration import TABLE_COLLECTION_SPECS
    from .operations_repository import (
        ACCOUNT_STATUSES,
        ALLOWED_INCIDENT_TRANSITIONS,
        ALL_HAZARD_CATEGORIES,
        ALERT_STATUSES,
        INCIDENT_STATUSES,
        PROGRESS_UPDATE_TYPES,
        REVIEW_ACTIONS,
        SEVERITY_LEVELS,
        TIMEZONE,
        USER_ROLES,
        AuthenticationError,
        ConflictError,
        ForbiddenError,
        NotFoundError,
        ValidationError,
        _DUMMY_PASSWORD_HASH,
        _clean_required_text,
        _now_ist_iso,
        _validate_email,
        _validate_enum,
        _validate_password,
        _validate_username,
        hash_refresh_token,
    )
except ImportError:
    from ingestion.geo import district_match_candidates, state_match_candidates
    from mongo_migration import TABLE_COLLECTION_SPECS
    from operations_repository import (
        ACCOUNT_STATUSES,
        ALLOWED_INCIDENT_TRANSITIONS,
        ALL_HAZARD_CATEGORIES,
        ALERT_STATUSES,
        INCIDENT_STATUSES,
        PROGRESS_UPDATE_TYPES,
        REVIEW_ACTIONS,
        SEVERITY_LEVELS,
        TIMEZONE,
        USER_ROLES,
        AuthenticationError,
        ConflictError,
        ForbiddenError,
        NotFoundError,
        ValidationError,
        _DUMMY_PASSWORD_HASH,
        _clean_required_text,
        _now_ist_iso,
        _validate_email,
        _validate_enum,
        _validate_password,
        _validate_username,
        hash_refresh_token,
    )

try:
    from pymongo import ReturnDocument  # type: ignore[import-not-found]
    from pymongo.errors import DuplicateKeyError, PyMongoError  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - fallback when pymongo is absent in isolated unit tests
    class ReturnDocument:  # type: ignore[no-redef]
        AFTER = True

    class PyMongoError(Exception):  # type: ignore[no-redef]
        pass

    class DuplicateKeyError(PyMongoError):  # type: ignore[no-redef]
        pass


_OPS_COLLECTIONS = (
    "users",
    "refresh_tokens",
    "alerts",
    "alert_review_history",
    "incidents",
    "incident_history",
)

_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENTS: dict[tuple[str, int], Any] = {}


def get_shared_mongo_client(mongo_uri: str, server_selection_timeout_ms: int = 15000) -> Any:
    """Return a process-wide cached MongoClient for the given URI without logging credentials."""
    key = (mongo_uri, int(server_selection_timeout_ms))
    with _CLIENT_LOCK:
        client = _SHARED_CLIENTS.get(key)
        if client is None:
            from pymongo import MongoClient  # type: ignore[import-not-found]
            client = MongoClient(mongo_uri, serverSelectionTimeoutMS=int(server_selection_timeout_ms))
            _SHARED_CLIENTS[key] = client
        return client


_MAX_INCIDENT_ID_RETRIES = 5


class _IncidentIdCollision(Exception):
    """Internal signal to abort and retry create_incident with a higher sequence number."""

    def __init__(self, next_num: int) -> None:
        super().__init__(f"Incident ID collision; retry at {next_num}")
        self.next_num = next_num


def _is_incident_id_duplicate(exc: Exception, incident_id: str) -> bool:
    """Return True only when DuplicateKeyError was caused by the generated incident_id/_id."""
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        key_pattern = details.get("keyPattern") or {}
        key_value = details.get("keyValue") or {}
        if "_id" in key_pattern or "incident_id" in key_pattern:
            if key_value:
                return key_value.get("_id") == incident_id or key_value.get("incident_id") == incident_id
            return True
        if key_pattern:
            return False
    msg = str(exc)
    return incident_id in msg


def _ci_contains_regex(text: str) -> dict[str, Any]:
    return {"$regex": re.escape(text.strip()), "$options": "i"}


def _ci_in_regex(candidates: list[str] | tuple[str, ...]) -> dict[str, Any]:
    cleaned = [re.escape(c) for c in candidates if c]
    if not cleaned:
        return {"$in": []}
    return {"$regex": f"^(?:{'|'.join(cleaned)})$", "$options": "i"}


class MongoOperationsRepository:
    """MongoDB-backed operational & auth store matching SQLiteOperationsRepository."""

    def __init__(
        self,
        mongo_uri: str | None = None,
        db_name: str | None = None,
        mongo_client: Any | None = None,
        ensure_indexes: bool = True,
        server_selection_timeout_ms: int = 15000,
    ) -> None:
        resolved_db = (db_name or os.getenv("KAVACH_MONGODB_DB", "kavach_ops")).strip() or "kavach_ops"
        self.db_name = resolved_db

        if mongo_client is not None:
            self.client = mongo_client
        else:
            resolved_uri = (mongo_uri if mongo_uri is not None else os.getenv("KAVACH_MONGODB_URI", "")).strip()
            if not resolved_uri:
                raise RuntimeError("KAVACH_MONGODB_URI is required for MongoOperationsRepository.")
            try:
                self.client = get_shared_mongo_client(
                    resolved_uri,
                    server_selection_timeout_ms=server_selection_timeout_ms,
                )
            except PyMongoError as exc:
                raise RuntimeError(
                    f"MongoDB client initialization failed ({type(exc).__name__})."
                ) from None

        self.db = self.client[self.db_name]
        if ensure_indexes:
            self._ensure_indexes()

    def _ensure_indexes(self) -> None:
        """Create required operational indexes from TABLE_COLLECTION_SPECS without duplicates."""
        try:
            for coll_name in _OPS_COLLECTIONS:
                spec = TABLE_COLLECTION_SPECS.get(coll_name, {})
                coll = self.db[coll_name]
                seen: set[tuple[tuple[str, int], ...]] = set()
                for uidx_fields in spec.get("unique_indexes", []):
                    key_tuple = tuple(uidx_fields)
                    if key_tuple not in seen:
                        coll.create_index(uidx_fields, unique=True)
                        seen.add(key_tuple)
                for idx_fields in spec.get("indexes", []):
                    key_tuple = tuple(idx_fields)
                    if key_tuple not in seen:
                        coll.create_index(idx_fields)
                        seen.add(key_tuple)
            # Additional operational indexes for role/status and integer history IDs
            self.db["users"].create_index([("role", 1), ("status", 1)])
            self.db["alert_review_history"].create_index([("id", 1)])
            self.db["incident_history"].create_index([("id", 1)])
            try:
                self.db["counters"].update_one(
                    {"_id": "admin_guard"},
                    {"$setOnInsert": {"seq": 0}},
                    upsert=True,
                )
            except DuplicateKeyError:
                pass
        except PyMongoError as exc:
            raise RuntimeError(f"MongoDB index setup failed ({type(exc).__name__}).") from None

    def _next_sequence(self, seq_name: str, collection_name: str, session: Any | None = None) -> int:
        """Generate SQLite-compatible monotonic integer IDs via an atomic counters collection."""
        counters = self.db["counters"]
        existing_counter = counters.find_one({"_id": seq_name}, session=session)
        if existing_counter is None:
            max_doc = self.db[collection_name].find_one(
                {"id": {"$type": "number"}},
                sort=[("id", -1)],
                session=session,
            )
            seed_val = int(max_doc["id"]) if max_doc and max_doc.get("id") is not None else 0
            try:
                counters.update_one(
                    {"_id": seq_name},
                    {"$setOnInsert": {"seq": seed_val}},
                    upsert=True,
                    session=session,
                )
            except DuplicateKeyError:
                pass
        doc = counters.find_one_and_update(
            {"_id": seq_name},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        return int(doc["seq"])

    def _acquire_admin_guard(self, session: Any) -> None:
        """Serialize concurrent admin-count mutations via a shared guard document."""
        self.db["counters"].find_one_and_update(
            {"_id": "admin_guard"},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
            session=session,
        )

    def _run_in_transaction(self, error_prefix: str, fn: Callable[[Any], Any]) -> Any:
        """Execute fn(session) via PyMongo session.with_transaction() with sanitized PyMongoError handling."""
        try:
            with self.client.start_session() as session:
                return session.with_transaction(fn)
        except PyMongoError as exc:
            raise RuntimeError(f"{error_prefix} ({type(exc).__name__}).") from None

    # ------------------------------------------------------------------
    # Row-to-Dict Mappers (identical output shapes to SQLiteOperationsRepository)
    # ------------------------------------------------------------------

    @staticmethod
    def _doc_to_user(doc: dict[str, Any]) -> dict[str, Any]:
        return {
            "user_id": doc["user_id"],
            "full_name": doc["full_name"],
            "username": doc["username"],
            "email": doc["email"],
            "role": doc["role"],
            "department": doc.get("department"),
            "status": doc["status"],
            "created_at": doc["created_at"],
            "updated_at": doc["updated_at"],
            "last_login_at": doc.get("last_login_at"),
        }

    @staticmethod
    def _doc_to_alert(doc: dict[str, Any]) -> dict[str, Any]:
        is_demo = bool(doc.get("is_demo", False))
        op_active = bool(doc.get("operational_response_active", False))
        review_auth = bool(doc.get("review_auth_verified", False))
        is_expired = bool(doc.get("is_expired", False))
        raw_class = (
            str(doc["data_classification"]).strip().upper()
            if doc.get("data_classification")
            else ("DEMO" if is_demo else "LIVE")
        )
        if is_demo or raw_class == "DEMO":
            record_class = "DEMO"
            compat_class = "DEMO DATA"
        elif raw_class == "HISTORICAL":
            record_class = "HISTORICAL"
            compat_class = "HISTORICAL"
        elif raw_class == "STALE" or is_expired or doc.get("alert_status") == "Expired":
            record_class = "STALE"
            compat_class = "STALE"
        else:
            record_class = raw_class
            compat_class = raw_class
        return {
            "alert_id": doc["alert_id"],
            "hazard_category": doc["hazard_category"],
            "title": doc["title"],
            "description": doc["description"],
            "affected_location": doc["affected_location"],
            "severity": doc["severity"],
            "source": doc["source"],
            "is_demo": is_demo,
            "is_expired": is_expired,
            "valid_until": doc.get("valid_until"),
            "event_id": doc.get("event_id"),
            "data_classification": compat_class,
            "record_classification": record_class,
            "created_at": doc["created_at"],
            "alert_status": doc["alert_status"],
            "officer_review_status": doc["officer_review_status"],
            "reviewed_by": doc.get("reviewed_by"),
            "reviewed_by_user_id": doc.get("reviewed_by_user_id"),
            "reviewed_at": doc.get("reviewed_at"),
            "review_reason": doc.get("review_reason"),
            "identity_verified": review_auth,
            "review_provenance": (
                "Authenticated Officer"
                if review_auth
                else ("Unverified Pre-Auth Record" if doc.get("reviewed_by") else "Pending Review")
            ),
            "operational_response_active": op_active,
            "state": doc.get("state"),
            "district": doc.get("district"),
            "record_stage": (
                "Approved Internal AAROH Operational Response"
                if op_active or doc.get("officer_review_status") == "Approved"
                else "Incoming Information Alert (Not an Official Warning)"
            ),
            "updated_at": doc["updated_at"],
        }

    @staticmethod
    def _doc_to_review_entry(doc: dict[str, Any]) -> dict[str, Any]:
        auth_verified = bool(doc.get("auth_verified", False))
        return {
            "id": doc.get("id"),
            "alert_id": doc["alert_id"],
            "action": doc["action"],
            "previous_alert_status": doc["previous_alert_status"],
            "new_alert_status": doc["new_alert_status"],
            "previous_review_status": doc["previous_review_status"],
            "new_review_status": doc["new_review_status"],
            "actor": doc["actor"],
            "actor_user_id": doc.get("actor_user_id"),
            "identity_verified": auth_verified,
            "provenance": "Authenticated Officer" if auth_verified else "Unverified Pre-Auth Record",
            "reason": doc["reason"],
            "acted_at": doc["acted_at"],
        }

    @staticmethod
    def _doc_to_incident(doc: dict[str, Any]) -> dict[str, Any]:
        reported_user_id = doc.get("reported_by_user_id")
        auth_verified = reported_user_id is not None
        return {
            "incident_id": doc["incident_id"],
            "hazard_category": doc["hazard_category"],
            "title": doc["title"],
            "location": doc["location"],
            "description": doc["description"],
            "severity": doc["severity"],
            "status": doc["status"],
            "reported_by": doc["reported_by"],
            "reported_by_user_id": reported_user_id,
            "identity_verified": auth_verified,
            "provenance": "Authenticated User" if auth_verified else "Unverified Pre-Auth Record",
            "assigned_department": doc.get("assigned_department"),
            "assigned_user_id": doc.get("assigned_user_id"),
            "linked_alert_id": doc.get("linked_alert_id"),
            "state": doc.get("state"),
            "district": doc.get("district"),
            "created_at": doc["created_at"],
            "updated_at": doc["updated_at"],
        }

    @staticmethod
    def _doc_to_incident_history(doc: dict[str, Any]) -> dict[str, Any]:
        auth_verified = bool(doc.get("auth_verified", False))
        return {
            "id": doc.get("id"),
            "incident_id": doc["incident_id"],
            "action": doc["action"],
            "previous_status": doc.get("previous_status"),
            "new_status": doc["new_status"],
            "actor": doc["actor"],
            "actor_user_id": doc.get("actor_user_id"),
            "identity_verified": auth_verified,
            "provenance": "Authenticated User" if auth_verified else "Unverified Pre-Auth Record",
            "update_type": doc.get("update_type") or "lifecycle",
            "note": doc["note"],
            "changed_at": doc["changed_at"],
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

        users = self.db["users"]
        if users.find_one({"$or": [{"username": cleaned_username}, {"email": cleaned_email}]}) is not None:
            raise ConflictError("Username or email is already registered.")

        doc = {
            "_id": user_id,
            "user_id": user_id,
            "full_name": cleaned_name,
            "username": cleaned_username,
            "email": cleaned_email,
            "password_hash": password_hash,
            "role": cleaned_role,
            "department": cleaned_department,
            "status": cleaned_status,
            "created_at": now,
            "updated_at": now,
            "last_login_at": None,
        }
        try:
            users.insert_one(doc)
        except DuplicateKeyError:
            raise ConflictError("Username or email is already registered.") from None
        return self._doc_to_user(doc)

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

        users = self.db["users"]

        def _tx(session: Any) -> dict[str, Any]:
            self._acquire_admin_guard(session)
            if users.count_documents({"role": "ADMIN", "status": "ACTIVE"}, session=session) > 0:
                raise ConflictError("An active administrator already exists; bootstrap refused.")

            if (
                users.find_one(
                    {"$or": [{"username": cleaned_username}, {"email": cleaned_email}]},
                    session=session,
                )
                is not None
            ):
                raise ConflictError("Username or email is already registered.")

            doc = {
                "_id": user_id,
                "user_id": user_id,
                "full_name": cleaned_name,
                "username": cleaned_username,
                "email": cleaned_email,
                "password_hash": password_hash,
                "role": "ADMIN",
                "department": None,
                "status": "ACTIVE",
                "created_at": now,
                "updated_at": now,
                "last_login_at": None,
            }
            try:
                users.insert_one(doc, session=session)
            except DuplicateKeyError:
                raise ConflictError("Username or email is already registered.") from None
            return doc

        created = self._run_in_transaction("Admin bootstrap transaction failed", _tx)
        return self._doc_to_user(created)

    def authenticate_user(self, identifier: str, password: str) -> dict[str, Any] | None:
        if not isinstance(identifier, str) or not isinstance(password, str):
            return None
        cleaned = identifier.strip().lower()
        if not cleaned or not password:
            return None

        users = self.db["users"]
        doc = users.find_one({"$or": [{"username": cleaned}, {"email": cleaned}]})
        if doc is None:
            check_password_hash(_DUMMY_PASSWORD_HASH, password)
            return None

        valid_pw = check_password_hash(doc["password_hash"], password)
        if not valid_pw or doc.get("status") != "ACTIVE":
            return None

        now = _now_ist_iso()
        updated = users.find_one_and_update(
            {"user_id": doc["user_id"]},
            {"$set": {"last_login_at": now, "updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return self._doc_to_user(updated or doc)

    def get_user(self, user_id: str) -> dict[str, Any]:
        cleaned_id = _clean_required_text(user_id, "user_id", min_len=3, max_len=40)
        doc = self.db["users"].find_one({"user_id": cleaned_id})
        if doc is None:
            raise NotFoundError(f"User '{cleaned_id}' not found.")
        return self._doc_to_user(doc)

    def list_users(
        self,
        role: str | None = None,
        status: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        filt: dict[str, Any] = {}
        if role:
            filt["role"] = _validate_enum(role, USER_ROLES, "role")
        if status:
            filt["status"] = _validate_enum(status, ACCOUNT_STATUSES, "status")
        if query and query.strip():
            rx = _ci_contains_regex(query)
            filt["$or"] = [
                {"user_id": rx},
                {"full_name": rx},
                {"username": rx},
                {"email": rx},
                {"department": rx},
            ]

        docs = list(self.db["users"].find(filt).sort([("created_at", -1), ("user_id", 1)]))
        return [self._doc_to_user(d) for d in docs]

    def list_assignees(self) -> list[dict[str, Any]]:
        """Return minimal active-user directory for incident assignment (no email/hash)."""
        docs = list(
            self.db["users"].find(
                {"status": "ACTIVE"},
                {"_id": 0, "user_id": 1, "full_name": 1, "username": 1, "role": 1, "department": 1},
            ).sort([("role", 1), ("full_name", 1)])
        )
        return [
            {
                "user_id": d["user_id"],
                "full_name": d["full_name"],
                "username": d["username"],
                "role": d["role"],
                "department": d.get("department"),
            }
            for d in docs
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

        users = self.db["users"]
        now = _now_ist_iso()

        def _tx(session: Any) -> dict[str, Any]:
            doc = users.find_one({"user_id": cleaned_target}, session=session)
            if doc is None:
                raise NotFoundError(f"User '{cleaned_target}' not found.")

            if doc.get("role") == "ADMIN" and doc.get("status") == "ACTIVE" and cleaned_role != "ADMIN":
                self._acquire_admin_guard(session)
                active_admins = users.count_documents(
                    {"role": "ADMIN", "status": "ACTIVE"},
                    session=session,
                )
                if active_admins <= 1:
                    raise ConflictError("Cannot demote the last active administrator.")

            return users.find_one_and_update(
                {"user_id": cleaned_target},
                {"$set": {"role": cleaned_role, "department": cleaned_dept, "updated_at": now}},
                return_document=ReturnDocument.AFTER,
                session=session,
            )

        updated = self._run_in_transaction("User role update transaction failed", _tx)
        return self._doc_to_user(updated)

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

        users = self.db["users"]
        now = _now_ist_iso()

        def _tx(session: Any) -> dict[str, Any]:
            doc = users.find_one({"user_id": cleaned_target}, session=session)
            if doc is None:
                raise NotFoundError(f"User '{cleaned_target}' not found.")

            if doc.get("role") == "ADMIN" and doc.get("status") == "ACTIVE" and cleaned_status == "DISABLED":
                self._acquire_admin_guard(session)
                active_admins = users.count_documents(
                    {"role": "ADMIN", "status": "ACTIVE"},
                    session=session,
                )
                if active_admins <= 1:
                    raise ConflictError("Cannot disable the last active administrator.")

            updated = users.find_one_and_update(
                {"user_id": cleaned_target},
                {"$set": {"status": cleaned_status, "updated_at": now}},
                return_document=ReturnDocument.AFTER,
                session=session,
            )
            if cleaned_status == "DISABLED":
                self.db["refresh_tokens"].update_many(
                    {"user_id": cleaned_target, "revoked_at": None},
                    {"$set": {"revoked_at": now}},
                    session=session,
                )
            return updated

        updated = self._run_in_transaction("User status transaction failed", _tx)
        return self._doc_to_user(updated)

    def store_refresh_token(
        self,
        token_id: str,
        user_id: str,
        raw_token: str,
        expires_at: str,
    ) -> None:
        now = _now_ist_iso()
        token_hash = hash_refresh_token(raw_token)
        self.db["refresh_tokens"].insert_one(
            {
                "_id": token_id,
                "token_id": token_id,
                "user_id": user_id,
                "token_hash": token_hash,
                "expires_at": expires_at,
                "created_at": now,
                "revoked_at": None,
                "replaced_by_token_id": None,
            }
        )

    def rotate_refresh_token(
        self,
        old_token_id: str,
        old_raw_token: str,
        new_token_id: str,
        new_raw_token: str,
        new_expires_at: str,
    ) -> dict[str, Any]:
        """Validate, detect reuse, and atomically rotate a refresh token inside a MongoDB transaction."""
        old_hash = hash_refresh_token(old_raw_token)
        new_hash = hash_refresh_token(new_raw_token)
        now = _now_ist_iso()
        tokens = self.db["refresh_tokens"]

        def _tx(session: Any) -> tuple[dict[str, Any] | None, AuthenticationError | None]:
            # 1. Atomic conditional claim/revocation of the old refresh token
            claimed = tokens.find_one_and_update(
                {
                    "token_id": old_token_id,
                    "token_hash": old_hash,
                    "revoked_at": None,
                    "replaced_by_token_id": None,
                },
                {
                    "$set": {
                        "revoked_at": now,
                        "replaced_by_token_id": new_token_id,
                    }
                },
                return_document=ReturnDocument.AFTER,
                session=session,
            )

            if claimed is None:
                existing = tokens.find_one({"token_id": old_token_id}, session=session)
                if existing is None or existing.get("token_hash") != old_hash:
                    return None, AuthenticationError("Invalid refresh token.")
                # Token was already revoked or rotated -> revoke entire token family for user
                tokens.update_many(
                    {"user_id": existing["user_id"], "revoked_at": None},
                    {"$set": {"revoked_at": now}},
                    session=session,
                )
                return None, AuthenticationError("Refresh token reuse detected; all sessions revoked.")

            # 2. Verify associated user exists and is ACTIVE
            u_doc = self.db["users"].find_one(
                {"user_id": claimed["user_id"]},
                session=session,
            )
            if u_doc is None or u_doc.get("status") != "ACTIVE":
                tokens.update_many(
                    {"user_id": claimed["user_id"], "revoked_at": None},
                    {"$set": {"revoked_at": now}},
                    session=session,
                )
                return None, AuthenticationError("Account is disabled or unavailable.")

            # 3. Insert replacement refresh token
            tokens.insert_one(
                {
                    "_id": new_token_id,
                    "token_id": new_token_id,
                    "user_id": u_doc["user_id"],
                    "token_hash": new_hash,
                    "expires_at": new_expires_at,
                    "created_at": now,
                    "revoked_at": None,
                    "replaced_by_token_id": None,
                },
                session=session,
            )
            return u_doc, None

        user_doc, auth_error = self._run_in_transaction("Refresh token transaction failed", _tx)

        if auth_error is not None:
            raise auth_error

        return self._doc_to_user(user_doc)  # type: ignore[arg-type]

    def revoke_refresh_token(self, token_id: str) -> None:
        now = _now_ist_iso()
        self.db["refresh_tokens"].update_many(
            {"token_id": token_id, "revoked_at": None},
            {"$set": {"revoked_at": now}},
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
        and_clauses: list[dict[str, Any]] = []

        if hazard:
            and_clauses.append({"hazard_category": _validate_enum(hazard, ALL_HAZARD_CATEGORIES, "hazard")})
        if severity:
            and_clauses.append({"severity": _validate_enum(severity, SEVERITY_LEVELS, "severity")})
        if status:
            and_clauses.append({"alert_status": _validate_enum(status, ALERT_STATUSES, "status")})

        if classification and classification.strip():
            cls_norm = classification.strip().upper()
            if cls_norm == "DEMO":
                and_clauses.append({"is_demo": {"$in": [1, True]}})
            elif cls_norm == "HISTORICAL":
                and_clauses.append(
                    {
                        "is_demo": {"$in": [0, False, None]},
                        "data_classification": {"$regex": "^HISTORICAL$", "$options": "i"},
                    }
                )
            elif cls_norm == "STALE":
                and_clauses.append(
                    {
                        "is_demo": {"$in": [0, False, None]},
                        "data_classification": {"$not": {"$regex": "^HISTORICAL$", "$options": "i"}},
                        "$or": [
                            {"data_classification": {"$regex": "^STALE$", "$options": "i"}},
                            {"is_expired": {"$in": [1, True]}},
                            {"alert_status": "Expired"},
                        ],
                    }
                )
            elif cls_norm == "LIVE":
                and_clauses.append(
                    {
                        "is_demo": {"$in": [0, False, None]},
                        "$or": [
                            {"data_classification": {"$in": [None, ""]}},
                            {"data_classification": {"$regex": "^(LIVE|UNVERIFIED)$", "$options": "i"}},
                        ],
                        "is_expired": {"$in": [0, False, None]},
                        "alert_status": {"$ne": "Expired"},
                    }
                )
            elif cls_norm == "OPERATIONAL":
                and_clauses.append(
                    {
                        "is_demo": {"$in": [0, False, None]},
                        "data_classification": {"$not": {"$regex": "^HISTORICAL$", "$options": "i"}},
                    }
                )
            else:
                raise ValidationError(f"Unsupported classification filter '{classification}'.")

        if state and state.strip():
            and_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
        if district and district.strip():
            and_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
        if location and location.strip():
            and_clauses.append({"affected_location": _ci_contains_regex(location)})
        if query and query.strip():
            rx = _ci_contains_regex(query)
            and_clauses.append(
                {
                    "$or": [
                        {"alert_id": rx},
                        {"title": rx},
                        {"description": rx},
                        {"affected_location": rx},
                    ]
                }
            )

        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        docs = list(self.db["alerts"].find(filt).sort([("created_at", -1), ("alert_id", 1)]))
        return [self._doc_to_alert(d) for d in docs]

    def get_alert(self, alert_id: str) -> dict[str, Any]:
        cleaned_id = _clean_required_text(alert_id, "alert_id", min_len=3, max_len=40)
        doc = self.db["alerts"].find_one({"alert_id": cleaned_id})
        if doc is None:
            raise NotFoundError(f"Alert '{cleaned_id}' not found.")
        history_docs = list(
            self.db["alert_review_history"].find({"alert_id": cleaned_id}).sort([("id", 1)])
        )
        alert = self._doc_to_alert(doc)
        alert["review_history"] = [self._doc_to_review_entry(h) for h in history_docs]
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

        alerts = self.db["alerts"]

        def _tx(session: Any) -> None:
            doc = alerts.find_one({"alert_id": cleaned_id}, session=session)
            if doc is None:
                raise NotFoundError(f"Alert '{cleaned_id}' not found.")

            cur_alert_status = doc["alert_status"]
            cur_review_status = doc["officer_review_status"]

            if cleaned_action == "start_review":
                if cur_alert_status != "New":
                    raise ConflictError(f"Cannot start review on alert in status '{cur_alert_status}'.")
                new_alert_status = "Under Review"
                new_review_status = "Under Review"
                new_op_active = 0
            elif cleaned_action == "approve":
                if cur_alert_status not in ("New", "Under Review"):
                    raise ConflictError(f"Cannot approve alert from status '{cur_alert_status}'.")
                new_alert_status = "Approved"
                new_review_status = "Approved"
                new_op_active = 0
            elif cleaned_action == "reject":
                if cur_alert_status not in ("New", "Under Review"):
                    raise ConflictError(f"Cannot reject alert from status '{cur_alert_status}'.")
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
                    raise ConflictError(f"Cannot resolve alert from status '{cur_alert_status}'.")
                new_alert_status = "Resolved"
                new_review_status = cur_review_status
                new_op_active = 0
            else:  # pragma: no cover
                raise ValidationError(f"Unsupported review action: {cleaned_action}")

            res = alerts.update_one(
                {
                    "alert_id": cleaned_id,
                    "alert_status": cur_alert_status,
                    "officer_review_status": cur_review_status,
                },
                {
                    "$set": {
                        "alert_status": new_alert_status,
                        "officer_review_status": new_review_status,
                        "reviewed_by": actor_label,
                        "reviewed_by_user_id": actor_user_id,
                        "review_auth_verified": 1,
                        "reviewed_at": now,
                        "review_reason": cleaned_reason,
                        "operational_response_active": new_op_active,
                        "updated_at": now,
                    }
                },
                session=session,
            )
            if getattr(res, "matched_count", 1) != 1:
                raise ConflictError(f"Alert '{cleaned_id}' was modified concurrently; please retry.")

            hist_id = self._next_sequence(
                "alert_review_history", "alert_review_history", session=session
            )
            self.db["alert_review_history"].insert_one(
                {
                    "_id": hist_id,
                    "id": hist_id,
                    "alert_id": cleaned_id,
                    "action": cleaned_action,
                    "previous_alert_status": cur_alert_status,
                    "new_alert_status": new_alert_status,
                    "previous_review_status": cur_review_status,
                    "new_review_status": new_review_status,
                    "actor": actor_label,
                    "actor_user_id": actor_user_id,
                    "auth_verified": 1,
                    "reason": cleaned_reason,
                    "acted_at": now,
                },
                session=session,
            )

        self._run_in_transaction("Alert review transaction failed", _tx)
        return self.get_alert(cleaned_id)

    # ------------------------------------------------------------------
    # Incidents & Scoped Visibility / Progress Updates
    # ------------------------------------------------------------------

    @staticmethod
    def _can_user_view_incident(doc: dict[str, Any], current_user: dict[str, Any]) -> bool:
        role = current_user["role"]
        if role in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            return True
        user_id = current_user["user_id"]
        if role == "DEPARTMENT_OFFICER":
            user_dept = (current_user.get("department") or "").strip().lower()
            inc_dept = (doc.get("assigned_department") or "").strip().lower()
            return doc.get("assigned_user_id") == user_id or (bool(user_dept) and inc_dept == user_dept)
        if role == "FIELD_RESPONDER":
            return doc.get("assigned_user_id") == user_id or doc.get("reported_by_user_id") == user_id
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
        and_clauses: list[dict[str, Any]] = []
        role = current_user["role"]
        user_id = current_user["user_id"]

        if role == "DEPARTMENT_OFFICER":
            dept = (current_user.get("department") or "").strip()
            if dept:
                and_clauses.append(
                    {
                        "$or": [
                            {"assigned_user_id": user_id},
                            {"assigned_department": {"$regex": f"^{re.escape(dept)}$", "$options": "i"}},
                        ]
                    }
                )
            else:
                and_clauses.append({"assigned_user_id": user_id})
        elif role == "FIELD_RESPONDER":
            and_clauses.append({"$or": [{"assigned_user_id": user_id}, {"reported_by_user_id": user_id}]})
        elif role not in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER"):
            raise ForbiddenError("Insufficient permissions to view incidents.")

        if hazard:
            and_clauses.append({"hazard_category": _validate_enum(hazard, ALL_HAZARD_CATEGORIES, "hazard")})
        if severity:
            and_clauses.append({"severity": _validate_enum(severity, SEVERITY_LEVELS, "severity")})
        if status:
            and_clauses.append({"status": _validate_enum(status, INCIDENT_STATUSES, "status")})
        if state and state.strip():
            and_clauses.append({"state": _ci_in_regex(state_match_candidates(state))})
        if district and district.strip():
            and_clauses.append({"district": _ci_in_regex(district_match_candidates(district))})
        if location and location.strip():
            and_clauses.append({"location": _ci_contains_regex(location)})
        if query and query.strip():
            rx = _ci_contains_regex(query)
            and_clauses.append(
                {
                    "$or": [
                        {"incident_id": rx},
                        {"title": rx},
                        {"description": rx},
                        {"location": rx},
                    ]
                }
            )

        filt: dict[str, Any] = {"$and": and_clauses} if and_clauses else {}
        docs = list(self.db["incidents"].find(filt).sort([("created_at", -1), ("incident_id", -1)]))
        return [self._doc_to_incident(d) for d in docs]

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

        incidents = self.db["incidents"]
        min_next_num = 1

        for attempt in range(_MAX_INCIDENT_ID_RETRIES + 1):
            def _tx(session: Any) -> str:
                st = cleaned_state
                dt = cleaned_district
                if cleaned_alert_id is not None:
                    if not can_assign:
                        raise ForbiddenError("Only ADMIN or DISASTER_MANAGEMENT_OFFICER can link alerts.")
                    alert_exists = self.db["alerts"].find_one({"alert_id": cleaned_alert_id}, session=session)
                    if alert_exists is None:
                        raise NotFoundError(f"Linked alert '{cleaned_alert_id}' not found.")
                    if not st and alert_exists.get("state"):
                        st = alert_exists["state"]
                    if not dt and alert_exists.get("district"):
                        dt = alert_exists["district"]

                if cleaned_assignee is not None:
                    assignee_exists = self.db["users"].find_one(
                        {"user_id": cleaned_assignee, "status": "ACTIVE"},
                        session=session,
                    )
                    if assignee_exists is None:
                        raise NotFoundError(f"Assigned active user '{cleaned_assignee}' not found.")

                next_num = max(min_next_num, int(incidents.count_documents({}, session=session)) + 1)
                while True:
                    inc_id = f"INC-{year}-{next_num:04d}"
                    if incidents.find_one({"incident_id": inc_id}, session=session) is not None:
                        next_num += 1
                        continue
                    break

                doc = {
                    "_id": inc_id,
                    "incident_id": inc_id,
                    "hazard_category": cleaned_hazard,
                    "title": cleaned_title,
                    "location": cleaned_location,
                    "description": cleaned_description,
                    "severity": cleaned_severity,
                    "status": "Reported",
                    "reported_by": actor_label,
                    "reported_by_user_id": actor_user_id,
                    "assigned_department": cleaned_dept,
                    "assigned_user_id": cleaned_assignee,
                    "linked_alert_id": cleaned_alert_id,
                    "state": st,
                    "district": dt,
                    "created_at": now,
                    "updated_at": now,
                }
                try:
                    incidents.insert_one(doc, session=session)
                except DuplicateKeyError as exc:
                    if _is_incident_id_duplicate(exc, inc_id):
                        raise _IncidentIdCollision(next_num + 1) from None
                    raise
                hist_id = self._next_sequence("incident_history", "incident_history", session=session)
                self.db["incident_history"].insert_one(
                    {
                        "_id": hist_id,
                        "id": hist_id,
                        "incident_id": inc_id,
                        "action": "created",
                        "previous_status": None,
                        "new_status": "Reported",
                        "actor": actor_label,
                        "actor_user_id": actor_user_id,
                        "auth_verified": 1,
                        "update_type": "lifecycle",
                        "note": f"Incident registered ({cleaned_hazard}, severity {cleaned_severity}).",
                        "changed_at": now,
                    },
                    session=session,
                )
                return inc_id

            try:
                incident_id = self._run_in_transaction("Incident creation transaction failed", _tx)
                break
            except _IncidentIdCollision as collision:
                if attempt >= _MAX_INCIDENT_ID_RETRIES:
                    raise RuntimeError(
                        "Incident creation failed after concurrent ID collision retries (DuplicateKeyError)."
                    ) from None
                min_next_num = collision.next_num

        return self.get_incident_for_user(incident_id, actor_user)

    def get_incident_for_user(
        self,
        incident_id: str,
        current_user: dict[str, Any],
    ) -> dict[str, Any]:
        cleaned_id = _clean_required_text(incident_id, "incident_id", min_len=3, max_len=40)
        doc = self.db["incidents"].find_one({"incident_id": cleaned_id})
        if doc is None:
            raise NotFoundError(f"Incident '{cleaned_id}' not found.")
        if not self._can_user_view_incident(doc, current_user):
            raise ForbiddenError("You do not have permission to view this incident.")
        history_docs = list(
            self.db["incident_history"].find({"incident_id": cleaned_id}).sort([("id", 1)])
        )
        incident = self._doc_to_incident(doc)
        incident["history"] = [self._doc_to_incident_history(h) for h in history_docs]
        return incident

    def get_incident_history_for_user(
        self,
        incident_id: str,
        current_user: dict[str, Any],
    ) -> list[dict[str, Any]]:
        cleaned_id = _clean_required_text(incident_id, "incident_id", min_len=3, max_len=40)
        doc = self.db["incidents"].find_one({"incident_id": cleaned_id})
        if doc is None:
            raise NotFoundError(f"Incident '{cleaned_id}' not found.")
        if not self._can_user_view_incident(doc, current_user):
            raise ForbiddenError("You do not have permission to view this incident's history.")
        rows = list(self.db["incident_history"].find({"incident_id": cleaned_id}).sort([("id", 1)]))
        return [self._doc_to_incident_history(r) for r in rows]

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

        incidents = self.db["incidents"]

        def _tx(session: Any) -> None:
            doc = incidents.find_one({"incident_id": cleaned_id}, session=session)
            if doc is None:
                raise NotFoundError(f"Incident '{cleaned_id}' not found.")

            current_status = doc["status"]
            if target_status == current_status:
                raise ConflictError(f"Incident is already in status '{current_status}'.")

            allowed_next = ALLOWED_INCIDENT_TRANSITIONS.get(current_status, ())
            if target_status not in allowed_next:
                raise ConflictError(
                    f"Cannot transition incident from '{current_status}' to '{target_status}'. "
                    f"Allowed next statuses: {', '.join(allowed_next) or 'none'}."
                )

            res = incidents.update_one(
                {"incident_id": cleaned_id, "status": current_status},
                {"$set": {"status": target_status, "updated_at": now}},
                session=session,
            )
            if getattr(res, "matched_count", 1) != 1:
                raise ConflictError(
                    f"Incident '{cleaned_id}' was modified concurrently; please retry."
                )

            hist_id = self._next_sequence(
                "incident_history", "incident_history", session=session
            )
            self.db["incident_history"].insert_one(
                {
                    "_id": hist_id,
                    "id": hist_id,
                    "incident_id": cleaned_id,
                    "action": "status_updated",
                    "previous_status": current_status,
                    "new_status": target_status,
                    "actor": actor_label,
                    "actor_user_id": actor_user_id,
                    "auth_verified": 1,
                    "update_type": "lifecycle",
                    "note": cleaned_note,
                    "changed_at": now,
                },
                session=session,
            )

        self._run_in_transaction("Incident status transaction failed", _tx)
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

        incidents = self.db["incidents"]

        def _tx(session: Any) -> None:
            doc = incidents.find_one({"incident_id": cleaned_id}, session=session)
            if doc is None:
                raise NotFoundError(f"Incident '{cleaned_id}' not found.")

            if cleaned_assignee is not None:
                if (
                    self.db["users"].find_one(
                        {"user_id": cleaned_assignee, "status": "ACTIVE"},
                        session=session,
                    )
                    is None
                ):
                    raise NotFoundError(f"Active user '{cleaned_assignee}' not found.")

            incidents.update_one(
                {"incident_id": cleaned_id},
                {
                    "$set": {
                        "assigned_department": cleaned_dept,
                        "assigned_user_id": cleaned_assignee,
                        "updated_at": now,
                    }
                },
                session=session,
            )
            hist_id = self._next_sequence("incident_history", "incident_history", session=session)
            self.db["incident_history"].insert_one(
                {
                    "_id": hist_id,
                    "id": hist_id,
                    "incident_id": cleaned_id,
                    "action": "assigned",
                    "previous_status": doc["status"],
                    "new_status": doc["status"],
                    "actor": actor_label,
                    "actor_user_id": actor_user_id,
                    "auth_verified": 1,
                    "update_type": "assignment",
                    "note": f"Assigned (dept={cleaned_dept or 'none'}, user={cleaned_assignee or 'none'}): {cleaned_note}",
                    "changed_at": now,
                },
                session=session,
            )

        self._run_in_transaction("Incident assignment transaction failed", _tx)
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

        incidents = self.db["incidents"]

        def _tx(session: Any) -> None:
            doc = incidents.find_one({"incident_id": cleaned_id}, session=session)
            if doc is None:
                raise NotFoundError(f"Incident '{cleaned_id}' not found.")
            if not self._can_user_view_incident(doc, actor_user):
                raise ForbiddenError(
                    "You can only submit updates on incidents assigned to or reported by you."
                )
            if doc["status"] == "Closed":
                raise ConflictError("Cannot submit updates on a Closed incident.")

            res = incidents.update_one(
                {"incident_id": cleaned_id, "status": {"$ne": "Closed"}},
                {"$set": {"updated_at": now}},
                session=session,
            )
            if getattr(res, "matched_count", 1) != 1:
                raise ConflictError(
                    f"Incident '{cleaned_id}' was closed or modified concurrently; please retry."
                )

            hist_id = self._next_sequence(
                "incident_history", "incident_history", session=session
            )
            self.db["incident_history"].insert_one(
                {
                    "_id": hist_id,
                    "id": hist_id,
                    "incident_id": cleaned_id,
                    "action": "progress_update",
                    "previous_status": doc["status"],
                    "new_status": doc["status"],
                    "actor": actor_label,
                    "actor_user_id": actor_user_id,
                    "auth_verified": 1,
                    "update_type": cleaned_type,
                    "note": cleaned_note,
                    "changed_at": now,
                },
                session=session,
            )

        self._run_in_transaction("Incident progress update transaction failed", _tx)
        return self.get_incident_for_user(cleaned_id, actor_user)
