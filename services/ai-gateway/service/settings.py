"""The gateway's own settings, read from environment variables.

Nothing about the owner is written in the code: the apps' Apple identities and
the storage account arrive as settings. A setting that is missing or wrong is
reported by name only, never by value (providers.ConfigError).

GATEWAY_APPS is JSON, one entry per app:

    {"play": {"app_id": "TEAMID1234.com.example.play", "models": ["play-planner"]}}

    app_id            Apple team ID, a dot, and the bundle ID
    models            the logical model names this app may ask for
    day_usd           optional: this app's daily limit in dollars
    trace_experiment  optional: its MLflow experiment ID

With GATEWAY_APPS unset the gateway is switched off and its paths answer 404.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .prices import PRICES
from .providers import ConfigError, FoundryConfig, OpenAIConfig, split_model

# Each logical name maps to ANTHROPIC_MODEL unless GATEWAY_MODELS (JSON,
# {"logical name": "model"}) says otherwise. Either can name any model with a
# price, from any lab (prices.py). The first setting is named for Anthropic
# because Claude was the only choice when it was made.
LOGICAL = re.compile(r"[a-z][a-z0-9-]{0,39}")
_APP_NAME = re.compile(r"[a-z][a-z0-9-]{0,29}")
_APP_ID = re.compile(r"[A-Z0-9]{10}\.[A-Za-z0-9.-]{1,155}")
_ACCOUNT = re.compile(r"[a-z0-9]{3,24}")
_TABLE = re.compile(r"[A-Za-z][A-Za-z0-9]{2,62}")
_EXPERIMENT = re.compile(r"[0-9]{1,32}")

MICROS = 1_000_000


@dataclass(frozen=True)
class App:
    name: str
    app_id: str
    models: frozenset[str]
    day_cap: int  # micro-dollars
    experiment: str | None


@dataclass(frozen=True)
class Settings:
    apps: dict[str, App]
    models: dict[str, str]
    storage_account: str
    table: str
    install_day_cap: int
    install_month_cap: int
    provider_month_cap: int
    new_installs_per_day: int
    max_output_tokens: int
    max_body_bytes: int

    @property
    def labs(self) -> set[str]:
        """The labs that the chosen models come from."""
        return {split_model(model)[0] for model in self.models.values()}

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings | None:
        """None when the gateway is switched off."""
        if not env.get("GATEWAY_APPS"):
            return None
        required = ["ANTHROPIC_MODEL", "SPEND_STORAGE_ACCOUNT", "SPEND_TABLE"]
        missing = [name for name in required if not env.get(name)]
        if missing:
            raise ConfigError(missing)
        invalid: list[str] = []

        def micros(name: str, default: str) -> int:
            value = _usd(env.get(name) or default)
            if value is None:
                invalid.append(name)
                return 0
            return value

        def whole(name: str, default: int, highest: int) -> int:
            text = env.get(name) or str(default)
            if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= highest:
                invalid.append(name)
                return default
            return int(text)

        app_day = micros("APP_DAY_USD", "5")
        apps = _apps(env["GATEWAY_APPS"], app_day, env.get("DATABRICKS_TRACE_EXPERIMENT_ID"))
        if not apps:
            invalid.append("GATEWAY_APPS")
        logical = {name for app in apps.values() for name in app.models}
        models = dict.fromkeys(logical, env["ANTHROPIC_MODEL"])
        overrides = _json_object(env.get("GATEWAY_MODELS") or "{}")
        if overrides is None or not all(
            name in models and isinstance(model, str) for name, model in overrides.items()
        ):
            invalid.append("GATEWAY_MODELS")
        else:
            models.update(overrides)
        # A model with no price cannot be charged for, so it cannot be used.
        if env["ANTHROPIC_MODEL"] not in PRICES:
            invalid.append("ANTHROPIC_MODEL")
        elif any(model not in PRICES for model in models.values()):
            invalid.append("GATEWAY_MODELS")
        # Better found now than by the first person who asks.
        labs = {split_model(model)[0] for model in models.values() if isinstance(model, str)}
        if "openai" in labs:
            OpenAIConfig.from_env(env)
        if "foundry" in labs:
            FoundryConfig.from_env(env)
        if not _ACCOUNT.fullmatch(env["SPEND_STORAGE_ACCOUNT"]):
            invalid.append("SPEND_STORAGE_ACCOUNT")
        if not _TABLE.fullmatch(env["SPEND_TABLE"]):
            invalid.append("SPEND_TABLE")
        settings = cls(
            apps=apps,
            models=models,
            storage_account=env["SPEND_STORAGE_ACCOUNT"],
            table=env["SPEND_TABLE"],
            install_day_cap=micros("INSTALL_DAY_USD", "1"),
            install_month_cap=micros("INSTALL_MONTH_USD", "10"),
            # Below the US$100 limit set at the lab, so ours acts first.
            provider_month_cap=micros("PROVIDER_MONTH_USD", "90"),
            new_installs_per_day=whole("NEW_INSTALLS_PER_DAY", 20, 10_000),
            max_output_tokens=whole("MAX_OUTPUT_TOKENS", 16_000, 128_000),
            max_body_bytes=whole("MAX_BODY_BYTES", 8_000_000, 32_000_000),
        )
        if invalid:
            raise ConfigError([], sorted(set(invalid)))
        return settings


def _usd(text: Any) -> int | None:
    try:
        value = Decimal(str(text))
    except InvalidOperation:
        return None
    # The first test is false for NaN and infinity too.
    if not value.is_finite() or not 0 < value <= 2000:
        return None
    return int(value * MICROS)


def _json_object(text: str) -> dict[str, Any] | None:
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _apps(text: str, default_day_cap: int, default_experiment: str | None) -> dict[str, App]:
    """The registry, or an empty one when anything in it is wrong."""
    apps: dict[str, App] = {}
    for name, entry in (_json_object(text) or {}).items():
        if not _APP_NAME.fullmatch(name) or not isinstance(entry, dict):
            return {}
        if set(entry) - {"app_id", "models", "day_usd", "trace_experiment"}:
            return {}
        app_id, models = entry.get("app_id"), entry.get("models")
        if not isinstance(app_id, str) or not _APP_ID.fullmatch(app_id):
            return {}
        if not isinstance(models, list) or not models:
            return {}
        if not all(isinstance(m, str) and LOGICAL.fullmatch(m) for m in models):
            return {}
        day_cap = _usd(entry["day_usd"]) if "day_usd" in entry else default_day_cap
        experiment = entry.get("trace_experiment", default_experiment) or None
        if day_cap is None:
            return {}
        if experiment is not None and not _EXPERIMENT.fullmatch(str(experiment)):
            return {}
        apps[name] = App(
            name, app_id, frozenset(models), day_cap, str(experiment) if experiment else None
        )
    if len({app.app_id for app in apps.values()}) != len(apps):
        return {}
    return apps
