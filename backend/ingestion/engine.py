"""Orchestrates multi-hazard ingestion with retries, exponential backoff, timing, and persistence."""

from __future__ import annotations

from datetime import datetime
import time
from typing import Any, Callable
import uuid
from zoneinfo import ZoneInfo

from .adapters import build_default_adapters
from .models import AdapterResult

TIMEZONE = ZoneInfo("Asia/Kolkata")


def _now_ist_iso() -> str:
    return datetime.now(TIMEZONE).isoformat(timespec="seconds")


class IngestionEngine:
    """Runs source adapters safely with per-source retry/backoff and persists normalized events."""

    def __init__(
        self,
        repo: Any,
        adapters: list[Any] | None = None,
        max_retries: int = 2,
        backoff_base_seconds: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.repo = repo
        self.adapters = adapters if adapters is not None else build_default_adapters()
        self.max_retries = max(0, int(max_retries))
        self.backoff_base_seconds = max(0.0, float(backoff_base_seconds))
        self.sleep_fn = sleep_fn

    def _run_adapter_with_retry(
        self,
        adapter: Any,
        regions: list[dict[str, Any]],
    ) -> tuple[AdapterResult, int, int]:
        """Run a single adapter cleanly with bounded exponential backoff on transient failures."""
        t0 = time.monotonic()
        attempts = 0
        last_result: AdapterResult | None = None

        for attempt in range(self.max_retries + 1):
            attempts = attempt + 1
            try:
                result: AdapterResult = adapter.fetch_events(regions)
            except Exception as exc:
                result = AdapterResult(
                    source_id=adapter.source_id,
                    status="FAILED",
                    events=[],
                    error_message=f"Adapter exception: {exc}",
                )
            last_result = result
            if result.status != "FAILED":
                break
            if attempt < self.max_retries and self.backoff_base_seconds > 0:
                delay = min(16.0, self.backoff_base_seconds * (2 ** attempt))
                self.sleep_fn(delay)

        duration_ms = int((time.monotonic() - t0) * 1000)
        assert last_result is not None
        return last_result, attempts, duration_ms

    def run(
        self,
        source_id: str | None = None,
        trigger_mode: str = "MANUAL",
        only_enabled: bool = False,
    ) -> list[dict[str, Any]]:
        regions = self.repo.list_regions()
        enabled_map: dict[str, bool] = {}
        try:
            enabled_map = {
                s["source_id"]: bool(s.get("enabled", 1))
                for s in self.repo.list_sources()
            }
        except Exception:
            enabled_map = {}

        selected = []
        for a in self.adapters:
            if source_id is not None and a.source_id != source_id:
                continue
            if only_enabled and not enabled_map.get(a.source_id, True):
                continue
            selected.append(a)

        summaries: list[dict[str, Any]] = []
        for adapter in selected:
            if hasattr(adapter, "bind_repository"):
                adapter.bind_repository(self.repo)
            started_at = _now_ist_iso()
            run_id = f"RUN-{uuid.uuid4().hex[:10].upper()}"
            result, attempts, duration_ms = self._run_adapter_with_retry(adapter, regions)

            counts = self.repo.persist_ingestion_result(
                run_id=run_id,
                started_at=started_at,
                finished_at=_now_ist_iso(),
                result=result,
                attempts=attempts,
                duration_ms=duration_ms,
                trigger_mode=trigger_mode,
            )
            fetched_total = (
                len(result.events)
                + len(getattr(result, "observations", None) or [])
                + len(getattr(result, "weather_observations", None) or [])
            )
            summaries.append({
                "run_id": run_id,
                "source_id": adapter.source_id,
                "status": result.status,
                "fetched": fetched_total,
                "attempts": attempts,
                "duration_ms": duration_ms,
                **counts,
                "error_message": result.error_message,
            })

        self.repo.refresh_staleness_and_expiry()
        return summaries
