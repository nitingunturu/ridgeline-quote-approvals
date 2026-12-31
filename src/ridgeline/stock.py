"""Client for the hourly stock API.

The API is unreliable by design: it returns 503 for a share of requests. Calls
are retried with backoff. When retries are exhausted the part is reported as
UNAVAILABLE so the quote is flagged for a specialist, never blocked and never
guessed.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Iterable

log = logging.getLogger(__name__)


class StockState(str, Enum):
    OK = "ok"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class StockReading:
    part_number: str
    state: StockState
    warehouses: dict[str, int] = field(default_factory=dict)
    as_of: datetime | None = None

    @property
    def total(self) -> int:
        return sum(self.warehouses.values())

    def age_hours(self, now: datetime) -> float | None:
        if self.as_of is None:
            return None
        return (now - self.as_of).total_seconds() / 3600


class StockClient:
    def __init__(
        self,
        base_url: str,
        timeout_seconds: float = 3.0,
        max_attempts: int = 3,
        backoff_seconds: Iterable[float] = (0.5, 1.0, 2.0),
        batch_size: int = 50,
        sleep=time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout_seconds
        self.max_attempts = max_attempts
        self.backoff = list(backoff_seconds)
        self.batch_size = batch_size
        self._sleep = sleep

    def _get(self, path: str) -> Any:
        """One GET with retry and backoff. Raises on final failure."""
        last: Exception | None = None
        for attempt in range(self.max_attempts):
            try:
                req = urllib.request.Request(
                    f"{self.base_url}{path}", headers={"Accept": "application/json"}
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    raise
                last = exc
            except Exception as exc:
                last = exc
            if attempt < self.max_attempts - 1:
                delay = self.backoff[min(attempt, len(self.backoff) - 1)]
                log.warning(
                    "stock api attempt %s/%s failed (%s), retrying in %ss",
                    attempt + 1, self.max_attempts, last, delay,
                )
                self._sleep(delay)
        raise RuntimeError(f"stock api unavailable after {self.max_attempts} attempts") from last

    def fetch(self, part_numbers: list[str]) -> dict[str, StockReading]:
        out: dict[str, StockReading] = {}
        unique = list(dict.fromkeys(part_numbers))
        for i in range(0, len(unique), self.batch_size):
            chunk = unique[i : i + self.batch_size]
            try:
                payload = self._get("/v1/stock?part_numbers=" + ",".join(chunk))
            except Exception:
                # Retries exhausted. Fail visibly for this chunk only.
                log.error("stock unavailable for %s parts after retries", len(chunk))
                for pn in chunk:
                    out[pn] = StockReading(pn, StockState.UNAVAILABLE)
                continue
            for item in payload.get("items", []):
                out[item["part_number"]] = StockReading(
                    part_number=item["part_number"],
                    state=StockState.OK,
                    warehouses=item.get("warehouses", {}),
                    as_of=datetime.fromisoformat(item["as_of"]) if item.get("as_of") else None,
                )
            for pn in payload.get("not_found", []):
                out[pn] = StockReading(pn, StockState.NOT_FOUND)
            for pn in chunk:
                out.setdefault(pn, StockReading(pn, StockState.UNAVAILABLE))
        return out


class FixtureStockClient(StockClient):
    """Offline client backed by the fixture file. Used by tests and by
    `--offline`, so a demo never depends on the mock server being up."""

    def __init__(self, fixture: dict[str, Any]):
        self._fixture = fixture

    def fetch(self, part_numbers: list[str]) -> dict[str, StockReading]:
        out = {}
        for pn in dict.fromkeys(part_numbers):
            item = self._fixture.get(pn)
            if item is None:
                out[pn] = StockReading(pn, StockState.NOT_FOUND)
            else:
                out[pn] = StockReading(
                    pn, StockState.OK, item["warehouses"],
                    datetime.fromisoformat(item["as_of"]),
                )
        return out
