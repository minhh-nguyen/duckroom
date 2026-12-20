import threading

import pytest

from duckroom.cache import Cached


def test_threads_build_one_value_for_the_same_key() -> None:
    cache: Cached[str, int] = Cached()
    gate = threading.Barrier(2)
    builds = 0
    build_lock = threading.Lock()
    results: list[int] = []

    def build() -> int:
        nonlocal builds
        with build_lock:
            builds += 1
        return builds

    def worker() -> None:
        _ = gate.wait()
        results.append(cache.get("key", 0, build))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        _ = thread.start()
    for thread in threads:
        _ = thread.join()
    assert results == [1, 1]
    assert builds == 1


def test_a_failed_build_is_not_cached() -> None:
    cache: Cached[str, int] = Cached()
    attempts = 0

    def build() -> int:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("boom")
        return 7

    with pytest.raises(RuntimeError, match="boom"):
        _ = cache.get("key", 0, build)
    assert cache.get("key", 0, build) == 7


def test_a_new_version_builds_again() -> None:
    cache: Cached[str, str] = Cached()

    assert cache.get("key", 1, lambda: "old") == "old"
    assert cache.get("key", 2, lambda: "new") == "new"
    assert cache.get("key", 2, lambda: "unused") == "new"


def test_a_new_version_builds_again() -> None:
    cache: Cached[str, str] = Cached()

    assert cache.get("key", 1, lambda: "old") == "old"
    assert cache.get("key", 2, lambda: "new") == "new"
    assert cache.get("key", 2, lambda: "unused") == "new"


def test_a_new_version_builds_again() -> None:
    cache: Cached[str, str] = Cached()

    assert cache.get("key", 1, lambda: "old") == "old"
    assert cache.get("key", 2, lambda: "new") == "new"
    assert cache.get("key", 2, lambda: "unused") == "new"


def test_a_new_version_builds_again() -> None:
    cache: Cached[str, str] = Cached()

    assert cache.get("key", 1, lambda: "old") == "old"
    assert cache.get("key", 2, lambda: "new") == "new"
    assert cache.get("key", 2, lambda: "unused") == "new"


def test_a_new_version_builds_again() -> None:
    cache: Cached[str, str] = Cached()

    assert cache.get("key", 1, lambda: "old") == "old"
    assert cache.get("key", 2, lambda: "new") == "new"
    assert cache.get("key", 2, lambda: "unused") == "new"
