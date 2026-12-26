"""App Attest: Apple's own example, and every way a proof can be wrong."""

from __future__ import annotations

import base64
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fake_apple import DEVELOPMENT, FakeApple, Phone, sha

from service import attest

APP = "ABCDE12345.com.example.play"
OTHER = "ABCDE12345.com.example.other"
CHALLENGE = b"c" * 32
SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "apple_sample.json").read_text())


@pytest.fixture(scope="module")
def apple() -> FakeApple:
    return FakeApple()


@pytest.fixture
def phone(apple) -> Phone:
    return Phone(apple, APP)


def check(apple, phone, blob, *, challenge=CHALLENGE, key_id=None, apps=None, now=None):
    return attest.verify_attestation(
        blob, sha(challenge), key_id or phone.key_id, apps or {"play": APP, "other": OTHER},
        now or apple.now, root=apple.root,
    )  # fmt: skip


def refused(reason, work, *args, **kwargs):
    with pytest.raises(attest.AttestError) as caught:
        work(*args, **kwargs)
    assert caught.value.reason == reason


# ------------------------------------------------- Apple's published example


def sample(**change):
    values = {
        "attestation": base64.b64decode(SAMPLE["attestation"]),
        "client_hash": SAMPLE["challenge"].encode(),  # Apple's example skips the hash
        "key_id": SAMPLE["key_id"],
        "app_ids": {"sample": SAMPLE["app_id"]},
        # Its certificate was good for three days in April 2026.
        "now": datetime(2026, 4, 21, tzinfo=UTC),
        "categories": frozenset({1}),
        **change,
    }
    return attest.verify_attestation(**values)


def test_apples_own_example_passes_against_apples_real_root():
    proof = sample()
    assert proof.app == "sample"
    assert proof.category == 1
    assert len(proof.receipt) > 1000


def test_apples_example_is_refused_when_anything_differs():
    refused("nonce", sample, client_hash=b"another challenge")
    refused("app", sample, app_ids={"x": APP})
    refused("certificate_dates", sample, now=datetime(2026, 5, 1, tzinfo=UTC))
    # It is neither a TestFlight nor an App Store build.
    refused("category", sample, categories=attest.CATEGORIES)
    refused("chain", sample, root=FakeApple().root)


def test_the_root_is_apples():
    print_ = attest.ROOT.fingerprint(hashes.SHA256()).hex()
    assert print_ == "1cb9823ba28ba6ad2d33a006941de2ae4f513ef1d4e831b9f7e0fa7b6242c932"


# ----------------------------------------------------------------- register


@pytest.mark.parametrize("category", [2, 4])
def test_testflight_and_app_store_pass(apple, phone, category):
    proof = check(apple, phone, phone.attest(CHALLENGE, category=category))
    assert (proof.app, proof.public_key, proof.category) == ("play", phone.point, category)


def test_the_app_is_told_from_the_proof(apple):
    phone = Phone(apple, OTHER)
    assert check(apple, phone, phone.attest(CHALLENGE)).app == "other"


@pytest.mark.parametrize(
    ("reason", "change"),
    [
        ("environment", {"environment": DEVELOPMENT}),
        ("category", {"category": 3}),
        ("category", {"category": 5}),
        ("category", {"category": 0}),
        ("category_missing", {"category": None}),
        ("app", {"app_id": "ABCDE12345.com.example.stranger"}),
        ("counter", {"counter": 1}),
        ("credential_id", {"credential_id": b"x" * 32}),
        ("credential_key", {"cose": {1: 2, -2: b"x" * 32, -3: b"y" * 32}}),
        ("nonce", {"nonce": b"n" * 32}),
        ("format", {"fmt": "packed"}),
        ("chain", {"x5c": []}),
        ("chain", {"x5c": [b"junk", b"junk"]}),
        ("chain", {"signer": ec.generate_private_key(ec.SECP384R1())}),
    ],
)
def test_one_wrong_part_is_refused(apple, phone, reason, change):
    refused(reason, check, apple, phone, phone.attest(CHALLENGE, **change))


