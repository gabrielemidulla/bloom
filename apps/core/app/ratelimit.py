"""Slows down password guessing."""

import collections
import threading
import time


class FailureLimiter:
    """Refuses a key that failed too often recently, e.g. an email or IP."""

    def __init__(self, max_failures: int, window_seconds: float) -> None:
        """Creates a limiter.

        Args:
            max_failures: Failures allowed within the window.
            window_seconds: How long a failure counts.
        """
        self._max_failures = max_failures
        self._window = window_seconds
        self._failures: dict[str, collections.deque[float]] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int:
        """Returns in how many seconds the key may try again; 0 for now."""
        now = time.monotonic()
        with self._lock:
            failures = self._failures.get(key)
            if not failures:
                return 0
            while failures and failures[0] <= now - self._window:
                failures.popleft()
            if not failures:
                del self._failures[key]
            if len(failures) < self._max_failures:
                return 0
            return int(failures[0] + self._window - now) + 1

    def fail(self, key: str) -> None:
        """Records a failure of the key."""
        with self._lock:
            self._failures.setdefault(key, collections.deque()).append(
                time.monotonic()
            )

    def clear(self, key: str) -> None:
        """Forgets the failures of the key, e.g. after a success."""
        with self._lock:
            self._failures.pop(key, None)
