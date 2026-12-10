"""Work that runs off the GUI thread: reading a repository's documents and
the document map's suspect scans.

A `Job` runs a function on a daemon thread and reports back through Qt
signals, which arrive on the GUI thread (connect them to methods of a
QObject that lives there). The function gets a `report(done, total)` to call
as it goes; once the job is cancelled, `report` raises `Cancelled` and stops
it, and the job sends nothing more. Daemon threads, not the global thread
pool, so that quitting the GUI never waits for a scan: the pool is waited
for at exit, for PDF export (`app.main`).
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal


class Cancelled(Exception):
    """Raised by `Job.report` once the job is cancelled."""


class _Signals(QObject):
    progress = Signal(object, int, int)  # job, done, total
    finished = Signal(object, object)  # job, result
    failed = Signal(object, object)  # job, exception


class Job:
    """`fn(report)` on a thread of its own. `data` carries whatever the
    receiver needs to recognise the job by."""

    def __init__(self, fn: Callable[[Callable[[int, int], None]], Any], data: Any = None) -> None:
        self._fn = fn
        self.data = data
        self.signals = _Signals()
        self._cancelled = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        """Send nothing more; the function stops at its next `report`."""
        self._cancelled.set()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="mellon-job", daemon=True)
        self._thread.start()

    def wait(self, timeout: float | None = None) -> bool:
        """For tests: whether the thread ended within `timeout` seconds."""
        if self._thread is None:
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def report(self, done: int, total: int) -> None:
        if self.cancelled:
            raise Cancelled
        self._emit("progress", self, done, total)

    def _run(self) -> None:
        try:
            result = self._fn(self.report)
        except Cancelled:
            return
        except BaseException as e:  # noqa: BLE001 - handed to the GUI thread
            if not self.cancelled:
                self._emit("failed", self, e)
            return
        if not self.cancelled:
            self._emit("finished", self, result)

    def _emit(self, name: str, *args: object) -> None:
        # The receiver may be gone (its window closed) by now.
        try:
            getattr(self.signals, name).emit(*args)
        except RuntimeError:
            pass
