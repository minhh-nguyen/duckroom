"""Values kept per key for the life of the process, built once across threads."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Generic, TypeVar

K = TypeVar("K")
V = TypeVar("V")


def norm_path(path: str | os.PathLike[str]) -> str:
    """Return the absolute path or pattern, with ~ expanded, as a cache key."""
    return os.path.abspath(os.path.expanduser(os.fspath(path)))


class Cached(Generic[K, V]):
    """One value per key; the first caller builds it and later callers reuse it."""

    def __init__(self) -> None:
        self.values: dict[K, V] = {}
        self.locks: dict[K, threading.Lock] = {}
        self.lock: threading.Lock = threading.Lock()

    def get(self, key: K, build: Callable[[], V]) -> V:
        """Return the value for key, calling build() if it is not cached yet."""
        with self.lock:
            lock = self.locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self.locks[key] = lock
        with lock:
            if key not in self.values:
                self.values[key] = build()
            return self.values[key]
