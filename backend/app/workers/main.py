"""Worker process: claims jobs, renews leases, runs the scheduler. Start with `python -m app.workers.main`."""
from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid
from datetime import timedelta

from ..core.config import get_settings
from ..core.logging import correlation_id, log, setup_logging
from ..db.base import SessionLocal, utcnow
from ..services import budgets, jobs, registry, reminders, schedules

stop = threading.Event()


def run_one(worker: str) -> bool:
    """Claim and run a single job. Returns False when the queue is empty."""
    job = jobs.claim(worker)
    if job is None:
        return False
    correlation_id.set(f"job-{str(job.id)[:8]}")
    done = threading.Event()

    def keep_lease() -> None:
        while not done.wait(get_settings().worker_lease_seconds / 3):
            try:
                if not jobs.renew(job.id, worker):
                    return
            except Exception as exc:  # the database may be briefly unavailable; the lease then expires safely
                log("worker", logging.WARNING, "Lease renewal failed", error=repr(exc))

    threading.Thread(target=keep_lease, daemon=True).start()
    ctx = jobs.JobContext(job.id, job.organization_id, job.payload, job.requested_by, job.attempts)
    error, result = None, None
    started = time.monotonic()
    try:
        registry.authorize(job)
        result = jobs.HANDLERS[job.type](ctx)
    except Exception as exc:
        error = exc
        log("worker", logging.WARNING, "Job failed", type=job.type, code=getattr(exc, "code", type(exc).__name__), error=str(exc)[:300])
    finally:
        done.set()
    state = jobs.finish(job.id, worker, result=result, error=error)
    log("worker", logging.INFO, "Job finished", type=job.type, state=state, ms=int((time.monotonic() - started) * 1000))
    return True


def drain(worker: str = "inline", limit: int = 1000) -> int:
    """Run queued jobs until none is due. Used by tests and the demo seed."""
    n = 0
    while n < limit and run_one(worker):
        n += 1
    return n


def maintenance() -> None:
    jobs.recover_expired()
    schedules.tick()
    reminders.run()
    with SessionLocal() as db:
        budgets.release_stale(db, utcnow() - timedelta(minutes=30))
        db.commit()


def main() -> None:
    s = get_settings()
    setup_logging(s.log_level)
    worker = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    def beat() -> None:
        """Heartbeat and maintenance run beside the job loop, so a long job does not stop the scheduler."""
        while not stop.is_set():
            try:
                jobs.heartbeat(worker)
                maintenance()
            except Exception as exc:
                log("scheduler", logging.ERROR, "Maintenance failed", error=repr(exc))
            stop.wait(s.scheduler_tick_seconds)

    threading.Thread(target=beat, daemon=True).start()
    log("worker", logging.INFO, "Worker started", mode=s.app_mode, worker=worker)
    while not stop.is_set():
        try:
            busy = run_one(worker)
        except Exception as exc:
            log("worker", logging.ERROR, "Queue unavailable", error=repr(exc))
            busy = False
            stop.wait(5)
        if not busy:
            stop.wait(s.worker_poll_seconds)
    log("worker", logging.INFO, "Worker stopped")


if __name__ == "__main__":
    main()