def test_other_refusals(apple, phone):
    blob = phone.attest(CHALLENGE)
    refused("nonce", check, apple, phone, blob, challenge=b"d" * 32)
    refused("key_id", check, apple, phone, blob, key_id=Phone(apple, APP).key_id)
    refused("key_id", check, apple, phone, blob, key_id="c2hvcnQ=")
    refused("certificate_dates", check, apple, phone, blob, now=apple.now + timedelta(days=9))
    refused("cbor", check, apple, phone, blob + b"\x00")
    refused("cbor", check, apple, phone, b"not cbor")
    refused("cbor", check, apple, phone, b"")
    refused("too_large", check, apple, phone, b"x" * 40_000)


def test_messages_built_to_keep_the_decoder_busy_are_refused_at_once():
    # Nested shared values as a map key: each level doubles the work.
    bomb = b"\xd8\x1c\x81\x01"
    for level in range(40):
        bomb = b"\xd8\x1c\x82" + bomb + b"\xd8\x1d" + cbor2.dumps(40 - level)
    regex = cbor2.dumps(cbor2.CBORTag(35, "(a|b)*" * 50))
    began = time.perf_counter()
    for key in (bomb, regex, cbor2.dumps(cbor2.CBORTag(1234, 1)), b"\x81" * 5000 + b"\x01"):
        with pytest.raises(attest.AttestError):
            attest._cbor(b"\xa1" + key + b"\x01")
    assert time.perf_counter() - began < 0.5


def test_another_apples_chain_is_refused(apple, phone):
    refused("chain", attest.verify_attestation, phone.attest(CHALLENGE), sha(CHALLENGE),
            phone.key_id, {"play": APP}, apple.now, root=attest.ROOT)  # fmt: skip


def test_every_cut_and_every_flipped_byte_is_refused_cleanly(apple, phone):
    blob = phone.attest(CHALLENGE)
    for end in range(0, len(blob), 41):
        with pytest.raises(attest.AttestError):
            check(apple, phone, blob[:end])
    start = blob.index(sha(APP.encode()))
    for at in range(start, len(blob), 7):  # the part the certificate vouches for
        broken = blob[:at] + bytes([blob[at] ^ 0xFF]) + blob[at + 1 :]
        with pytest.raises(attest.AttestError):
            check(apple, phone, broken)


# ------------------------------------------------------------------ session


def verify(phone, blob, *, last=0, challenge=CHALLENGE, app_id=APP):
    return attest.verify_assertion(blob, challenge, phone.key_id, app_id, phone.point, last)


def test_a_signature_passes_and_moves_the_counter(phone):
    assert verify(phone, phone.sign(CHALLENGE)) == 1
    assert verify(phone, phone.sign(CHALLENGE), last=1) == 2


def test_wrong_signatures_are_refused(phone):
    good = phone.sign(CHALLENGE, counter=5)
    refused("counter", verify, phone, good, last=5)
    refused("counter", verify, phone, good, last=9)
    refused("counter", verify, phone, phone.sign(CHALLENGE, counter=0))
    refused("signature", verify, phone, good, challenge=b"d" * 32)
    stranger = ec.generate_private_key(ec.SECP256R1())
    refused("signature", verify, phone, phone.sign(CHALLENGE, key=stranger))
    refused("signature", verify, phone, phone.sign(CHALLENGE, purpose=b"something else"))
    refused("app", verify, phone, phone.sign(CHALLENGE, app_id=OTHER))
    refused("cbor", verify, phone, b"junk")
    refused("format", verify, phone, b"\xa0")
    refused("too_large", verify, phone, b"x" * 40_000)


def test_a_category_in_a_signature_is_checked_too(phone):
    key = "apple_validation_category_01"
    assert verify(phone, phone.sign(CHALLENGE, extensions={key: b"\x02\x00\x00\x00"})) == 1
    bad = phone.sign(CHALLENGE, extensions={key: b"\x03\x00\x00\x00"})
    refused("category", verify, phone, bad, last=1)
