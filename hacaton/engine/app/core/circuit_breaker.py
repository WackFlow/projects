"""Ограниченные circuit breakers для внешних зависимостей."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

DEFAULT_FAILURE_THRESHOLD = 5
DEFAULT_RECOVERY_TIMEOUT_SECONDS = 30.0
DEFAULT_HALF_OPEN_MAX_CALLS = 1
DEFAULT_MAX_BREAKERS = 64


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True, slots=True)
class CircuitSnapshot:
    name: str
    state: CircuitState
    failures: int
    failure_threshold: int
    retry_after_seconds: float


class CircuitBreaker:
    """Трёхсостояниевый breaker с одним пробным вызовом в half-open.

    Счётчики ограничены порогами, поэтому размер состояния каждого breaker
    постоянный и не растёт с числом ошибок.
    """

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        recovery_timeout: float = DEFAULT_RECOVERY_TIMEOUT_SECONDS,
        half_open_max_calls: int = DEFAULT_HALF_OPEN_MAX_CALLS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.name = name
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_timeout = max(0.0, float(recovery_timeout))
        self.half_open_max_calls = max(1, int(half_open_max_calls))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._opened_at: float | None = None
        self._half_open_in_flight = 0

    @property
    def state(self) -> CircuitState:
        with self._lock:
            self._transition_if_ready_locked()
            return self._state

    @property
    def failures(self) -> int:
        with self._lock:
            return self._failures

    @property
    def is_open(self) -> bool:
        with self._lock:
            self._transition_if_ready_locked()
            return self._state is CircuitState.OPEN

    def retry_after_seconds(self) -> float:
        with self._lock:
            self._transition_if_ready_locked()
            if self._state is not CircuitState.OPEN or self._opened_at is None:
                return 0.0
            return max(0.0, self.recovery_timeout - (self._clock() - self._opened_at))

    def allow_request(self) -> bool:
        """Разрешить вызов: closed — всегда, open — после паузы, half-open — один пробный."""
        with self._lock:
            self._transition_if_ready_locked()
            if self._state is CircuitState.CLOSED:
                return True
            if self._state is CircuitState.OPEN:
                return False
            if self._half_open_in_flight >= self.half_open_max_calls:
                return False
            self._half_open_in_flight = min(self.half_open_max_calls, self._half_open_in_flight + 1)
            return True

    def record_success(self) -> None:
        with self._lock:
            if self._state is CircuitState.OPEN:
                return
            self._state = CircuitState.CLOSED
            self._failures = 0
            self._opened_at = None
            self._half_open_in_flight = 0

    def record_failure(self) -> CircuitState:
        with self._lock:
            now = self._clock()
            if self._state is CircuitState.OPEN:
                return self._state
            self._failures = min(self.failure_threshold, self._failures + 1)
            if self._state is CircuitState.HALF_OPEN:
                self._state = CircuitState.OPEN
                self._opened_at = now
                self._half_open_in_flight = 0
            elif self._failures >= self.failure_threshold:
                self._state = CircuitState.OPEN
                self._opened_at = now
            return self._state

    def reset(self) -> None:
        with self._lock:
            self._state = CircuitState.CLOSED
            self._failures = 0
            self._opened_at = None
            self._half_open_in_flight = 0

    def snapshot(self) -> CircuitSnapshot:
        return CircuitSnapshot(
            name=self.name,
            state=self.state,
            failures=min(self.failure_threshold, self.failures),
            failure_threshold=self.failure_threshold,
            retry_after_seconds=self.retry_after_seconds(),
        )

    def _transition_if_ready_locked(self) -> None:
        if self._state is not CircuitState.OPEN or self._opened_at is None:
            return
        if self._clock() - self._opened_at >= self.recovery_timeout:
            self._state = CircuitState.HALF_OPEN
            self._half_open_in_flight = 0


class CircuitBreakerRegistry:
    """LRU-реестр breaker'ов с жёстким верхним пределом размера."""

    def __init__(self, max_size: int = DEFAULT_MAX_BREAKERS) -> None:
        self.max_size = max(1, int(max_size))
        self._lock = threading.Lock()
        self._breakers: OrderedDict[str, CircuitBreaker] = OrderedDict()

    def get(
        self,
        name: str,
        *,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        recovery_timeout: float = DEFAULT_RECOVERY_TIMEOUT_SECONDS,
        half_open_max_calls: int = DEFAULT_HALF_OPEN_MAX_CALLS,
    ) -> CircuitBreaker:
        with self._lock:
            existing = self._breakers.get(name)
            if existing is not None:
                self._breakers.move_to_end(name)
                return existing
            while len(self._breakers) >= self.max_size:
                self._breakers.popitem(last=False)
            breaker = CircuitBreaker(
                name,
                failure_threshold=failure_threshold,
                recovery_timeout=recovery_timeout,
                half_open_max_calls=half_open_max_calls,
            )
            self._breakers[name] = breaker
            return breaker

    def reset(self, name: str | None = None) -> None:
        with self._lock:
            if name is None:
                for breaker in self._breakers.values():
                    breaker.reset()
                self._breakers.clear()
                return
            breaker = self._breakers.pop(name, None)
            if breaker is not None:
                breaker.reset()

    def snapshots(self) -> dict[str, CircuitSnapshot]:
        with self._lock:
            breakers = list(self._breakers.values())
        return {breaker.name: breaker.snapshot() for breaker in breakers}

    def __len__(self) -> int:
        with self._lock:
            return len(self._breakers)


_registry = CircuitBreakerRegistry()


def get_circuit_breaker(
    name: str,
    *,
    failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
    recovery_timeout: float = DEFAULT_RECOVERY_TIMEOUT_SECONDS,
    half_open_max_calls: int = DEFAULT_HALF_OPEN_MAX_CALLS,
) -> CircuitBreaker:
    return _registry.get(
        name,
        failure_threshold=failure_threshold,
        recovery_timeout=recovery_timeout,
        half_open_max_calls=half_open_max_calls,
    )


def reset_circuit_breakers(name: str | None = None) -> None:
    _registry.reset(name)


def circuit_breaker_snapshots() -> dict[str, CircuitSnapshot]:
    return _registry.snapshots()


def get_circuit_breaker_registry() -> CircuitBreakerRegistry:
    return _registry
