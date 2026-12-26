"""Where devices and spending are kept: one Azure table, reached with the
managed identity.

Rows that must change together share a partition, because Azure changes several
rows as one step only inside a partition. Two partitions are used: "install"
(devices) and "spend" (counters and reservations).

Every update names the version of the row it read. If someone else changed the
row meanwhile, the whole step is refused (Conflict) and the caller reads again.

Source: Microsoft's "Performing entity group transactions" and the
azure-data-tables package (12.7.0).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

Row = dict[str, Any]

# A slow store must not hold a phone's request for long.
TIMEOUT = 10.0


class StoreError(Exception):
    """The store could not be reached, or refused. Carries no detail."""


class Conflict(Exception):
    """A row changed, appeared or went away since it was read. Nothing was written."""


@dataclass(frozen=True)
class Found:
    row: Row
    version: str


@dataclass(frozen=True)
class Write:
    """One change. `version` None means the row must not exist yet; otherwise
    the row must still be at that version, and is replaced whole."""

    key: str
    row: Row
    version: str | None = None


class Store(Protocol):
    async def get(self, partition: str, key: str) -> Found | None: ...
    async def commit(self, partition: str, writes: list[Write]) -> None: ...
    async def close(self) -> None: ...


class MemoryStore:
    """Keeps rows in memory, with the same rules. For tests."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[Row, int]] = {}
        self._version = 0

    async def get(self, partition: str, key: str) -> Found | None:
        await asyncio.sleep(0)  # let other calls run, as a real store would
        held = self.rows.get((partition, key))
        return None if held is None else Found(dict(held[0]), str(held[1]))

    async def commit(self, partition: str, writes: list[Write]) -> None:
        await asyncio.sleep(0)
        for write in writes:
            held = self.rows.get((partition, write.key))
            if (None if held is None else str(held[1])) != write.version:
                raise Conflict
        for write in writes:
            self._version += 1
            self.rows[(partition, write.key)] = (dict(write.row), self._version)

    async def close(self) -> None:
        pass


class _Credential:
    """Hands the table client an Azure token. The client keeps it until it is
    close to running out, then asks again."""

    def __init__(self, fetch: Callable[[], Awaitable[tuple[str, int]]]) -> None:
        self._fetch = fetch

    async def get_token(self, *scopes: str, **kwargs: Any) -> Any:
        from azure.core.credentials import AccessToken

        token, expires = await self._fetch()
        return AccessToken(token, expires)

    async def close(self) -> None:
        pass

    async def __aenter__(self) -> _Credential:
        return self

    async def __aexit__(self, *exc: object) -> None:
        pass


class TableStore:
    def __init__(self, client: Any) -> None:
        self._client = client

    @classmethod
    def for_account(
        cls, account: str, table: str, fetch: Callable[[], Awaitable[tuple[str, int]]]
    ) -> TableStore:
        from azure.data.tables.aio import TableClient

        return cls(
            TableClient(
                f"https://{account}.table.core.windows.net", table, credential=_Credential(fetch)
            )
        )

    async def get(self, partition: str, key: str) -> Found | None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            async with asyncio.timeout(TIMEOUT):
                entity = await self._client.get_entity(partition, key)
        except ResourceNotFoundError as exc:
            # A missing table is also "not found". Only a missing row is normal.
            if getattr(exc, "error_code", None) not in ("ResourceNotFound", "EntityNotFound"):
                raise StoreError from None
            return None
        except Exception:  # noqa: BLE001 - every other failure means "no answer"
            raise StoreError from None
        row = {
            name: getattr(value, "value", value)
            for name, value in entity.items()
            if name not in ("PartitionKey", "RowKey")
        }
        return Found(row, entity.metadata["etag"])

    async def commit(self, partition: str, writes: list[Write]) -> None:
        from azure.core import MatchConditions
        from azure.data.tables import (
            EdmType,
            EntityProperty,
            TableTransactionError,
            UpdateMode,
        )

        operations: list[Any] = []
        for write in writes:
            entity: Row = {"PartitionKey": partition, "RowKey": write.key}
            for name, value in write.row.items():
                if isinstance(value, int) and not isinstance(value, bool):
                    # Plain whole numbers would be stored as 32 bits.
                    entity[name] = EntityProperty(value, EdmType.INT64)
                else:
                    entity[name] = value
            if write.version is None:
                operations.append(("create", entity))
            else:
                options = {
                    "mode": UpdateMode.REPLACE,
                    "etag": write.version,
                    "match_condition": MatchConditions.IfNotModified,
                }
                operations.append(("update", entity, options))
        try:
            async with asyncio.timeout(TIMEOUT):
                await self._client.submit_transaction(operations)
        except TableTransactionError as exc:
            if exc.status_code in (404, 409, 412) or str(exc.error_code) in (
                "EntityAlreadyExists",
                "UpdateConditionNotSatisfied",
                "ResourceNotFound",
                "EntityNotFound",
            ):
                raise Conflict from None
            raise StoreError from None
        except Exception:  # noqa: BLE001
            raise StoreError from None

    async def close(self) -> None:
        await self._client.close()
