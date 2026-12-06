"""Standalone single-process background ingestion worker for production multi-worker web deployments."""

from __future__ import annotations

import logging
import os
import signal
import sys
import time

try:
    from .operations_repository import SQLiteOperationsRepository
    from .platform_repository import PlatformRepository
    from .scheduler import IngestionScheduler
except ImportError:
    from operations_repository import SQLiteOperationsRepository
    from platform_repository import PlatformRepository
    from scheduler import IngestionScheduler

logging.basicConfig(
    level=os.getenv("AAROH_LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


def main() -> int:
    ops = SQLiteOperationsRepository()
    plat = PlatformRepository(ops)
    tick_s = float(os.getenv("AAROH_SCHEDULER_TICK_SECONDS", "30"))
    scheduler = IngestionScheduler(lambda: plat, tick_seconds=tick_s)

    def _shutdown(_signum, _frame):
        scheduler.stop(timeout=5.0)
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    scheduler.start()
    while True:
        time.sleep(1.0)


if __name__ == "__main__":
    raise SystemExit(main())
