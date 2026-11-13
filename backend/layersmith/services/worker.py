"""The background queue behind builds, scans and model downloads."""

from __future__ import annotations

import queue
import threading
from typing import Callable


class JobQueue:
    """Runs queued ids one at a time, in order, on a daemon thread started on demand.

    A job that raises is reported through `fail` and never stops the thread. The
    thread is started under a lock, so two requests enqueueing at once cannot
    start a second worker and run two jobs side by side."""

    def __init__(self, name: str, run: Callable[[str], None], fail: Callable[[str, Exception], None]):
        self.name = name
        self._run = run
        self._fail = fail
        self._queue: queue.Queue[str] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def put(self, job_id: str) -> None:
        self._queue.put(job_id)
        self.start()

    def start(self) -> None:
        with self._lock:
            if not self.alive():
                self._thread = threading.Thread(target=self._loop, name=self.name, daemon=True)
                self._thread.start()

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def join(self) -> None:
        """Wait until every queued job has run; for tests."""
        self._queue.join()

    def _loop(self) -> None:
        while True:
            job_id = self._queue.get()
            try:
                self._run(job_id)
            except Exception as exc:  # one job must never take the worker down
                self._fail(job_id, exc)
            finally:
                self._queue.task_done()
