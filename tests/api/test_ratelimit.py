import pytest

from conveyor.api.security.ratelimit import Limiter


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_bucket_allows_rate() -> None:
    clock = Clock()
    limiter = Limiter(now=clock)

    assert [limiter.take("key", 60) for _ in range(60)] == [0.0] * 60
    assert limiter.take("key", 60) == pytest.approx(1.0)
    clock.now += 1
    assert limiter.take("key", 60) == 0.0


def test_retry_after_does_not_consume() -> None:
    limiter = Limiter(now=Clock())

    assert [limiter.retry_after("key", 1) for _ in range(100)] == [0.0] * 100
    assert limiter.take("key", 1) == 0.0
    assert limiter.retry_after("key", 1) == pytest.approx(60.0)


def test_eviction() -> None:
    clock = Clock()
    limiter = Limiter(now=clock, max_entries=10)
    limiter.take("busy", 1)

    for i in range(100):
        limiter.take(f"key-{i}", 600)
        clock.now += 0.5

    assert len(limiter) <= 10
    assert limiter.retry_after("busy", 1) > 0
