"""Settings, prices, and the spending limits, including calls made at once."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import pytest

from service import prices
from service.ledger import CapReached, Ledger
from service.prices import Tokens
from service.providers import ConfigError
from service.settings import Settings
from service.storage import Conflict, MemoryStore, StoreError

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 12, 25, 23, 59, tzinfo=UTC)
ENV = {
    "GATEWAY_APPS": json.dumps(
        {
            "play": {"app_id": "ABCDE12345.com.example.play", "models": ["play-planner"]},
            "other": {"app_id": "ABCDE12345.com.example.other", "models": ["other-ask"],
                      "day_usd": 0.5, "trace_experiment": "77"},
        }
    ),
    "ANTHROPIC_MODEL": "claude-haiku-5-5",
    "SPEND_STORAGE_ACCOUNT": "teststorage",
    "SPEND_TABLE": "spend",
}  # fmt: skip


def settings(**change: str) -> Settings:
    made = Settings.from_env({**ENV, **change})
    assert made is not None
    return made


def ledger(store=None, now=lambda: NOW, **change):
    s = settings(**change)
    return Ledger(store or MemoryStore(), s, now), s.apps["play"]


def spent(store: MemoryStore, start: str) -> int:
    return next(r["spent"] for (_, k), (r, _) in store.rows.items() if k.startswith(start))


# ---------------------------------------------------------------- settings


def test_defaults_are_the_agreed_limits():
    s = settings()
    assert (s.install_day_cap, s.install_month_cap) == (1_000_000, 10_000_000)
    assert s.apps["play"].day_cap == 5_000_000
    assert s.apps["other"].day_cap == 500_000
    assert s.apps["other"].experiment == "77"
    assert s.provider_month_cap == 90_000_000
    assert s.models == {"play-planner": "claude-haiku-5-5", "other-ask": "claude-haiku-5-5"}


def test_no_apps_means_switched_off():
    assert Settings.from_env({}) is None


def test_one_logical_name_can_use_another_model():
    s = settings(GATEWAY_MODELS='{"play-planner": "claude-sonnet-5-6"}')
    assert s.models["play-planner"] == "claude-sonnet-5-6"
    assert s.models["other-ask"] == "claude-haiku-5-5"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("GATEWAY_APPS", "not json"),
        ("GATEWAY_APPS", "[]"),
        ("GATEWAY_APPS", '{"play": {"app_id": "com.example.play", "models": ["a"]}}'),
        ("GATEWAY_APPS", '{"play": {"app_id": "ABCDE12345.com.example.play", "models": []}}'),
        ("GATEWAY_APPS", '{"p": {"app_id": "ABCDE12345.a", "models": ["a"], "typo": 1}}'),
        ("GATEWAY_APPS", '{"p": {"app_id": "ABCDE12345.a", "models": ["a"]},'
                         ' "q": {"app_id": "ABCDE12345.a", "models": ["a"]}}'),
        ("GATEWAY_MODELS", '{"play-planner": "a-model-with-no-price"}'),
        ("GATEWAY_MODELS", '{"unknown-name": "claude-haiku-5-5"}'),
        ("ANTHROPIC_MODEL", "a-model-with-no-price"),
        ("INSTALL_DAY_USD", "0"),
        ("INSTALL_DAY_USD", "-1"),
        ("INSTALL_DAY_USD", "NaN"),
        ("APP_DAY_USD", "Infinity"),
        ("NEW_INSTALLS_PER_DAY", "many"),
        ("SPEND_STORAGE_ACCOUNT", "evil.example/x"),
        ("SPEND_TABLE", "a/b"),
    ],
)  # fmt: skip
def test_a_wrong_setting_is_named_but_not_shown(name, value):
    with pytest.raises(ConfigError) as caught:
        settings(**{name: value})
    assert name in caught.value.invalid
    assert value not in str(caught.value)


# ------------------------------------------------------------------ prices


def test_prices_match_the_published_page():
    m = 1_000_000
    haiku, sonnet = "claude-haiku-5-5", "claude-sonnet-5-6"
    assert prices.cost(haiku, Tokens(input=100_000)) == 10_000  # 0.1M at $0.10
    assert prices.cost(haiku, Tokens(output=m)) == 500_000
    assert prices.cost(haiku, Tokens(cache_read=100_000)) == 1_000
    # One token over the threshold and every token costs the higher price.
    assert prices.cost(haiku, Tokens(input=100_001)) == 50_001
    assert prices.cost(haiku, Tokens(input=1, cache_read=100_000, output=m)) == 2_505_001
    assert prices.cost(sonnet, Tokens(input=m, output=m)) == 12_000_000
    assert prices.cost("claude-opus-5-6", Tokens(cache_write_5m=m, cache_write_1h=m)) == 13_000_000


def test_usage_is_read_and_odd_values_are_ignored():
    usage = {
        "input_tokens": 10, "output_tokens": 7, "cache_read_input_tokens": 5,
        "cache_creation_input_tokens": 9,
        "cache_creation": {"ephemeral_5m_input_tokens": 4, "ephemeral_1h_input_tokens": 5},
    }  # fmt: skip
    assert Tokens.from_usage(usage) == Tokens(10, 4, 5, 5, 7)
    assert Tokens.from_usage({"cache_creation_input_tokens": 9}).cache_write_1h == 9
    assert Tokens.from_usage({"input_tokens": -5, "output_tokens": "9", "x": True}) == Tokens()


def test_the_worst_case_is_never_below_the_real_cost():
    for model in prices.PRICES:
        for prompt in (1, 50_000, 100_000, 100_001, 400_000):
            top = prices.worst_case(model, prompt, 16_000)
            for kind in ("input", "cache_write_5m", "cache_write_1h", "cache_read"):
                assert prices.cost(model, Tokens(**{kind: prompt, "output": 16_000})) <= top


# ------------------------------------------------------------------ limits


async def test_reserve_then_settle():
    store = MemoryStore()
    book, app = ledger(store)
    held = await book.reserve("r1", app, "phone", "anthropic", 9_000)
    assert spent(store, "install_phone_2026-12-25") == 9_000
    await book.settle(held, 1_234)
    await book.settle(held, 1_234)  # a repeat changes nothing
    counters = [r["spent"] for (_, k), (r, _) in store.rows.items() if not k.startswith("call_")]
    assert counters == [1_234] * 4
    assert (await book.status(app, "phone"))["day"] == {"spent": 1_234, "cap": 1_000_000}


@pytest.mark.parametrize(
    ("which", "change"),
    [
        ("install_day", {"INSTALL_DAY_USD": "0.01"}),
        ("install_month", {"INSTALL_MONTH_USD": "0.01"}),
        ("app_day", {"APP_DAY_USD": "0.01"}),
        ("provider_month", {"PROVIDER_MONTH_USD": "0.01"}),
    ],
)
async def test_each_limit_stops_a_call(which, change):
    book, app = ledger(**change)
    await book.reserve("r1", app, "phone", "anthropic", 6_000)
    with pytest.raises(CapReached) as caught:
        await book.reserve("r2", app, "phone", "anthropic", 6_000)
    assert caught.value.which == which


async def test_one_phone_does_not_use_up_anothers_limit():
    book, app = ledger(INSTALL_DAY_USD="0.01")
    await book.reserve("r1", app, "a", "anthropic", 10_000)
    await book.reserve("r2", app, "b", "anthropic", 10_000)


async def test_calls_made_at_once_cannot_pass_the_limit():
    store = MemoryStore()
    book, app = ledger(store, INSTALL_DAY_USD="0.01")

    async def one(n: int) -> bool:
        try:
            await book.reserve(f"r{n}", app, "phone", "anthropic", 1_000)
            return True
        except (CapReached, StoreError):  # refused either way
            return False

    passed = sum(await asyncio.gather(*(one(n) for n in range(30))))
    assert passed <= 10
    assert spent(store, "install_phone_2026-12-25") == passed * 1_000


async def test_a_call_over_midnight_settles_on_the_day_it_began():
    clock = [NOW]
    store = MemoryStore()
    book, app = ledger(store, now=lambda: clock[0])
    held = await book.reserve("r1", app, "phone", "anthropic", 5_000)
    clock[0] = datetime(2027, 1, 1, tzinfo=UTC)
    await book.settle(held, 100)
    assert spent(store, "install_phone_2026-12-25") == 100
    assert (await book.status(app, "phone"))["day"]["spent"] == 0


async def test_a_reservation_whose_answer_was_lost_counts_once():
    class Lossy(MemoryStore):
        async def commit(self, partition, writes):
            await super().commit(partition, writes)
            raise Conflict  # what the client sees after sending the step twice

    store = Lossy()
    book, app = ledger(store)
    await book.reserve("r1", app, "phone", "anthropic", 5_000)
    assert spent(store, "install_phone_2026-12-25") == 5_000


async def test_a_store_that_fails_refuses_the_call():
    class Broken(MemoryStore):
        async def commit(self, partition, writes):
            raise StoreError

    book, app = ledger(Broken())
    with pytest.raises(StoreError):
        await book.reserve("r1", app, "phone", "anthropic", 1)
