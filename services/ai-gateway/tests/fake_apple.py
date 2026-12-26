"""A pretend Apple: its own root, and phones whose keys it vouches for.

The certificates and signatures are real cryptography, made fresh for each run,
so the checks in service/attest.py are exercised for real.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta

import cbor2
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.x509.oid import NameOID

PRODUCTION = b"appattest" + b"\x00" * 7
DEVELOPMENT = b"appattestdevelop"


def sha(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _name(text: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def certificate(subject, public_key, issuer, issuer_key, *, ca, now, days=30, extra=None):
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if extra is not None:
        builder = builder.add_extension(extra, critical=False)
    return builder.sign(issuer_key, SHA256())


class FakeApple:
    def __init__(self, now: datetime | None = None) -> None:
        self.now = now or datetime.now(UTC)
        self.root_key = ec.generate_private_key(ec.SECP384R1())
        self.root = certificate(
            "root", self.root_key.public_key(), "root", self.root_key, ca=True, now=self.now
        )
        self.middle_key = ec.generate_private_key(ec.SECP384R1())
        self.middle = certificate(
            "middle", self.middle_key.public_key(), "root", self.root_key, ca=True, now=self.now
        )


class Phone:
    def __init__(self, apple: FakeApple, app_id: str) -> None:
        self.apple = apple
        self.app_id = app_id
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.point = self.key.public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint
        )
        self.key_id = b64(sha(self.point))
        self.counter = 0

    def attest(self, challenge: bytes, **change) -> bytes:
        """`change` swaps one part for a wrong one."""
        numbers = self.key.public_key().public_numbers()
        cose = {
            1: 2, 3: -7, -1: 1,
            -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big"),
        }  # fmt: skip
        category = change.get("category", 2)
        extensions = {"apple_bundle_version_01": "1.0"}
        if category is not None:
            extensions["apple_validation_category_01"] = category.to_bytes(4, "little")
        auth = (
            sha(change.get("app_id", self.app_id).encode())
            + b"\x40"
            + change.get("counter", 0).to_bytes(4, "big")
            + change.get("environment", PRODUCTION)
            + b"\x00\x20"
            + change.get("credential_id", sha(self.point))
            + cbor2.dumps(change.get("cose", cose))
            + cbor2.dumps(extensions)
        )
        nonce = change.get("nonce", sha(auth + sha(challenge)))
        leaf = certificate(
            "leaf",
            self.key.public_key(),
            "middle",
            change.get("signer", self.apple.middle_key),
            ca=False,
            now=change.get("now", self.apple.now),
            days=3,
            extra=x509.UnrecognizedExtension(
                x509.ObjectIdentifier("1.2.840.113635.100.8.2"),
                bytes.fromhex("3024a1220420") + nonce,
            ),
        )
        der = [c.public_bytes(Encoding.DER) for c in (leaf, self.apple.middle)]
        return cbor2.dumps(
            {
                "fmt": change.get("fmt", "apple-appattest"),
                "attStmt": {"x5c": change.get("x5c", der), "receipt": b"receipt"},
                "authData": auth,
            }
        )

    def sign(self, challenge: bytes, *, counter: int | None = None, app_id=None, key=None,
             purpose: bytes = b"botlane-gateway-session-v1", extensions=None) -> bytes:  # fmt: skip
        if counter is None:
            self.counter += 1
            counter = self.counter
        auth = sha((app_id or self.app_id).encode()) + b"\x00" + counter.to_bytes(4, "big")
        if extensions is not None:
            auth += cbor2.dumps(extensions)
        nonce = sha(auth + sha(purpose + challenge + self.key_id.encode()))
        signature = (key or self.key).sign(nonce, ec.ECDSA(SHA256()))
        return cbor2.dumps({"signature": signature, "authenticatorData": auth})
