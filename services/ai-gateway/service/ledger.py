"""Counts spending and refuses a call that could go over a limit.

Before a call, the most it could cost is added to four counters in one step:
this install's day and month, the app's day, and the provider's month. After
the call the difference is given back. If the real cost is never learned, the
full amount stays: a lab can bill a call the phone never finished receiving.

If the store cannot be written, the call is refused. Days and months are UTC.
Amounts are whole micro-dollars.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from .settings import App, Settings
from .storage import Conflict, Found, Store, StoreError, Write

PARTITION = "spend"
ATTEMPTS = 12


class CapReached(Exception):
    def __init__(self, which: str) -> None:
        super().__init__(which)
        self.which = which


@dataclass(frozen=True)
class Reservation:
    id: str
    amount: int
    counters: tuple[str, ...]


class Unsure(StoreError):
    """The store failed while reserving, so the amount may have been written."""

    def __init__(self, reservation: Reservation) -> None:
        super().__init__()
        self.reservation = reservation


class Ledger:
    def __init__(self, store: Store, settings: Settings, now: Callable[[], datetime]) -> None:
        self._store = store
        self._settings = settings
        self._now = now

    def _counters(self, app: App, install: str, provider: str) -> list[tuple[str, str, int]]:
        """(name, row key, limit) for each counter a call touches."""
        now = self._now().astimezone(UTC)
        day, month = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
        s = self._settings
        return [
            ("install_day", f"install_{install}_{day}", s.install_day_cap),
            ("install_month", f"install_{install}_{month}", s.install_month_cap),
            ("app_day", f"app_{app.name}_{day}", app.day_cap),
            ("provider_month", f"provider_{provider}_{month}", s.provider_month_cap),
        ]

    async def _read(self, keys: list[str]) -> list[Found | None]:
        return list(await asyncio.gather(*(self._store.get(PARTITION, key) for key in keys)))

    async def reserve(
        self, request_id: str, app: App, install: str, provider: str, amount: int
    ) -> Reservation:
        counters = self._counters(app, install, provider)
        keys = tuple(key for _, key, _ in counters)
        reservation = Reservation(request_id, amount, keys)
        held_key = f"call_{request_id}"
        for attempt in range(ATTEMPTS):
            rows = await self._read(list(keys))
            for (name, _, cap), found in zip(counters, rows, strict=True):
                if _spent(found) + amount > cap:
                    raise CapReached(name)
            writes = [_add(key, found, amount) for key, found in zip(keys, rows, strict=True)]
            writes.append(
                Write(
                    held_key,
                    {
                        "state": "open",
                        "reserved": amount,
                        "app": app.name,
                        "install": install,
                        "provider": provider,
                        "at": self._now().astimezone(UTC).isoformat(timespec="seconds"),
                    },
                )
            )
            try:
                await self._store.commit(PARTITION, writes)
                return reservation
            except Conflict:
                # The store's client may have sent the step twice after losing
                # the first answer. Then the first one counted.
                try:
                    if await self._store.get(PARTITION, held_key) is not None:
                        return reservation
                except StoreError:
                    raise Unsure(reservation) from None
                await _pause(attempt)
            except StoreError:
                raise Unsure(reservation) from None
        raise StoreError

    async def settle(self, reservation: Reservation, actual: int) -> None:
        """Replace the reserved amount with the real one. Safe to repeat."""
        held_key = f"call_{reservation.id}"
        for attempt in range(ATTEMPTS):
            held, *rows = await self._read([held_key, *reservation.counters])
            if held is None:
                raise StoreError
            if held.row.get("state") != "open":
                return
            writes = [
                _add(key, found, actual - reservation.amount)
                for key, found in zip(reservation.counters, rows, strict=True)
            ]
            writes.append(
                Write(held_key, {**held.row, "state": "settled", "cost": actual}, held.version)
            )
            try:
                await self._store.commit(PARTITION, writes)
                return
            except Conflict:
                await _pause(attempt)
        raise StoreError

    async def status(self, app: App, install: str) -> dict[str, dict[str, int]]:
        counters = self._counters(app, install, "none")[:2]
        rows = await self._read([key for _, key, _ in counters])
        return {
            name.removeprefix("install_"): {"spent": _spent(found), "cap": cap}
            for (name, _, cap), found in zip(counters, rows, strict=True)
        }


def _spent(found: Found | None) -> int:
    return 0 if found is None else int(found.row["spent"])


def _add(key: str, found: Found | None, amount: int) -> Write:
    return Write(
        key, {"spent": max(0, _spent(found) + amount)}, None if found is None else found.version
    )


async def _pause(attempt: int) -> None:
    await asyncio.sleep(random.uniform(0, 0.02 * (attempt + 1)))
