"""What a call costs, and the most it could cost.

Prices are whole nano-dollars per token (US$1 per million tokens = 1,000), so
no sum is ever done with fractions. Results are whole micro-dollars, rounded up.

A Claude model goes by its own name. One from another lab has the lab in front:
openai/<model>, or foundry/<name of the deployment in foundry/>.

Sources: Anthropic's "Pricing" page, "Model pricing" and "Long context
pricing", read 25 December 2026. OpenAI's "Pricing" page, standard processing,
and for Foundry Microsoft's public price list for global deployments in East US
2, both read 26 December 2026. Check them when adding a model: a wrong price
here means the caps count wrong.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Rates:
    input: int
    cache_write_5m: int
    cache_write_1h: int
    cache_read: int
    output: int


@dataclass(frozen=True)
class Price:
    rates: Rates
    # Some models charge more for a long prompt: over `threshold` input tokens,
    # cache reads and writes included, every token costs the `long` rate.
    long: Rates | None = None
    threshold: int = 0

    def at(self, prompt_tokens: int) -> Rates:
        if self.long is not None and prompt_tokens > self.threshold:
            return self.long
        return self.rates


def _gpt(input: int, cache_write: int, cache_read: int, output: int) -> Rates:
    """OpenAI's cache lasts 30 minutes, or 12 hours at twice the price. The
    gateway never asks for the 12 hours, so there is one price for writing."""
    return Rates(input, cache_write, cache_write, cache_read, output)


# OpenAI's own limit for a long prompt, for every model below that has one.
_LONG = 272_000

PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(
        Rates(100, 125, 200, 10, 500), long=Rates(500, 625, 1000, 50, 2500), threshold=100_000
    ),
    "claude-sonnet-5-6": Price(Rates(2000, 2500, 4000, 100, 10_000)),
    "claude-opus-5-6": Price(Rates(4000, 5000, 8000, 200, 20_000)),
    "openai/gpt-6-luna": Price(_gpt(100, 125, 10, 500), _gpt(200, 250, 20, 750), _LONG),
    "openai/gpt-6.1-terra": Price(_gpt(1000, 1250, 50, 5000), _gpt(2000, 2500, 100, 7500), _LONG),
    "openai/gpt-6.2-sol": Price(_gpt(2000, 2500, 100, 10_000), _gpt(4000, 5000, 200, 15_000), _LONG),
    "openai/gpt-6.3-astra": Price(
        _gpt(8000, 10_000, 400, 40_000), _gpt(16_000, 20_000, 800, 60_000), _LONG
    ),
    # No price for writing to the cache is listed, so it counts as plain input.
    "openai/gpt-5.4-mini": Price(_gpt(750, 750, 75, 4500)),
    "foundry/gpt-5.4-mini": Price(_gpt(750, 750, 75, 4500)),
}


def _micros(nanos: int) -> int:
    return -(-nanos // 1000)


def worst_case(model: str, prompt_tokens: int, output_tokens: int) -> int:
    """The most a call can cost: the whole prompt written to the dearest cache,
    and every allowed output token used (thinking counts as output)."""
    rates = PRICES[model].at(prompt_tokens)
    return _micros(prompt_tokens * rates.cache_write_1h + output_tokens * rates.output)


def _count(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 0


@dataclass(frozen=True)
class Tokens:
    input: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0
    output: int = 0

    @property
    def prompt(self) -> int:
        return self.input + self.cache_write_5m + self.cache_write_1h + self.cache_read

    @classmethod
    def from_usage(cls, usage: dict[str, Any]) -> Tokens:
        """Read Anthropic's `usage`. Cache writes with no split between the two
        kinds are counted as the dearer one."""
        written = _count(usage.get("cache_creation_input_tokens"))
        split = usage.get("cache_creation")
        short = _count(split.get("ephemeral_5m_input_tokens")) if isinstance(split, dict) else 0
        short = min(short, written)
        return cls(
            input=_count(usage.get("input_tokens")),
            cache_write_5m=short,
            cache_write_1h=written - short,
            cache_read=_count(usage.get("cache_read_input_tokens")),
            output=_count(usage.get("output_tokens")),
        )


def cost(model: str, tokens: Tokens) -> int:
    rates = PRICES[model].at(tokens.prompt)
    return _micros(
        tokens.input * rates.input
        + tokens.cache_write_5m * rates.cache_write_5m
        + tokens.cache_write_1h * rates.cache_write_1h
        + tokens.cache_read * rates.cache_read
        + tokens.output * rates.output
    )
