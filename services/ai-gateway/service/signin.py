"""How a phone signs in: a one-time challenge, a registered key, a short token.

Challenges are kept in memory only. The service runs as one copy, so that is
enough; a restart forgets them and the app asks again.

A device is one row, holding its public key, its signature counter, whether it
is revoked, and the hash of its one current token. A token is
"<device>.<secret>", so one read answers every question about a call.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import attest
from .settings import App, Settings
from .storage import Conflict, Store, StoreError, Write

PARTITION = "install"
CHALLENGE_SECONDS = 300
SESSION_SECONDS = 900
# Five minutes of the most sign-in requests the gateway takes, with room to spare.
MAX_CHALLENGES = 20_000
_TOKEN = re.compile(r"([0-9a-f]{64})\.([A-Za-z0-9_-]{43})")


class UnknownKey(Exception):
    pass


class Revoked(Exception):
    pass


class NotSignedIn(Exception):
    """`reason` is for the log only. The phone is told the same thing every time."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TooMany(Exception):
    pass


@dataclass(frozen=True)
class Caller:
    app: App
    install: str


class Challenges:
    def __init__(self, now: Callable[[], datetime]) -> None:
        self._now = now
        self._held: OrderedDict[str, tuple[float, str | None]] = OrderedDict()

    def issue(self, key_id: str | None) -> str:
        now = self._now().timestamp()
        while self._held and next(iter(self._held.values()))[0] <= now:
            self._held.popitem(last=False)
        if len(self._held) >= MAX_CHALLENGES:
            raise TooMany
        text = base64.b64encode(secrets.token_bytes(32)).decode()
        self._held[text] = (now + CHALLENGE_SECONDS, key_id)
        return text

    def take(self, text: Any, key_id: str) -> bytes:
        """The challenge's bytes. Works once, whatever happens afterwards."""
        held = self._held.pop(text, None) if isinstance(text, str) else None
        if held is None or held[0] <= self._now().timestamp():
            raise attest.AttestError("challenge")
        if held[1] is not None and held[1] != key_id:
            raise attest.AttestError("challenge")
        return base64.b64decode(text)


class SignIn:
    def __init__(self, store: Store, settings: Settings, now: Callable[[], datetime]) -> None:
        self._store = store
        self._settings = settings
        self._now = now
        self.challenges = Challenges(now)

    def challenge(self, key_id: Any) -> str:
        if key_id is not None:
            attest.key_id_bytes(key_id)
        return self.challenges.issue(key_id)

    async def register(self, key_id: Any, attestation: Any, challenge: Any) -> None:
        install = attest.key_id_bytes(key_id).hex()
        proof = attest.verify_attestation(
            attest.decode_base64(attestation),
            attest.registration_hash(self.challenges.take(challenge, key_id)),
            key_id,
            {name: app.app_id for name, app in self._settings.apps.items()},
            self._now(),
            root=attest.ROOT,
        )
        day = self._now().astimezone(UTC).strftime("%Y-%m-%d")
        count_key = f"new_{proof.app}_{day}"
        for _ in range(5):
            known = await self._store.get(PARTITION, install)
            if known is not None:
                # Already registered, so the app missed our first answer. The
                # row is left alone: a revoked device stays revoked.
                if known.row.get("revoked"):
                    raise Revoked
                return
            count = await self._store.get(PARTITION, count_key)
            so_far = 0 if count is None else int(count.row["count"])
            if so_far >= self._settings.new_installs_per_day:
                raise TooMany
            row = {
                "app": proof.app,
                "public_key": base64.b64encode(proof.public_key).decode(),
                "counter": 0,
                "revoked": False,
                "category": proof.category,
                "registered": self._now().astimezone(UTC).isoformat(timespec="seconds"),
                # Kept because Apple's fraud check starts from it. Not used yet.
                "receipt": base64.b64encode(proof.receipt).decode(),
            }
            try:
                await self._store.commit(
                    PARTITION,
                    [
                        Write(install, row),
                        Write(count_key, {"count": so_far + 1}, count and count.version),
                    ],
                )
                return
            except Conflict:
                continue
        raise StoreError

    async def session(self, key_id: Any, assertion: Any, challenge: Any) -> str:
        install = attest.key_id_bytes(key_id).hex()
        raw = self.challenges.take(challenge, key_id)
        signed = attest.decode_base64(assertion)
        for _ in range(3):
            found = await self._store.get(PARTITION, install)
            app = None if found is None else self._settings.apps.get(found.row["app"])
            if found is None or app is None:
                raise UnknownKey
            if found.row.get("revoked"):
                raise Revoked
            counter = attest.verify_assertion(
                signed,
                raw,
                key_id,
                app.app_id,
                base64.b64decode(found.row["public_key"]),
                int(found.row["counter"]),
            )
            secret = secrets.token_urlsafe(32)
            row = {
                **found.row,
                "counter": counter,
                "token_hash": _hash(secret),
                "token_expires": int(self._now().timestamp()) + SESSION_SECONDS,
            }
            try:
                await self._store.commit(PARTITION, [Write(install, row, found.version)])
                return f"{install}.{secret}"
            except Conflict:
                # Read again. A signature that was already used now fails the
                # counter check.
                continue
        raise StoreError

    async def caller(self, authorization: str) -> Caller:
        scheme, _, token = authorization.partition(" ")
        match = _TOKEN.fullmatch(token.strip())
        if scheme.lower() != "bearer" or match is None:
            raise NotSignedIn("no_session")
        install, secret = match.groups()
        found = await self._store.get(PARTITION, install)
        if found is None:
            raise NotSignedIn("unknown_install")
        held = str(found.row.get("token_hash") or "")
        if not hmac.compare_digest(held, _hash(secret)):
            raise NotSignedIn("session_replaced")
        # Only the holder of a real token learns that the device is revoked.
        if found.row.get("revoked"):
            raise Revoked
        app = self._settings.apps.get(found.row["app"])
        if app is None:
            raise NotSignedIn("app_removed")
        if int(found.row["token_expires"]) <= self._now().timestamp():
            raise NotSignedIn("session_over")
        return Caller(app, install)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class RateLimit:
    """At most `each` requests a minute from one address and `total` from all.

    A plain count that starts again every minute, kept in memory. It stands in
    front of the sign-in checks so that guessing is slow and cheap for us.
    """

    def __init__(self, each: int, total: int, now: Callable[[], datetime]) -> None:
        self._each, self._total, self._now = each, total, now
        self._minute = -1
        self._all = 0
        self._by: dict[str, int] = {}

    def allow(self, address: str) -> bool:
        minute = int(self._now().timestamp() // 60)
        if minute != self._minute:
            self._minute, self._all, self._by = minute, 0, {}
        mine = self._by.get(address, 0)
        # An address over its own limit does not use up everyone else's.
        if mine >= self._each or self._all >= self._total:
            return False
        self._by[address] = mine + 1
        self._all += 1
        return True
