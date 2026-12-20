"""Values kept per key for the life of the process, built again when their version changes."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Hashable
from typing import Generic, TypeVar

K = TypeVar("K")
V = TypeVar("V")


def norm_path(path: str | os.PathLike[str]) -> str:
    """Return the absolute path or pattern, with ~ expanded, as a cache key."""
    return os.path.abspath(os.path.expanduser(os.fspath(path)))


def file_stamp(path: str) -> tuple[int, int]:
    """Return the size and modification time of a file, to notice that it changed."""
    status = os.stat(path)
    return status.st_size, status.st_mtime_ns


class Cached(Generic[K, V]):
    """One value per key; callers reuse it as long as its version stays the same."""

    def __init__(self) -> None:
        self.values: dict[K, tuple[Hashable, V]] = {}
        self.locks: dict[K, threading.Lock] = {}
        self.lock: threading.Lock = threading.Lock()

    def get(self, key: K, version: Hashable, build: Callable[[], V]) -> V:
        """Return the value for key, calling build() if none has this version.

        A new version replaces the old value, so only one value per key is kept.
        """
        with self.lock:
            lock = self.locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self.locks[key] = lock
        with lock:
            entry = self.values.get(key)
            if entry is None or entry[0] != version:
                entry = (version, build())
                self.values[key] = entry
            return entry[1]
