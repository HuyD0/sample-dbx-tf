"""Checks Apple App Attest: that a key was made inside a genuine copy of one of
our apps, installed from TestFlight or the App Store.

Sources, read 25 December 2026: Apple's "Validating apps that connect to your
server" and "Attestation object validation guide". The guide's worked example
runs through this code in tests/test_attest.py. It also shows three things the
text does not say: the build category is four bytes, lowest first; the "has
extensions" flag is not set although extensions are there; and the example's app
gave Apple the challenge itself, where the text says to give its SHA-256. Our
apps give the SHA-256.

There is no bypass and no development mode here. A key made in Apple's
development environment is refused.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import io
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import cbor2
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

# Apple's public root, from www.apple.com/certificateauthority. Tests check its
# fingerprint.
ROOT = x509.load_pem_x509_certificate(
    (Path(__file__).parent / "apple_app_attest_root.pem").read_bytes()
)

NONCE_OID = x509.ObjectIdentifier("1.2.840.113635.100.8.2")
# The extension's fixed wrapping around the 32-byte nonce.
NONCE_PREFIX = bytes.fromhex("3024a1220420")
PRODUCTION = b"appattest" + b"\x00" * 7
SESSION_PURPOSE = b"botlane-gateway-session-v1"

TESTFLIGHT, APP_STORE = 2, 4
CATEGORIES = frozenset({TESTFLIGHT, APP_STORE})
_CATEGORY_KEYS = ("apple_validation_category_01", "validationCategory")

MAX_BYTES = 32_768


def _no_tag(*_: Any) -> Any:
    raise ValueError("tag")


# Apple's messages use no CBOR tags. Refusing all of them matters: with the
# "shared value" tags a stranger's 230 bytes can keep the decoder busy for hours.
_NO_TAGS = dict.fromkeys([*range(1100), 43000, 43001, 55799], _no_tag)


class AttestError(Exception):
    """Refused. `reason` is a fixed word for our log; the phone is not told."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Attested:
    app: str
    public_key: bytes  # uncompressed P-256 point
    receipt: bytes
    category: int


def decode_base64(text: Any, limit: int = MAX_BYTES) -> bytes:
    if not isinstance(text, str) or len(text) > limit * 4 // 3 + 4:
        raise AttestError("not_base64")
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise AttestError("not_base64") from None


def key_id_bytes(key_id: Any) -> bytes:
    raw = decode_base64(key_id, 64)
    if len(raw) != 32:
        raise AttestError("key_id")
    return raw


def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _decoder(stream: io.BytesIO) -> cbor2.CBORDecoder:
    return cbor2.CBORDecoder(stream, max_depth=8, tag_hook=_no_tag, semantic_decoders=_NO_TAGS)


def _cbor(data: bytes) -> dict[Any, Any]:
    """Exactly one CBOR map, with nothing after it."""
    stream = io.BytesIO(data)
    try:
        value = _decoder(stream).decode()
    except Exception:  # noqa: BLE001 - whatever is wrong with it, it is refused
        raise AttestError("cbor") from None
    if not isinstance(value, dict) or stream.read(1):
        raise AttestError("cbor")
    return value


def _category(extensions: Mapping[Any, Any]) -> int | None:
    for key in _CATEGORY_KEYS:
        value = extensions.get(key)
        if isinstance(value, bytes) and len(value) == 4:
            return int.from_bytes(value, "little")
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if value is not None:
            raise AttestError("category_unreadable")
    return None


def _app_for(rp_id: bytes, app_ids: Mapping[str, str]) -> str:
    for name, app_id in app_ids.items():
        if hmac.compare_digest(_sha256(app_id.encode()), rp_id):
            return name
    raise AttestError("app")


def _check_chain(x5c: Any, now: datetime, root: x509.Certificate) -> x509.Certificate:
    if not isinstance(x5c, list) or len(x5c) != 2 or not all(isinstance(c, bytes) for c in x5c):
        raise AttestError("chain")
    try:
        leaf, middle = (x509.load_der_x509_certificate(c) for c in x5c)
        # Each checks the names match and the signature is good.
        middle.verify_directly_issued_by(root)
        leaf.verify_directly_issued_by(middle)
        middle_ca = middle.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        leaf_ca = leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except Exception:  # noqa: BLE001 - any trouble with a certificate is a refusal
        raise AttestError("chain") from None
    if not middle_ca or leaf_ca:
        raise AttestError("chain")
    for cert in (leaf, middle, root):
        if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
            raise AttestError("certificate_dates")
    return leaf


