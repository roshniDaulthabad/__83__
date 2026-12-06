"""Independent SQLite-lease-guarded background ingestion scheduler for AAROH."""

from __future__ import annotations

import atexit
from datetime import datetime, timedelta
import logging
import os
import sys
import threading
import time
from typing import Any, Callable
import uuid
from zoneinfo import ZoneInfo

try:
    from .ingestion.engine import IngestionEngine
except ImportError:
    from ingestion.engine import IngestionEngine

logger = logging.getLogger("aaroh.scheduler")
TIMEZONE = ZoneInfo("Asia/Kolkata")


def should_start_scheduler(app: Any) -> bool:
    """Prevent duplicate schedulers under Flask debug reloader, unit test runners, or disabled env flag."""
    raw_flag = os.getenv("AAROH_ENABLE_SCHEDULER", "true").strip().lower()
    if raw_flag in ("0", "false", "no", "off"):
        return False
    if os.getenv("PYTEST_CURRENT_TEST") or "pytest" in sys.modules:
        return False
    main_mod = sys.modules.get("__main__")
    main_file = str(getattr(main_mod, "__file__", "") or (sys.argv[0] if sys.argv else "")).lower()
    main_base = os.path.basename(main_file)
    if "unittest" in main_file or main_base.startswith("test_"):
        return False
    if getattr(app, "debug", False) and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return False
    return True


class IngestionScheduler:
    """Thread-safe periodic scheduler coordinated by a SQLite advisory lease lock."""

    LOCK_NAME = "aaroh_primary_ingestion_scheduler"

    def __init__(
        self,
        get_plat_repo: Callable[[], Any],
        engine_factory: Callable[[Any], IngestionEngine] | None = None,
        tick_seconds: float = 30.0,
        lease_seconds: int = 120,
        max_backoff_minutes: int = 60,
    ) -> None:
        self._get_plat_repo = get_plat_repo
        self._engine_factory = engine_factory or (lambda repo: IngestionEngine(repo))
        self.tick_seconds = max(0.05, float(tick_seconds))
        self.lease_seconds = max(5, int(lease_seconds))
        self.max_backoff_minutes = max(5, int(max_backoff_minutes))
        self.owner_id = f"SCH-{os.getpid()}-{uuid.uuid4().hex[:8]}"

        self._stop_event = threading.Event()
        self._run_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._running = False
        self._last_tick_at: str | None = None
        self._last_error: str | None = None

    def start(self) -> bool:
        """Start daemon scheduler thread idempotently; returns False if already running."""
        with self._run_lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._loop,
                name="aaroh-ingestion-scheduler",
                daemon=True,
            )
            self._thread.start()
            atexit.register(self.stop)
            logger.info("Background IngestionScheduler started (owner=%s)", self.owner_id)
            return True

    def stop(self, timeout: float = 5.0) -> None:
        """Signal graceful shutdown, wait briefly, and release SQLite scheduler lease."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=timeout)
        self._running = False
        try:
            repo = self._get_plat_repo()
            if hasattr(repo, "release_scheduler_lock"):
                repo.release_scheduler_lock(self.LOCK_NAME, self.owner_id)
        except Exception:
            pass

    def _loop(self) -> None:
        # Initial slight stagger to avoid racing app startup migrations
        if self._stop_event.wait(min(1.0, self.tick_seconds)):
            return
        while not self._stop_event.is_set():
            try:
                self.run_due_sources_once()
            except Exception as exc:
                self._last_error = str(exc)
                logger.exception("Scheduler tick error: %s", exc)
            if self._stop_event.wait(self.tick_seconds):
                break

    def run_due_sources_once(self, force_all: bool = False) -> dict[str, Any]:
        """Acquire single-worker SQLite lease and execute any enabled sources whose schedule is due."""
        repo = self._get_plat_repo()
        acquired = repo.acquire_scheduler_lock(
            self.LOCK_NAME,
            self.owner_id,
            lease_seconds=self.lease_seconds,
        )
        now_dt = datetime.now(TIMEZONE)
        now_iso = now_dt.isoformat(timespec="seconds")
        self._last_tick_at = now_iso

        if not acquired:
            return {
                "lease_acquired": False,
                "owner_id": self.owner_id,
                "checked_at": now_iso,
                "executed_sources": [],
            }

        sources = repo.list_sources()
        due_ids: list[str] = []
        for src in sources:
            if not bool(src.get("enabled", 1)):
                continue
            next_run_raw = src.get("next_run_at")
            if force_all or not next_run_raw:
                due_ids.append(src["source_id"])
                continue
            try:
                next_dt = datetime.fromisoformat(next_run_raw)
                if next_dt.tzinfo is None:
                    next_dt = next_dt.replace(tzinfo=TIMEZONE)
                if now_dt >= next_dt:
                    due_ids.append(src["source_id"])
            except ValueError:
                due_ids.append(src["source_id"])

        executed: list[dict[str, Any]] = []
        engine = self._engine_factory(repo)
        src_by_id = {s["source_id"]: s for s in sources}

        for sid in due_ids:
            if self._stop_event.is_set():
                break
            src = src_by_id.get(sid, {})
            base_interval = max(1, int(src.get("retrieval_frequency_minutes") or 30))
            retries = int(src.get("retry_count") or 0)
            runs = engine.run(source_id=sid, trigger_mode="SCHEDULER", only_enabled=True)
            for run in runs:
                executed.append(run)
                if run.get("status") == "FAILED":
                    next_retries = min(retries + 1, 6)
                    backoff_min = min(self.max_backoff_minutes, max(1, (2 ** (next_retries - 1)) * 2))
                    next_dt = datetime.now(TIMEZONE) + timedelta(minutes=backoff_min)
                    repo.update_source_schedule_state(
                        sid,
                        retry_count=next_retries,
                        next_run_at=next_dt.isoformat(timespec="seconds"),
                    )
                else:
                    next_dt = datetime.now(TIMEZONE) + timedelta(minutes=base_interval)
                    repo.update_source_schedule_state(
                        sid,
                        retry_count=0,
                        next_run_at=next_dt.isoformat(timespec="seconds"),
                    )

        if not due_ids:
            repo.refresh_staleness_and_expiry()

        return {
            "lease_acquired": True,
            "owner_id": self.owner_id,
            "checked_at": now_iso,
            "executed_sources": executed,
        }

    def get_status(self) -> dict[str, Any]:
        repo = self._get_plat_repo()
        lock_row = repo.get_scheduler_lock(self.LOCK_NAME) if hasattr(repo, "get_scheduler_lock") else None
        return {
            "running": self._running and bool(self._thread and self._thread.is_alive()),
            "owner_id": self.owner_id,
            "tick_seconds": self.tick_seconds,
            "lease_seconds": self.lease_seconds,
            "last_tick_at": self._last_tick_at,
            "last_error": self._last_error,
            "active_lease": lock_row,
        }
