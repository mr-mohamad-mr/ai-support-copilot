"""Unit tests for the in-memory sliding-window rate limiter (fake clock)."""

from __future__ import annotations

import pytest

from app.ratelimit import RateLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def limiter(clock, monkeypatch) -> RateLimiter:
    monkeypatch.delenv("COPILOT_UNITTEST_RATE", raising=False)
    return RateLimiter("unittest", "3/60", clock=clock)


def test_allows_up_to_limit_then_returns_wait(limiter, clock):
    assert [limiter.hit("k") for _ in range(3)] == [0, 0, 0]
    clock.advance(10)
    # The oldest hit was 10s ago in a 60s window: 50s to wait.
    assert limiter.hit("k") == 50


def test_rejected_hit_is_not_recorded(limiter, clock):
    for _ in range(3):
        limiter.hit("k")
    for _ in range(5):
        assert limiter.hit("k") > 0
    clock.advance(60)
    # Only the three real hits had to age out; repeated rejections added nothing.
    assert limiter.hit("k") == 0
    assert limiter.hit("k") == 0
    assert limiter.hit("k") == 0
    assert limiter.hit("k") > 0


def test_window_slides(limiter, clock):
    limiter.hit("k")  # t=0
    clock.advance(30)
    limiter.hit("k")  # t=30
    limiter.hit("k")  # t=30
    assert limiter.hit("k") == 30  # first hit leaves the window at t=60
    clock.advance(30)  # t=60: the t=0 hit is gone, one slot is free
    assert limiter.hit("k") == 0
    assert limiter.hit("k") == 30


def test_keys_are_independent(limiter):
    for _ in range(3):
        limiter.hit("a")
    assert limiter.hit("a") > 0
    assert limiter.hit("b") == 0


def test_retry_after_does_not_record_a_hit(limiter, clock):
    assert limiter.retry_after("k") == 0
    for _ in range(10):
        assert limiter.retry_after("k") == 0
    # None of the checks consumed quota.
    assert [limiter.hit("k") for _ in range(3)] == [0, 0, 0]
    clock.advance(1)
    assert limiter.retry_after("k") == 59


def test_wait_is_at_least_one_second(limiter, clock):
    for _ in range(3):
        limiter.hit("k")
    clock.advance(59.9)
    assert limiter.hit("k") == 1
    assert limiter.retry_after("k") == 1


def test_reset_one_key_and_all(limiter):
    for key in ("a", "b"):
        for _ in range(3):
            limiter.hit(key)
    limiter.reset("a")
    assert limiter.hit("a") == 0
    assert limiter.hit("b") > 0
    limiter.reset()
    assert limiter.hit("b") == 0


def test_zero_count_disables_the_limiter(clock, monkeypatch):
    monkeypatch.setenv("COPILOT_UNITTEST_RATE", "0/60")
    limiter = RateLimiter("unittest", "3/60", clock=clock)
    assert all(limiter.hit("k") == 0 for _ in range(100))
    assert limiter.retry_after("k") == 0


def test_limit_is_reread_from_the_environment_on_every_check(clock, monkeypatch):
    monkeypatch.delenv("COPILOT_UNITTEST_RATE", raising=False)
    limiter = RateLimiter("unittest", "1/60", clock=clock)
    assert limiter.hit("k") == 0
    assert limiter.hit("k") > 0
    monkeypatch.setenv("COPILOT_UNITTEST_RATE", "2/60")
    assert limiter.hit("k") == 0
    assert limiter.hit("k") > 0


def test_invalid_rate_setting_raises(clock, monkeypatch):
    monkeypatch.setenv("COPILOT_UNITTEST_RATE", "banana")
    limiter = RateLimiter("unittest", "3/60", clock=clock)
    with pytest.raises(RuntimeError, match="COPILOT_UNITTEST_RATE"):
        limiter.hit("k")


def test_empty_keys_are_pruned_when_the_table_grows_large(limiter, clock):
    for i in range(50_001):
        limiter.hit(f"spray-{i}")
    clock.advance(61)  # every earlier hit is now outside the window
    limiter.hit("trigger")  # the next hit sweeps keys whose hits all expired
    assert len(limiter._hits) == 1  # only "trigger" is left


def test_retry_after_does_not_allocate_state_for_unseen_keys(limiter, clock):
    for i in range(1000):
        assert limiter.retry_after(f"probe-{i}") == 0
    assert limiter._hits == {}


def test_retry_after_drops_keys_whose_hits_all_expired(limiter, clock):
    limiter.hit("k")
    clock.advance(61)
    assert limiter.retry_after("k") == 0
    assert "k" not in limiter._hits
