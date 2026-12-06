from __future__ import annotations

import queue
import threading
from collections.abc import Sequence

from hotel_booking.notifications import Confirmation, NotificationCounts, NotificationSender


class EmailNotificationSender:
    """Simulated email sender. send_seconds makes the external dependency slow on demand."""

    def __init__(self, send_seconds: float = 0) -> None:
        if send_seconds < 0:
            raise ValueError("send_seconds cannot be negative")
        self.sent = 0
        self._send_seconds = send_seconds
        self._lock = threading.Lock()

    def send_confirmation(self, confirmation: Confirmation) -> None:
        if self._send_seconds:
            threading.Event().wait(self._send_seconds)
        with self._lock:
            self.sent += 1


class AfterCommitNotificationSender:
    """Stage confirmations until the surrounding reservation transaction commits.

    The wrapper preserves the NotificationSender contract inside BookingService, while the
    composition root calls commit() only after PostgreSQL commits. A rolled-back booking therefore
    cannot leak a confirmation into the background queue.
    """

    def __init__(self, sender: NotificationSender) -> None:
        self._sender = sender
        self._pending: list[Confirmation] = []

    def send_confirmation(self, confirmation: Confirmation) -> None:
        self._pending.append(confirmation)

    def commit(self) -> None:
        pending, self._pending = self._pending, []
        for confirmation in pending:
            self._sender.send_confirmation(confirmation)

    def discard(self) -> None:
        self._pending.clear()


class SmsNotificationSender:
    """Simulated SMS sender with the same public contract."""

    def __init__(self) -> None:
        self.sent = 0

    def send_confirmation(self, confirmation: Confirmation) -> None:
        self.sent += 1


class QueuedNotificationSender:
    """Bounded, non-blocking hand-off to background notification workers.

    A full queue refuses only the notification, never the already-committed booking.
    The counters are process-local; a hard process death loses queued work (P17's
    transactional outbox is the durable solution).
    """

    def __init__(
        self,
        sender: NotificationSender,
        capacity: int = 10,
        workers: int = 1,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        if workers < 1:
            raise ValueError("workers must be at least 1")
        self._sender = sender
        self._queue: queue.Queue[Confirmation] = queue.Queue(maxsize=capacity)
        self._lock = threading.Lock()
        self._accepted = 0
        self._rejected = 0
        self._completed = 0
        self._stopping = threading.Event()
        self._closed = False
        self._workers: Sequence[threading.Thread] = tuple(
            threading.Thread(
                target=self._work,
                name=f"notification-worker-{index + 1}",
                daemon=True,
            )
            for index in range(workers)
        )
        for worker in self._workers:
            worker.start()

    def send_confirmation(self, confirmation: Confirmation) -> None:
        """Offer once; this method never waits for queue capacity or email delivery."""
        with self._lock:
            if self._closed:
                self._rejected += 1
                return
            try:
                self._queue.put_nowait(confirmation)
            except queue.Full:
                self._rejected += 1
            else:
                self._accepted += 1

    def counts(self) -> NotificationCounts:
        with self._lock:
            return NotificationCounts(
                accepted=self._accepted,
                rejected=self._rejected,
                completed=self._completed,
                queued=self._queue.qsize(),
            )

    def close(self, drain: bool = True) -> None:
        """Stop workers; drain=True waits for every accepted queued item to finish."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        if drain:
            self._queue.join()
        self._stopping.set()
        for worker in self._workers:
            worker.join(timeout=5)

    def _work(self) -> None:
        while not self._stopping.is_set():
            try:
                confirmation = self._queue.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                self._sender.send_confirmation(confirmation)
            except Exception:
                # Deliberately do not mark failed delivery as completed. The difference
                # between accepted and completed+queued exposes lost work in the counters.
                pass
            else:
                with self._lock:
                    self._completed += 1
            finally:
                self._queue.task_done()


class OutboxNotificationSender:
    """Writes a confirmation into the caller's hotel transaction."""
    def __init__(self, session) -> None:
        from hotel_booking.notifications.outbox import PostgresOutbox
        self._outbox = PostgresOutbox(session)

    def send_confirmation(self, confirmation: Confirmation) -> None:
        self._outbox.enqueue(confirmation)