def registration_hash(challenge: bytes) -> bytes:
    return _sha256(challenge)


def verify_attestation(
    attestation: bytes,
    client_hash: bytes,
    key_id: str,
    app_ids: Mapping[str, str],
    now: datetime,
    *,
    root: x509.Certificate = ROOT,
    categories: frozenset[int] = CATEGORIES,
) -> Attested:
    """`client_hash` is what the app gave Apple to vouch for: registration_hash
    of our challenge. `app_ids` maps our name for each app to
    "<team ID>.<bundle ID>"."""
    if len(attestation) > MAX_BYTES:
        raise AttestError("too_large")
    key_hash = key_id_bytes(key_id)
    outer = _cbor(attestation)
    statement, auth = outer.get("attStmt"), outer.get("authData")
    if outer.get("fmt") != "apple-appattest" or not isinstance(statement, dict):
        raise AttestError("format")
    if not isinstance(auth, bytes) or len(auth) < 87:
        raise AttestError("format")
    receipt = statement.get("receipt")
    if not isinstance(receipt, bytes):
        raise AttestError("format")

    leaf = _check_chain(statement.get("x5c"), now, root)

    nonce = _sha256(auth + client_hash)
    try:
        extension = leaf.extensions.get_extension_for_oid(NONCE_OID).value
    except x509.ExtensionNotFound:
        raise AttestError("nonce") from None
    held = extension.value if isinstance(extension, x509.UnrecognizedExtension) else b""
    if not hmac.compare_digest(held, NONCE_PREFIX + nonce):
        raise AttestError("nonce")

    public = leaf.public_key()
    if not isinstance(public, ec.EllipticCurvePublicKey) or public.curve.name != "secp256r1":
        raise AttestError("key_type")
    point = public.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    if not hmac.compare_digest(_sha256(point), key_hash):
        raise AttestError("key_id")

    # App ID hash 32, flags 1, counter 4, environment 16, ID length 2, ID 32.
    app = _app_for(auth[:32], app_ids)
    if auth[33:37] != b"\x00" * 4:
        raise AttestError("counter")
    if auth[37:53] != PRODUCTION:
        raise AttestError("environment")
    if auth[53:55] != b"\x00\x20" or not hmac.compare_digest(auth[55:87], key_hash):
        raise AttestError("credential_id")

    # The key again in another encoding, then the extensions.
    stream = io.BytesIO(auth[87:])
    try:
        cose = _decoder(stream).decode()
    except Exception:  # noqa: BLE001
        raise AttestError("cbor") from None
    if not isinstance(cose, dict) or cose.get(-2) != point[1:33] or cose.get(-3) != point[33:]:
        raise AttestError("credential_key")
    rest = stream.read()
    category = _category(_cbor(rest)) if rest else None
    if category is None:
        raise AttestError("category_missing")
    if category not in categories:
        raise AttestError("category")
    return Attested(app, point, receipt, category)


def verify_assertion(
    assertion: bytes,
    challenge: bytes,
    key_id: str,
    app_id: str,
    public_key: bytes,
    last_counter: int,
) -> int:
    """Check a signature made for a session. Returns the new counter."""
    if len(assertion) > MAX_BYTES:
        raise AttestError("too_large")
    outer = _cbor(assertion)
    signature, auth = outer.get("signature"), outer.get("authenticatorData")
    if not isinstance(signature, bytes) or not isinstance(auth, bytes) or len(auth) < 37:
        raise AttestError("format")
    client_hash = _sha256(SESSION_PURPOSE + challenge + key_id.encode())
    # The phone signs the nonce, and the signing method hashes it once more.
    nonce = _sha256(auth + client_hash)
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public_key)
    try:
        key.verify(signature, nonce, ec.ECDSA(SHA256()))
    except InvalidSignature:
        raise AttestError("signature") from None
    if not hmac.compare_digest(auth[:32], _sha256(app_id.encode())):
        raise AttestError("app")
    counter = int.from_bytes(auth[33:37], "big")
    if counter <= last_counter:
        raise AttestError("counter")
    # The kind of build was settled when the key was registered. If this
    # message names one as well, it has to be an allowed one.
    if len(auth) > 37:
        category = _category(_cbor(auth[37:]))
        if category is not None and category not in CATEGORIES:
            raise AttestError("category")
    return counter
