import time
from collections.abc import Callable


class Limiter:
    def __init__(
        self, now: Callable[[], float] = time.monotonic, max_entries: int = 10_000
    ) -> None:
        self._now = now
        self._max_entries = max_entries
        self._full_at: dict[str, float] = {}

    def __len__(self) -> int:
        return len(self._full_at)

    def retry_after(self, key: str, rate_per_min: int) -> float:
        return self._seconds_to_token(key, rate_per_min, self._now())

    def take(self, key: str, rate_per_min: int) -> float:
        now = self._now()
        wait = self._seconds_to_token(key, rate_per_min, now)
        if wait > 0:
            return wait
        self._full_at[key] = max(self._full_at.get(key, now), now) + 60 / rate_per_min
        if len(self._full_at) > self._max_entries:
            self._full_at = {name: at for name, at in self._full_at.items() if at > now}
        return 0.0

    def _seconds_to_token(self, key: str, rate_per_min: int, now: float) -> float:
        refilling_s = max(self._full_at.get(key, now) - now, 0.0)
        tokens = rate_per_min - refilling_s * rate_per_min / 60
        return max(1 - tokens, 0.0) * 60 / rate_per_min
