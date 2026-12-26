"""Short-lived tokens, fetched when needed and reused until close to running out.

Nothing here logs a token or puts one in an error.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable

import httpx

from . import identity, providers

STORAGE_RESOURCE = "https://storage.azure.com/"

# A token this close to its end is replaced first. A lab checks it when a call
# starts, so a long reply does not need more.
MARGIN = 60


def _expiry(token: str) -> int:
    """When an Azure token runs out. The signature is not checked: it came
    straight from Azure's own endpoint. Unreadable means "use it once"."""
    try:
        exp = identity._decode_part(token.split(".")[1]).get("exp")
    except (identity.IdentityError, IndexError):
        return 0
    return int(exp) if isinstance(exp, int) and not isinstance(exp, bool) else 0


class Tokens:
    def __init__(self, client: httpx.AsyncClient, now: Callable[[], float] = time.time) -> None:
        self._client = client
        self._now = now
        self._held: dict[str, tuple[str, int]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def _cached(
        self, name: str, fetch: Callable[[], Awaitable[tuple[str, int]]]
    ) -> tuple[str, int]:
        # One fetch at a time per token; the others wait and share it.
        async with self._locks.setdefault(name, asyncio.Lock()):
            held = self._held.get(name)
            if held is None or held[1] - MARGIN <= self._now():
                held = await fetch()
                self._held[name] = held
            return held

    async def azure(self, resource: str) -> tuple[str, int]:
        async def fetch() -> tuple[str, int]:
            token = await identity.fetch_identity_token(self._client, resource)
            return token, _expiry(token)

        return await self._cached(f"azure:{resource}", fetch)

    async def storage(self) -> tuple[str, int]:
        return await self.azure(STORAGE_RESOURCE)

    async def anthropic(self) -> tuple[providers.AnthropicConfig, str]:
        config = providers.AnthropicConfig.from_env(os.environ)

        async def fetch() -> tuple[str, int]:
            token, _ = await self.azure(config.audience)
            got = await providers.exchange_anthropic(self._client, config, token)
            return got.access_token, int(self._now()) + (got.expires_in or 0)

        return config, (await self._cached("anthropic", fetch))[0]

    async def openai(self) -> tuple[providers.OpenAIConfig, str]:
        config = providers.OpenAIConfig.from_env(os.environ)

        async def fetch() -> tuple[str, int]:
            token, _ = await self.azure(config.audience)
            got = await providers.exchange_openai(self._client, config, token)
            return got.access_token, int(self._now()) + (got.expires_in or 0)

        return config, (await self._cached("openai", fetch))[0]

    async def foundry(self) -> tuple[providers.FoundryConfig, str]:
        """Foundry takes the Azure token itself, so nothing is exchanged."""
        config = providers.FoundryConfig.from_env(os.environ)
        return config, (await self.azure(providers.FOUNDRY_RESOURCE))[0]

    def forget(self, lab: str) -> None:
        """After the lab refused a token: the next call fetches a new one."""
        self._held.pop(f"azure:{providers.FOUNDRY_RESOURCE}" if lab == "foundry" else lab, None)
