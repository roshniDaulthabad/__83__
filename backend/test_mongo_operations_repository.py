"""Isolated unit & parity tests for MongoOperationsRepository (no Atlas writes)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_mongo_ops_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "mongo_ops_parity.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-mongo-ops-2026"

from pymongo import ReturnDocument  # noqa: E402
from pymongo.errors import DuplicateKeyError, PyMongoError  # noqa: E402

from mongo_operations_repository import MongoOperationsRepository  # noqa: E402
from operations_repository import (  # noqa: E402
    AuthenticationError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    SQLiteOperationsRepository,
    ValidationError,
    _now_ist_iso,
)


def _match_expr(val: Any, expr: dict[str, Any]) -> bool:
    for op, target in expr.items():
        if op == "$in":
            if val not in target:
                return False
        elif op == "$ne":
            if val == target:
                return False
        elif op == "$regex":
            flags = re.IGNORECASE if "i" in expr.get("$options", "") else 0
            if val is None or not re.search(target, str(val), flags):
                return False
        elif op == "$options":
            continue
        elif op == "$not":
            if isinstance(target, dict) and _match_expr(val, target):
                return False
        elif op == "$type":
            if target == "number" and not isinstance(val, (int, float)):
                return False
        else:
            raise AssertionError(f"Unsupported operator in test fake: {op}")
    return True


def _match_doc(doc: dict[str, Any], filt: dict[str, Any] | None) -> bool:
    if not filt:
        return True
    for key, cond in filt.items():
        if key == "$and":
            if not all(_match_doc(doc, sub) for sub in cond):
                return False
        elif key == "$or":
            if not any(_match_doc(doc, sub) for sub in cond):
                return False
        else:
            val = doc.get(key)
            if isinstance(cond, dict):
                if not _match_expr(val, cond):
                    return False
            else:
                if val != cond:
                    return False
    return True


class _InMemoryCursor:
    def __init__(self, docs: list[dict[str, Any]], projection: dict[str, int] | None = None) -> None:
        self._docs = docs
        self._projection = projection

    def sort(self, key_list: list[tuple[str, int]]) -> _InMemoryCursor:
        # Python sort is stable; apply keys in reverse order
        for field, direction in reversed(key_list):
            self._docs.sort(
                key=lambda d: (d.get(field) is None, d.get(field) if d.get(field) is not None else ""),
                reverse=(direction < 0),
            )
        return self

    def __iter__(self):
        for d in self._docs:
            out = deepcopy(d)
            if self._projection:
                include_keys = {k for k, v in self._projection.items() if v == 1}
                exclude_keys = {k for k, v in self._projection.items() if v == 0}
                if include_keys:
                    out = {k: v for k, v in out.items() if k in include_keys or (k == "_id" and "_id" not in exclude_keys)}
                elif exclude_keys:
                    for k in exclude_keys:
                        out.pop(k, None)
            yield out


class _UpdateResult:
    def __init__(self, matched_count: int) -> None:
        self.matched_count = matched_count


class _InMemoryCollection:
    def __init__(self, name: str) -> None:
        self.name = name
        self._docs: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.indexes: list[tuple[tuple[tuple[str, int], ...], bool]] = []

    def create_index(self, keys: list[tuple[str, int]], unique: bool = False) -> str:
        with self._lock:
            spec = (tuple(keys), bool(unique))
            if spec not in self.indexes:
                self.indexes.append(spec)
            return "_".join(f"{k}_{d}" for k, d in keys)

    def _check_unique(self, candidate: dict[str, Any], skip_idx: int | None = None) -> None:
        for i, existing in enumerate(self._docs):
            if skip_idx is not None and i == skip_idx:
                continue
            if "_id" in candidate and "_id" in existing and candidate["_id"] == existing["_id"]:
                raise DuplicateKeyError("duplicate _id")
            for keys, is_unique in self.indexes:
                if not is_unique:
                    continue
                if all(existing.get(k) == candidate.get(k) and candidate.get(k) is not None for k, _ in keys):
                    raise DuplicateKeyError(f"duplicate key on {keys}")

    def insert_one(self, doc: dict[str, Any], session: Any | None = None) -> None:
        with self._lock:
            rec = deepcopy(doc)
            if "_id" not in rec:
                rec["_id"] = len(self._docs) + 1
            self._check_unique(rec)
            self._docs.append(rec)

    def find_one(
        self,
        filt: dict[str, Any] | None = None,
        sort: list[tuple[str, int]] | None = None,
        session: Any | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            matches = [deepcopy(d) for d in self._docs if _match_doc(d, filt)]
            if sort and matches:
                cur = _InMemoryCursor(matches).sort(sort)
                matches = list(cur)
            return matches[0] if matches else None

    def find(self, filt: dict[str, Any] | None = None, projection: dict[str, int] | None = None) -> _InMemoryCursor:
        with self._lock:
            matches = [deepcopy(d) for d in self._docs if _match_doc(d, filt)]
        return _InMemoryCursor(matches, projection=projection)

    def count_documents(self, filt: dict[str, Any] | None = None, session: Any | None = None) -> int:
        with self._lock:
            return sum(1 for d in self._docs if _match_doc(d, filt))

    def _apply_update(self, doc: dict[str, Any], update: dict[str, Any], is_insert: bool = False) -> None:
        if "$set" in update:
            for k, v in update["$set"].items():
                doc[k] = deepcopy(v)
        if is_insert and "$setOnInsert" in update:
            for k, v in update["$setOnInsert"].items():
                doc[k] = deepcopy(v)
        if "$inc" in update:
            for k, v in update["$inc"].items():
                doc[k] = (doc.get(k) or 0) + v

    def update_one(
        self,
        filt: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
        session: Any | None = None,
    ) -> _UpdateResult:
        with self._lock:
            for i, d in enumerate(self._docs):
                if _match_doc(d, filt):
                    cand = deepcopy(d)
                    self._apply_update(cand, update, is_insert=False)
                    self._check_unique(cand, skip_idx=i)
                    self._docs[i] = cand
                    return _UpdateResult(1)
            if upsert:
                cand = {k: deepcopy(v) for k, v in filt.items() if not k.startswith("$") and not isinstance(v, dict)}
                self._apply_update(cand, update, is_insert=True)
                self._check_unique(cand)
                self._docs.append(cand)
                return _UpdateResult(0)
            return _UpdateResult(0)

    def update_many(self, filt: dict[str, Any], update: dict[str, Any], session: Any | None = None) -> None:
        with self._lock:
            for i, d in enumerate(self._docs):
                if _match_doc(d, filt):
                    cand = deepcopy(d)
                    self._apply_update(cand, update, is_insert=False)
                    self._docs[i] = cand

    def find_one_and_update(
        self,
        filt: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
        return_document: Any = ReturnDocument.AFTER,
        session: Any | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            for i, d in enumerate(self._docs):
                if _match_doc(d, filt):
                    before = deepcopy(d)
                    after = deepcopy(d)
                    self._apply_update(after, update, is_insert=False)
                    self._check_unique(after, skip_idx=i)
                    self._docs[i] = after
                    return after if return_document == ReturnDocument.AFTER else before
            if upsert:
                cand = {k: deepcopy(v) for k, v in filt.items() if not k.startswith("$") and not isinstance(v, dict)}
                self._apply_update(cand, update, is_insert=True)
                self._check_unique(cand)
                self._docs.append(cand)
                return deepcopy(cand) if return_document == ReturnDocument.AFTER else None
            return None


class _InMemoryTransaction:
    def __init__(self, session: _InMemorySession) -> None:
        self._session = session

    def __enter__(self) -> _InMemoryTransaction:
        self._session._begin_tx()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self._session._end_tx(exc_type is not None)
        return False


class _InMemorySession:
    def __init__(self, client: _InMemoryMongoClient) -> None:
        self._client = client
        self._in_transaction = False
        self._snapshot: dict[str, dict[str, list[dict[str, Any]]]] | None = None

    def __enter__(self) -> _InMemorySession:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        if self._in_transaction:
            self._end_tx(True)
        return False

    def start_transaction(self) -> _InMemoryTransaction:
        return _InMemoryTransaction(self)

    def _begin_tx(self) -> None:
        self._client._tx_lock.acquire()
        self._snapshot = {
            db_name: {coll_name: deepcopy(coll._docs) for coll_name, coll in db._colls.items()}
            for db_name, db in self._client._dbs.items()
        }
        self._in_transaction = True

    def commit_transaction(self) -> None:
        if self._in_transaction:
            self._snapshot = None
            self._in_transaction = False

    def abort_transaction(self) -> None:
        if self._in_transaction and self._snapshot is not None:
            for db_name, colls in self._snapshot.items():
                db = self._client[db_name]
                for coll_name, docs in colls.items():
                    db[coll_name]._docs = docs
            self._snapshot = None
            self._in_transaction = False

    def _end_tx(self, had_exc: bool) -> None:
        try:
            if self._in_transaction:
                if had_exc:
                    self.abort_transaction()
                else:
                    self.commit_transaction()
        finally:
            self._client._tx_lock.release()

    def with_transaction(self, callback, max_retries: int = 4):
        """Simulate PyMongo ClientSession.with_transaction bounded TransientTransactionError retries."""
        for attempt in range(max_retries + 1):
            with self.start_transaction():
                try:
                    return callback(self)
                except PyMongoError as exc:
                    self.abort_transaction()
                    has_label = getattr(exc, "has_error_label", lambda _lbl: False)
                    if has_label("TransientTransactionError") and attempt < max_retries:
                        continue
                    raise


class _InMemoryDatabase:
    def __init__(self) -> None:
        self._colls: dict[str, _InMemoryCollection] = {}
        self._lock = threading.Lock()

    def __getitem__(self, name: str) -> _InMemoryCollection:
        with self._lock:
            if name not in self._colls:
                self._colls[name] = _InMemoryCollection(name)
            return self._colls[name]


class _InMemoryMongoClient:
    def __init__(self) -> None:
        self._dbs: dict[str, _InMemoryDatabase] = {}
        self._tx_lock = threading.RLock()

    def __getitem__(self, name: str) -> _InMemoryDatabase:
        if name not in self._dbs:
            self._dbs[name] = _InMemoryDatabase()
        return self._dbs[name]

    def start_session(self) -> _InMemorySession:
        return _InMemorySession(self)


class TestMongoOperationsRepository(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _InMemoryMongoClient()
        self.repo = MongoOperationsRepository(db_name="kavach_test", mongo_client=self.client)
        self.sqlite_path = Path(_TEST_TMP_DIR) / f"{self._testMethodName}.db"
        if self.sqlite_path.exists():
            self.sqlite_path.unlink()
        self.sqlite_repo = SQLiteOperationsRepository(db_path=self.sqlite_path)
        self._seed_demo_alerts()

    def _seed_demo_alerts(self) -> None:
        now = _now_ist_iso()
        for al in [
            {
                "_id": "ALT-2026-001",
                "alert_id": "ALT-2026-001",
                "hazard_category": "Heatwave",
                "title": "Elevated Afternoon Heat Index Advisory (DEMO DATA)",
                "description": "Demo heatwave alert for Telangana.",
                "affected_location": "Hyderabad, Telangana",
                "severity": "High",
                "source": "Demo Simulator",
                "is_demo": 1,
                "is_expired": 0,
                "valid_until": None,
                "event_id": None,
                "data_classification": "DEMO",
                "created_at": now,
                "alert_status": "New",
                "officer_review_status": "Pending Review",
                "reviewed_by": None,
                "reviewed_by_user_id": None,
                "review_auth_verified": 0,
                "reviewed_at": None,
                "review_reason": None,
                "operational_response_active": 0,
                "state": "Telangana",
                "district": "Hyderabad",
                "updated_at": now,
            },
            {
                "_id": "ALT-LIVE-001",
                "alert_id": "ALT-LIVE-001",
                "hazard_category": "Flood",
                "title": "River Gauge Rising",
                "description": "Live flood watch near Vijayawada.",
                "affected_location": "Vijayawada, Andhra Pradesh",
                "severity": "Critical",
                "source": "USGS/GDACS",
                "is_demo": 0,
                "is_expired": 0,
                "valid_until": None,
                "event_id": "EVT-1",
                "data_classification": "LIVE",
                "created_at": now,
                "alert_status": "New",
                "officer_review_status": "Pending Review",
                "reviewed_by": None,
                "reviewed_by_user_id": None,
                "review_auth_verified": 0,
                "reviewed_at": None,
                "review_reason": None,
                "operational_response_active": 0,
                "state": "Andhra Pradesh",
                "district": "NTR",
                "updated_at": now,
            },
        ]:
            self.repo.db["alerts"].insert_one(al)

    def test_1_indexes_and_no_duplicate_index_specs(self) -> None:
        users_coll = self.repo.db["users"]
        # Unique indexes on username and email must exist exactly once
        username_idxs = [idx for idx in users_coll.indexes if idx[0] == (("username", 1),)]
        email_idxs = [idx for idx in users_coll.indexes if idx[0] == (("email", 1),)]
        self.assertEqual(len(username_idxs), 1)
        self.assertTrue(username_idxs[0][1])  # unique=True
        self.assertEqual(len(email_idxs), 1)
        self.assertTrue(email_idxs[0][1])  # unique=True

        rt_coll = self.repo.db["refresh_tokens"]
        self.assertIn(((("token_hash", 1),), True), rt_coll.indexes)
        self.assertIn(((("user_id", 1),), False), rt_coll.indexes)

    def test_2_user_lifecycle_auth_and_parity(self) -> None:
        admin_m = self.repo.bootstrap_admin("Admin One", "admin1", "admin1@kavach.in", "StrongPass123!")
        admin_s = self.sqlite_repo.bootstrap_admin("Admin One", "admin1", "admin1@kavach.in", "StrongPass123!")
        self.assertEqual(set(admin_m.keys()), set(admin_s.keys()))
        self.assertEqual(admin_m["role"], "ADMIN")
        self.assertEqual(admin_m["status"], "ACTIVE")

        with self.assertRaises(ConflictError):
            self.repo.bootstrap_admin("Admin Two", "admin2", "admin2@kavach.in", "StrongPass123!")

        with self.assertRaises(ForbiddenError):
            self.repo.create_user("Bad", "baduser", "bad@kavach.in", "StrongPass123!", role="ADMIN", allow_privileged=False)

        dmo = self.repo.create_user(
            "DMO Officer",
            "dmo1",
            "dmo1@kavach.in",
            "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER",
            department="SDMA",
            allow_privileged=True,
        )
        dept = self.repo.create_user(
            "Dept Officer",
            "dept1",
            "dept1@kavach.in",
            "StrongPass123!",
            role="DEPARTMENT_OFFICER",
            department="Health",
            allow_privileged=True,
        )
        resp = self.repo.create_user("Responder One", "resp1", "resp1@kavach.in", "StrongPass123!")

        with self.assertRaises(ConflictError):
            self.repo.create_user("Dup", "resp1", "other@kavach.in", "StrongPass123!")

        auth_ok = self.repo.authenticate_user("DMO1", "StrongPass123!")
        self.assertIsNotNone(auth_ok)
        self.assertIsNotNone(auth_ok["last_login_at"])
        self.assertIsNone(self.repo.authenticate_user("dmo1", "wrong-password"))
        self.assertIsNone(self.repo.authenticate_user("nobody", "StrongPass123!"))

        fetched = self.repo.get_user(dmo["user_id"])
        self.assertEqual(fetched["username"], "dmo1")
        with self.assertRaises(NotFoundError):
            self.repo.get_user("USR-DOESNOTEXIST")

        listed = self.repo.list_users(role="DEPARTMENT_OFFICER", status="ACTIVE", query="dept1")
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["user_id"], dept["user_id"])

        assignees = self.repo.list_assignees()
        self.assertEqual(len(assignees), 4)
        self.assertNotIn("email", assignees[0])

        with self.assertRaises(ForbiddenError):
            self.repo.update_user_role(admin_m["user_id"], "FIELD_RESPONDER", admin_m["user_id"])
        with self.assertRaises(ConflictError):
            self.repo.update_user_role(admin_m["user_id"], "FIELD_RESPONDER", dmo["user_id"])

        updated_resp = self.repo.update_user_role(resp["user_id"], "DEPARTMENT_OFFICER", admin_m["user_id"], department="Fire")
        self.assertEqual(updated_resp["role"], "DEPARTMENT_OFFICER")
        self.assertEqual(updated_resp["department"], "Fire")

        with self.assertRaises(ForbiddenError):
            self.repo.set_user_status(admin_m["user_id"], "DISABLED", admin_m["user_id"])
        disabled = self.repo.set_user_status(resp["user_id"], "DISABLED", admin_m["user_id"])
        self.assertEqual(disabled["status"], "DISABLED")
        self.assertIsNone(self.repo.authenticate_user("resp1", "StrongPass123!"))

    def test_3_refresh_token_security_and_concurrent_rotation(self) -> None:
        user = self.repo.create_user("Token User", "tokuser", "tok@kavach.in", "StrongPass123!")
        self.repo.store_refresh_token("TOK-1", user["user_id"], "raw-secret-1", "2099-01-01T00:00:00+05:30")
        self.repo.store_refresh_token("TOK-OTHER", user["user_id"], "raw-secret-other", "2099-01-01T00:00:00+05:30")

        # Concurrent rotation race: 6 threads attempt to rotate TOK-1 simultaneously
        def _attempt(i: int):
            return self.repo.rotate_refresh_token(
                "TOK-1",
                "raw-secret-1",
                f"TOK-NEW-{i}",
                f"raw-new-{i}",
                "2099-01-02T00:00:00+05:30",
            )

        successes = 0
        auth_errors = 0
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(_attempt, i) for i in range(6)]
            for f in futs:
                try:
                    res = f.result()
                    if res["user_id"] == user["user_id"]:
                        successes += 1
                except AuthenticationError:
                    auth_errors += 1

        self.assertEqual(successes, 1)
        self.assertEqual(auth_errors, 5)

        # Because reuse was detected on the losing threads, all active sessions (including TOK-OTHER) were revoked
        other_doc = self.repo.db["refresh_tokens"].find_one({"token_id": "TOK-OTHER"})
        self.assertIsNotNone(other_doc["revoked_at"])

        # Explicit revoke_refresh_token works
        self.repo.store_refresh_token("TOK-2", user["user_id"], "raw-secret-2", "2099-01-01T00:00:00+05:30")
        self.repo.revoke_refresh_token("TOK-2")
        tok2 = self.repo.db["refresh_tokens"].find_one({"token_id": "TOK-2"})
        self.assertIsNotNone(tok2["revoked_at"])

    def test_4_alerts_review_and_integer_id_counters(self) -> None:
        dmo = self.repo.create_user(
            "Alert DMO", "alertdmo", "alertdmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )

        demo_alerts = self.repo.list_alerts(classification="DEMO")
        self.assertEqual(len(demo_alerts), 1)
        self.assertEqual(demo_alerts[0]["alert_id"], "ALT-2026-001")

        live_alerts = self.repo.list_alerts(classification="LIVE", state="Andhra Pradesh")
        self.assertEqual(len(live_alerts), 1)
        self.assertEqual(live_alerts[0]["alert_id"], "ALT-LIVE-001")

        # Seed a pre-existing migrated review history doc with id=41 to verify counter starts at 42
        self.repo.db["alert_review_history"].insert_one({"_id": 41, "id": 41, "alert_id": "ALT-LEGACY"})

        reviewed = self.repo.review_alert("ALT-LIVE-001", "start_review", dmo, "Triaging flood gauge")
        self.assertEqual(reviewed["alert_status"], "Under Review")
        self.assertEqual(len(reviewed["review_history"]), 1)
        self.assertEqual(reviewed["review_history"][0]["id"], 42)

        approved = self.repo.review_alert("ALT-LIVE-001", "approve", dmo, "Verified threshold breach")
        self.assertEqual(approved["alert_status"], "Approved")
        self.assertEqual(approved["review_history"][1]["id"], 43)

        active = self.repo.review_alert("ALT-LIVE-001", "activate_response", dmo, "Activating district SOP")
        self.assertTrue(active["operational_response_active"])

        resolved = self.repo.review_alert("ALT-LIVE-001", "resolve", dmo, "Water levels receded")
        self.assertEqual(resolved["alert_status"], "Resolved")

        # Parity check of alert & review entry keys against SQLite
        sql_alert = self.sqlite_repo.get_alert("ALT-2026-001")
        self.assertEqual(set(reviewed.keys()), set(sql_alert.keys()))
        sql_dmo = self.sqlite_repo.create_user(
            "Alert DMO", "alertdmo", "alertdmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        sql_rev = self.sqlite_repo.review_alert("ALT-2026-001", "start_review", sql_dmo, "Parity check")
        self.assertEqual(set(reviewed["review_history"][0].keys()), set(sql_rev["review_history"][0].keys()))

    def test_5_incidents_rbac_transitions_and_parity(self) -> None:
        dmo = self.repo.create_user(
            "Inc DMO", "incdmo", "incdmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        dept = self.repo.create_user(
            "Inc Dept", "incdept", "incdept@kavach.in", "StrongPass123!",
            role="DEPARTMENT_OFFICER", department="Revenue", allow_privileged=True,
        )
        resp1 = self.repo.create_user("Resp 1", "incresp1", "incresp1@kavach.in", "StrongPass123!")
        resp2 = self.repo.create_user("Resp 2", "incresp2", "incresp2@kavach.in", "StrongPass123!")

        inc = self.repo.create_incident(
            hazard_category="Flood",
            title="Low-lying road inundation",
            location="Vijayawada East",
            description="Waterlogging blocking ambulance corridor.",
            severity="High",
            actor_user=dmo,
            linked_alert_id="ALT-LIVE-001",
            assigned_department="Revenue",
            assigned_user_id=resp1["user_id"],
        )
        self.assertEqual(inc["state"], "Andhra Pradesh")
        self.assertEqual(inc["history"][0]["id"], 1)

        # RBAC visibility checks
        self.assertEqual(len(self.repo.list_incidents_for_user(dept)), 1)
        self.assertEqual(len(self.repo.list_incidents_for_user(resp1)), 1)
        self.assertEqual(len(self.repo.list_incidents_for_user(resp2)), 0)
        with self.assertRaises(ForbiddenError):
            self.repo.get_incident_for_user(inc["incident_id"], resp2)
        with self.assertRaises(ForbiddenError):
            self.repo.get_incident_history_for_user(inc["incident_id"], resp2)

        # Status transition + invalid transition
        with self.assertRaises(ConflictError):
            self.repo.update_incident_status(inc["incident_id"], "Resolved", dmo, "Skipping verify")
        verified = self.repo.update_incident_status(inc["incident_id"], "Verified", dmo, "Confirmed by control room")
        self.assertEqual(verified["status"], "Verified")

        # Reassign + progress update
        reassigned = self.repo.assign_incident(inc["incident_id"], "Revenue", resp2["user_id"], dmo, "Handing over to Resp 2")
        self.assertEqual(reassigned["assigned_user_id"], resp2["user_id"])

        with self.assertRaises(ForbiddenError):
            self.repo.add_incident_progress_update(inc["incident_id"], "DEPARTMENT_UPDATE", "Bad type", resp2)
        updated = self.repo.add_incident_progress_update(inc["incident_id"], "FIELD_REPORT", "Pumps deployed on site", resp2)
        self.assertEqual(len(updated["history"]), 4)
        self.assertEqual([h["id"] for h in updated["history"]], [1, 2, 3, 4])

        hist = self.repo.get_incident_history_for_user(inc["incident_id"], dept)
        self.assertEqual(len(hist), 4)

        # Parity check of incident & history keys against SQLite
        sql_dmo = self.sqlite_repo.create_user(
            "Inc DMO", "incdmo", "incdmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        sql_inc = self.sqlite_repo.create_incident(
            hazard_category="Flood",
            title="Low-lying road inundation",
            location="Vijayawada East",
            description="Waterlogging blocking ambulance corridor.",
            severity="High",
            actor_user=sql_dmo,
        )
        self.assertEqual(set(updated.keys()), set(sql_inc.keys()))
        self.assertEqual(set(updated["history"][0].keys()), set(sql_inc["history"][0].keys()))

        # Invalid input raises ValidationError
        with self.assertRaises(ValidationError):
            self.repo.create_incident("InvalidHazard", "Title", "Loc", "Description", "High", dmo)

    def test_6_refresh_token_transaction_rollback_and_security(self) -> None:
        user = self.repo.create_user("Tx User", "txuser", "txuser@kavach.in", "StrongPass123!")
        self.repo.store_refresh_token("TOK-TX-1", user["user_id"], "raw-tx-1", "2099-01-01T00:00:00+05:30")
        self.repo.store_refresh_token("TOK-TX-SIBLING", user["user_id"], "raw-tx-sib", "2099-01-01T00:00:00+05:30")

        tokens_coll = self.repo.db["refresh_tokens"]
        orig_insert = tokens_coll.insert_one

        # 1. Replacement-token insertion PyMongoError -> transaction aborts, old token stays unrevoked,
        #    and sanitized RuntimeError is raised without leaking secret/token values
        def _failing_insert(doc, session=None):
            raise PyMongoError("mongodb+srv://secret:pass@cluster/kavach raw-tx-1")

        tokens_coll.insert_one = _failing_insert
        try:
            with self.assertRaises(RuntimeError) as ctx:
                self.repo.rotate_refresh_token(
                    "TOK-TX-1", "raw-tx-1", "TOK-TX-2", "raw-tx-2", "2099-01-02T00:00:00+05:30"
                )
            self.assertNotIn("secret:pass", str(ctx.exception))
            self.assertNotIn("raw-tx-1", str(ctx.exception))
            self.assertIn("PyMongoError", str(ctx.exception))
        finally:
            tokens_coll.insert_one = orig_insert

        old_tok = tokens_coll.find_one({"token_id": "TOK-TX-1"})
        self.assertIsNone(old_tok["revoked_at"])
        self.assertIsNone(old_tok["replaced_by_token_id"])
        self.assertIsNone(tokens_coll.find_one({"token_id": "TOK-TX-2"}))

        # 2. Successful rotation after transient failure
        rotated_user = self.repo.rotate_refresh_token(
            "TOK-TX-1", "raw-tx-1", "TOK-TX-2", "raw-tx-2", "2099-01-02T00:00:00+05:30"
        )
        self.assertEqual(rotated_user["user_id"], user["user_id"])
        old_tok_after = tokens_coll.find_one({"token_id": "TOK-TX-1"})
        self.assertIsNotNone(old_tok_after["revoked_at"])
        self.assertEqual(old_tok_after["replaced_by_token_id"], "TOK-TX-2")
        self.assertIsNotNone(tokens_coll.find_one({"token_id": "TOK-TX-2"}))

        # 3. Token reuse on TOK-TX-1 revokes family (TOK-TX-2 and TOK-TX-SIBLING) and commits
        with self.assertRaises(AuthenticationError):
            self.repo.rotate_refresh_token(
                "TOK-TX-1", "raw-tx-1", "TOK-TX-3", "raw-tx-3", "2099-01-03T00:00:00+05:30"
            )
        self.assertIsNotNone(tokens_coll.find_one({"token_id": "TOK-TX-2"})["revoked_at"])
        self.assertIsNotNone(tokens_coll.find_one({"token_id": "TOK-TX-SIBLING"})["revoked_at"])

        # 4. Disabled-user rotation revokes active tokens, commits, and raises AuthenticationError
        self.repo.store_refresh_token("TOK-TX-4", user["user_id"], "raw-tx-4", "2099-01-01T00:00:00+05:30")
        self.repo.db["users"].update_one({"user_id": user["user_id"]}, {"$set": {"status": "DISABLED"}})
        with self.assertRaises(AuthenticationError):
            self.repo.rotate_refresh_token(
                "TOK-TX-4", "raw-tx-4", "TOK-TX-5", "raw-tx-5", "2099-01-04T00:00:00+05:30"
            )
        self.assertIsNotNone(tokens_coll.find_one({"token_id": "TOK-TX-4"})["revoked_at"])
        self.assertIsNone(tokens_coll.find_one({"token_id": "TOK-TX-5"}))

    def test_7_alert_and_incident_tx_rollback_and_concurrency(self) -> None:
        """Fake-based transaction rollback & optimistic concurrency tests for alerts and incidents."""
        dmo = self.repo.create_user(
            "StepB DMO", "stepbdmo", "stepbdmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )

        # A. Alert transaction rollback on history insertion failure
        hist_coll = self.repo.db["alert_review_history"]
        orig_alert_hist_insert = hist_coll.insert_one

        def _fail_alert_hist(doc, session=None):
            raise PyMongoError("simulated alert_review_history failure")

        hist_coll.insert_one = _fail_alert_hist
        try:
            with self.assertRaises(RuntimeError):
                self.repo.review_alert("ALT-LIVE-001", "start_review", dmo, "Testing rollback")
        finally:
            hist_coll.insert_one = orig_alert_hist_insert

        alert_after_rb = self.repo.get_alert("ALT-LIVE-001")
        self.assertEqual(alert_after_rb["alert_status"], "New")
        self.assertEqual(alert_after_rb["officer_review_status"], "Pending Review")
        self.assertEqual(len(alert_after_rb["review_history"]), 0)

        # B. Alert optimistic concurrency: 2 concurrent threads attempt start_review
        barrier_a = threading.Barrier(2)

        def _race_alert(_i: int):
            barrier_a.wait(timeout=5)
            return self.repo.review_alert("ALT-LIVE-001", "start_review", dmo, "Concurrent triage")

        a_ok = 0
        a_conflicts = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            for fut in [pool.submit(_race_alert, i) for i in range(2)]:
                try:
                    fut.result()
                    a_ok += 1
                except ConflictError:
                    a_conflicts += 1
        self.assertEqual(a_ok, 1)
        self.assertEqual(a_conflicts, 1)
        self.assertEqual(len(self.repo.get_alert("ALT-LIVE-001")["review_history"]), 1)

        # Also verify explicit matched_count == 0 raises ConflictError without inserting history
        alerts_coll = self.repo.db["alerts"]
        orig_alert_update = alerts_coll.update_one
        alerts_coll.update_one = lambda f, u, upsert=False, session=None: _UpdateResult(0)
        try:
            with self.assertRaises(ConflictError):
                self.repo.review_alert("ALT-LIVE-001", "approve", dmo, "Stale check")
        finally:
            alerts_coll.update_one = orig_alert_update
        self.assertEqual(len(self.repo.get_alert("ALT-LIVE-001")["review_history"]), 1)

        # C. Incident transaction rollback on incident_history insertion failure
        inc = self.repo.create_incident(
            "Flood", "Bridge Submergence", "Vijayawada", "Water over bridge deck.", "High", dmo
        )
        inc_hist_coll = self.repo.db["incident_history"]
        orig_inc_hist_insert = inc_hist_coll.insert_one

        def _fail_inc_hist(doc, session=None):
            raise PyMongoError("simulated incident_history failure")

        inc_hist_coll.insert_one = _fail_inc_hist
        try:
            with self.assertRaises(RuntimeError):
                self.repo.update_incident_status(inc["incident_id"], "Verified", dmo, "Should rollback")
        finally:
            inc_hist_coll.insert_one = orig_inc_hist_insert

        inc_after_rb = self.repo.get_incident_for_user(inc["incident_id"], dmo)
        self.assertEqual(inc_after_rb["status"], "Reported")
        self.assertEqual(len(inc_after_rb["history"]), 1)

        # D. Incident optimistic concurrency: 2 concurrent threads attempt Verified transition
        barrier_i = threading.Barrier(2)

        def _race_inc(_i: int):
            barrier_i.wait(timeout=5)
            return self.repo.update_incident_status(inc["incident_id"], "Verified", dmo, "Concurrent verify")

        i_ok = 0
        i_conflicts = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            for fut in [pool.submit(_race_inc, i) for i in range(2)]:
                try:
                    fut.result()
                    i_ok += 1
                except ConflictError:
                    i_conflicts += 1
        self.assertEqual(i_ok, 1)
        self.assertEqual(i_conflicts, 1)
        self.assertEqual(len(self.repo.get_incident_for_user(inc["incident_id"], dmo)["history"]), 2)

        # E. Progress-update rollback when incident_history insertion fails
        orig_updated_at = self.repo.get_incident_for_user(inc["incident_id"], dmo)["updated_at"]
        inc_hist_coll.insert_one = _fail_inc_hist
        try:
            with self.assertRaises(RuntimeError):
                self.repo.add_incident_progress_update(
                    inc["incident_id"], "DEPARTMENT_UPDATE", "Progress should rollback", dmo
                )
        finally:
            inc_hist_coll.insert_one = orig_inc_hist_insert

        inc_after_prog_rb = self.repo.get_incident_for_user(inc["incident_id"], dmo)
        self.assertEqual(inc_after_prog_rb["updated_at"], orig_updated_at)
        self.assertEqual(len(inc_after_prog_rb["history"]), 2)

    def test_8_transaction_retry_and_remaining_multi_write_ops(self) -> None:
        """Fake-based tests for TransientTransactionError retry, set_user_status, create_incident, and assign_incident."""
        admin = self.repo.bootstrap_admin("Retry Admin", "retryadmin", "retryadmin@kavach.in", "StrongPass123!")
        dmo = self.repo.create_user(
            "Retry DMO", "retrydmo", "retrydmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        resp = self.repo.create_user("Retry Resp", "retryresp", "retryresp@kavach.in", "StrongPass123!")
        self.repo.store_refresh_token("TOK-RETRY-1", resp["user_id"], "raw-retry-1", "2099-01-01T00:00:00+05:30")

        class _TransientErr(PyMongoError):
            def has_error_label(self, label: str) -> bool:
                return label == "TransientTransactionError"

        # 1. TransientTransactionError during sequence allocation retries and succeeds once
        counters_coll = self.repo.db["counters"]
        orig_find_upd = counters_coll.find_one_and_update
        attempts = {"n": 0}

        def _flaky_counter(filt, update, upsert=False, return_document=ReturnDocument.AFTER, session=None):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise _TransientErr("WriteConflict")
            return orig_find_upd(filt, update, upsert=upsert, return_document=return_document, session=session)

        counters_coll.find_one_and_update = _flaky_counter
        try:
            reviewed = self.repo.review_alert("ALT-LIVE-001", "start_review", dmo, "Transient retry test")
        finally:
            counters_coll.find_one_and_update = orig_find_upd

        self.assertEqual(attempts["n"], 3)
        self.assertEqual(reviewed["alert_status"], "Under Review")
        self.assertEqual(len(reviewed["review_history"]), 1)

        # 2. Bounded retry exhaustion raises sanitized RuntimeError
        counters_coll.find_one_and_update = lambda *a, **kw: (_ for _ in ()).throw(_TransientErr("Always conflict"))
        try:
            with self.assertRaises(RuntimeError) as ctx:
                self.repo.review_alert("ALT-LIVE-001", "approve", dmo, "Exhaust retries")
            self.assertIn("TransientErr", str(ctx.exception))
        finally:
            counters_coll.find_one_and_update = orig_find_upd
        self.assertEqual(self.repo.get_alert("ALT-LIVE-001")["alert_status"], "Under Review")

        # 3. set_user_status rollback if refresh_tokens.update_many fails
        rt_coll = self.repo.db["refresh_tokens"]
        orig_rt_update_many = rt_coll.update_many
        rt_coll.update_many = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("token revoke failed"))
        try:
            with self.assertRaises(RuntimeError):
                self.repo.set_user_status(resp["user_id"], "DISABLED", admin["user_id"])
        finally:
            rt_coll.update_many = orig_rt_update_many
        self.assertEqual(self.repo.get_user(resp["user_id"])["status"], "ACTIVE")

        # 4. create_incident rollback if incident_history.insert_one fails
        inc_hist_coll = self.repo.db["incident_history"]
        orig_inc_hist_insert = inc_hist_coll.insert_one
        inc_hist_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("history insert failed"))
        try:
            with self.assertRaises(RuntimeError):
                self.repo.create_incident("Flood", "Orphan Test", "Guntur", "Should roll back", "High", dmo)
        finally:
            inc_hist_coll.insert_one = orig_inc_hist_insert
        self.assertEqual(self.repo.db["incidents"].count_documents({}), 0)

        # 5. assign_incident rollback if incident_history.insert_one fails
        inc = self.repo.create_incident("Flood", "Assign Rollback", "Guntur", "Valid incident", "High", dmo)
        inc_hist_coll.insert_one = lambda *a, **kw: (_ for _ in ()).throw(PyMongoError("assign history failed"))
        try:
            with self.assertRaises(RuntimeError):
                self.repo.assign_incident(inc["incident_id"], "Fire", resp["user_id"], dmo, "Should roll back")
        finally:
            inc_hist_coll.insert_one = orig_inc_hist_insert
        inc_after = self.repo.get_incident_for_user(inc["incident_id"], dmo)
        self.assertIsNone(inc_after["assigned_department"])
        self.assertIsNone(inc_after["assigned_user_id"])
        self.assertEqual(len(inc_after["history"]), 1)

        # 6. Alert classification filters (HISTORICAL, STALE, OPERATIONAL)
        now = _now_ist_iso()
        self.repo.db["alerts"].insert_one(
            {
                "_id": "ALT-HIST-1", "alert_id": "ALT-HIST-1", "hazard_category": "Cyclone",
                "title": "Hist", "description": "Hist", "affected_location": "Puri",
                "severity": "High", "source": "Archive", "is_demo": 0, "is_expired": 0,
                "data_classification": "HISTORICAL", "created_at": now, "alert_status": "Resolved",
                "officer_review_status": "Approved", "operational_response_active": 0, "updated_at": now,
            }
        )
        self.repo.db["alerts"].insert_one(
            {
                "_id": "ALT-STALE-1", "alert_id": "ALT-STALE-1", "hazard_category": "Flood",
                "title": "Stale", "description": "Stale", "affected_location": "Patna",
                "severity": "Moderate", "source": "CWC", "is_demo": 0, "is_expired": 1,
                "data_classification": "STALE", "created_at": now, "alert_status": "Expired",
                "officer_review_status": "Pending Review", "operational_response_active": 0, "updated_at": now,
            }
        )
        self.assertEqual(len(self.repo.list_alerts(classification="HISTORICAL")), 1)
        self.assertEqual(len(self.repo.list_alerts(classification="STALE")), 1)
        self.assertEqual(len(self.repo.list_alerts(classification="OPERATIONAL")), 2)

    def test_9_admin_guard_serialization_and_concurrency(self) -> None:
        """Fake-based deterministic concurrency tests for admin_guard serialization."""
        # 1. Two concurrent bootstrap_admin attempts -> exactly 1 succeeds, 1 raises ConflictError
        barrier_boot = threading.Barrier(2)

        def _race_boot(idx: int):
            barrier_boot.wait(timeout=5)
            return self.repo.bootstrap_admin(
                f"Boot Admin {idx}", f"bootadmin{idx}", f"boot{idx}@kavach.in", "StrongPass123!"
            )

        boot_ok = 0
        boot_conflicts = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            for fut in [pool.submit(_race_boot, i) for i in range(2)]:
                try:
                    fut.result()
                    boot_ok += 1
                except ConflictError:
                    boot_conflicts += 1
        self.assertEqual(boot_ok, 1)
        self.assertEqual(boot_conflicts, 1)
        self.assertEqual(self.repo.db["users"].count_documents({"role": "ADMIN", "status": "ACTIVE"}), 1)

        # Verify admin_guard document was incremented inside counters
        guard = self.repo.db["counters"].find_one({"_id": "admin_guard"})
        self.assertIsNotNone(guard)
        seq_after_boot = guard["seq"]
        self.assertGreaterEqual(seq_after_boot, 1)

        # 2. Two active admins: concurrent demotion of Admin A and disabling of Admin B
        admin_a = self.repo.list_users(role="ADMIN", status="ACTIVE")[0]
        admin_b = self.repo.create_user(
            "Admin B", "adminb", "adminb@kavach.in", "StrongPass123!",
            role="ADMIN", allow_privileged=True,
        )

        barrier_adm = threading.Barrier(2)

        def _demote_a():
            barrier_adm.wait(timeout=5)
            return self.repo.update_user_role(
                admin_a["user_id"], "DISASTER_MANAGEMENT_OFFICER", admin_b["user_id"]
            )

        def _disable_b():
            barrier_adm.wait(timeout=5)
            return self.repo.set_user_status(admin_b["user_id"], "DISABLED", admin_a["user_id"])

        adm_ok = 0
        adm_conflicts = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            for fut in [pool.submit(_demote_a), pool.submit(_disable_b)]:
                try:
                    fut.result()
                    adm_ok += 1
                except ConflictError:
                    adm_conflicts += 1
        self.assertEqual(adm_ok, 1)
        self.assertEqual(adm_conflicts, 1)
        # Crucially, at least 1 active administrator is preserved
        self.assertEqual(self.repo.db["users"].count_documents({"role": "ADMIN", "status": "ACTIVE"}), 1)

        # Verify guard_seq incremented on committed admin mutation
        guard_after = self.repo.db["counters"].find_one({"_id": "admin_guard"})
        self.assertGreater(guard_after["seq"], seq_after_boot)

    def test_10_incident_id_collision_retry_and_unrelated_dup(self) -> None:
        """Fake-based tests for incident_id DuplicateKeyError retry, exhaustion, and rollback."""
        dmo = self.repo.create_user(
            "Coll DMO", "colldmo", "colldmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        inc_coll = self.repo.db["incidents"]
        orig_insert = inc_coll.insert_one

        # 1. Incident ID collision on first attempt -> aborts, retries at next_num, succeeds
        calls = {"n": 0}

        def _collide_once(doc, session=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise DuplicateKeyError(
                    "E11000 duplicate key error",
                    details={"keyPattern": {"_id": 1}, "keyValue": {"_id": doc["incident_id"]}},
                )
            return orig_insert(doc, session=session)

        inc_coll.insert_one = _collide_once
        try:
            created = self.repo.create_incident(
                "Flood", "Collision Retry Test", "Vijayawada", "Should succeed on retry", "High", dmo
            )
        finally:
            inc_coll.insert_one = orig_insert

        self.assertEqual(calls["n"], 2)
        self.assertTrue(created["incident_id"].endswith("-0002"))
        self.assertEqual(inc_coll.count_documents({}), 1)
        self.assertEqual(self.repo.db["incident_history"].count_documents({}), 1)

        # 2. Retry exhaustion (> _MAX_INCIDENT_ID_RETRIES) -> raises RuntimeError, no partial records
        exhaust_calls = {"n": 0}

        def _always_collide(doc, session=None):
            exhaust_calls["n"] += 1
            raise DuplicateKeyError(
                "E11000 duplicate key error",
                details={"keyPattern": {"incident_id": 1}, "keyValue": {"incident_id": doc["incident_id"]}},
            )

        inc_coll.insert_one = _always_collide
        try:
            with self.assertRaises(RuntimeError) as ctx:
                self.repo.create_incident(
                    "Flood", "Exhaustion Test", "Vijayawada", "Should exhaust retries", "High", dmo
                )
            self.assertIn("DuplicateKeyError", str(ctx.exception))
        finally:
            inc_coll.insert_one = orig_insert

        self.assertEqual(exhaust_calls["n"], 6)  # 1 initial + 5 retries
        self.assertEqual(inc_coll.count_documents({}), 1)
        self.assertEqual(self.repo.db["incident_history"].count_documents({}), 1)

        # 3. Unrelated DuplicateKeyError is NOT retried and rolls back cleanly
        unrelated_calls = {"n": 0}

        def _unrelated_dup(doc, session=None):
            unrelated_calls["n"] += 1
            raise DuplicateKeyError(
                "E11000 duplicate key error on unrelated field",
                details={"keyPattern": {"external_ref": 1}, "keyValue": {"external_ref": "EXT-1"}},
            )

        inc_coll.insert_one = _unrelated_dup
        try:
            with self.assertRaises(RuntimeError):
                self.repo.create_incident(
                    "Flood", "Unrelated Dup", "Vijayawada", "Must not retry", "High", dmo
                )
        finally:
            inc_coll.insert_one = orig_insert

        self.assertEqual(unrelated_calls["n"], 1)
        self.assertEqual(inc_coll.count_documents({}), 1)
        self.assertEqual(self.repo.db["incident_history"].count_documents({}), 1)

    def test_11_admin_guard_preseed_and_tightened_dup_fallback(self) -> None:
        """Tests for admin_guard pre-seeding in _ensure_indexes and tightened duplicate fallback."""
        # 1. Guard initialized to seq=0 when repo is created
        guard = self.repo.db["counters"].find_one({"_id": "admin_guard"})
        self.assertEqual(guard, {"_id": "admin_guard", "seq": 0})

        # 2. Repeated _ensure_indexes preserves existing seq and other counters
        self.repo.db["counters"].update_one({"_id": "admin_guard"}, {"$set": {"seq": 7}})
        self.repo.db["counters"].insert_one({"_id": "incident_history", "seq": 42})
        self.repo._ensure_indexes()
        self.assertEqual(self.repo.db["counters"].find_one({"_id": "admin_guard"})["seq"], 7)
        self.assertEqual(self.repo.db["counters"].find_one({"_id": "incident_history"})["seq"], 42)

        # 3. Concurrent _ensure_indexes + simulated DuplicateKeyError on simultaneous upsert
        fresh_client = _InMemoryMongoClient()
        barrier = threading.Barrier(2)

        def _init_repo():
            barrier.wait(timeout=5)
            return MongoOperationsRepository(db_name="kavach_preseed_conc", mongo_client=fresh_client)

        with ThreadPoolExecutor(max_workers=2) as pool:
            repos = [f.result() for f in [pool.submit(_init_repo), pool.submit(_init_repo)]]
        self.assertEqual(repos[0].db["counters"].find_one({"_id": "admin_guard"}), {"_id": "admin_guard", "seq": 0})

        counters_coll = self.repo.db["counters"]
        orig_update_one = counters_coll.update_one
        counters_coll.update_one = lambda *a, **kw: (_ for _ in ()).throw(DuplicateKeyError("race"))
        try:
            self.repo._ensure_indexes()  # Must swallow DuplicateKeyError cleanly
        finally:
            counters_coll.update_one = orig_update_one

        # 4. Guard acquisition increments seq from existing pre-seeded value
        self.repo.bootstrap_admin("Preseed Admin", "preseedadm", "preseed@kavach.in", "StrongPass123!")
        self.assertEqual(self.repo.db["counters"].find_one({"_id": "admin_guard"})["seq"], 8)

        # 5. Tightened _is_incident_id_duplicate fallback (no .details):
        #    (a) Generic "duplicate _id" without generated incident_id is NOT retried
        dmo = self.repo.create_user(
            "Fallback DMO", "fbdmo", "fbdmo@kavach.in", "StrongPass123!",
            role="DISASTER_MANAGEMENT_OFFICER", allow_privileged=True,
        )
        inc_coll = self.repo.db["incidents"]
        orig_insert = inc_coll.insert_one
        generic_calls = {"n": 0}

        def _generic_dup(doc, session=None):
            generic_calls["n"] += 1
            raise DuplicateKeyError("duplicate _id on some_other_collection")

        inc_coll.insert_one = _generic_dup
        try:
            with self.assertRaises(RuntimeError):
                self.repo.create_incident("Flood", "Generic Dup", "Guntur", "Must not retry", "High", dmo)
        finally:
            inc_coll.insert_one = orig_insert
        self.assertEqual(generic_calls["n"], 1)
        self.assertEqual(inc_coll.count_documents({}), 0)

        #    (b) Exact generated incident_id in fallback error text (no .details) IS retried
        exact_calls = {"n": 0}

        def _exact_id_dup(doc, session=None):
            exact_calls["n"] += 1
            if exact_calls["n"] == 1:
                raise DuplicateKeyError(f"E11000 duplicate key: {doc['incident_id']}")
            return orig_insert(doc, session=session)

        inc_coll.insert_one = _exact_id_dup
        try:
            created = self.repo.create_incident("Flood", "Exact ID Fallback", "Guntur", "Should retry", "High", dmo)
        finally:
            inc_coll.insert_one = orig_insert
        self.assertEqual(exact_calls["n"], 2)
        self.assertTrue(created["incident_id"].endswith("-0002"))
        self.assertEqual(inc_coll.count_documents({}), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
