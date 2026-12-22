"""Token pricing for LLM calls.

Prices live in `config/llm_prices.yaml` (USD per million tokens) and are loaded through
`Settings.llm_prices_path`.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import yaml

from talent_radar.config import ConfigError

_MILLION = Decimal("1000000")
_COST_QUANTUM = Decimal("0.000001")
_DEFAULT_CACHE_WRITE_MULTIPLIER = Decimal("1.25")


@dataclass(frozen=True)
class ModelPrice:
    """List prices for one model, in USD per million tokens."""

    input: Decimal
    output: Decimal
    cached_input: Decimal
    cache_write: Decimal


@dataclass(frozen=True)
class PriceTable:
    """Lookup table of `ModelPrice` values keyed by provider model ID."""

    models: dict[str, ModelPrice]

    def price_for(self, model: str) -> ModelPrice:
        try:
            return self.models[model]
        except KeyError:
            known = ", ".join(sorted(self.models)) or "(none)"
            raise ConfigError(
                f"No price configured for model {model!r}. "
                f"Add it to config/llm_prices.yaml. Known models: {known}."
            ) from None


def load_price_table(path: Path) -> PriceTable:
    """Load and validate the YAML price table."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"LLM price table not found: {path}") from None
    except yaml.YAMLError as error:
        raise ConfigError(f"{path.name}: invalid YAML: {error}") from None

    entries = data.get("models") if isinstance(data, dict) else None
    if not isinstance(entries, dict) or not entries:
        raise ConfigError(f"{path.name}: expected a top-level 'models:' mapping")

    models: dict[str, ModelPrice] = {}
    for model, raw in entries.items():
        if not isinstance(model, str) or not model:
            raise ConfigError(f"{path.name}: model IDs must be non-empty strings")
        if not isinstance(raw, dict):
            raise ConfigError(f"{path.name}: model {model!r}: expected a mapping of prices")
        try:
            input_price = _as_price(raw["input"], model, "input")
            models[model] = ModelPrice(
                input=input_price,
                output=_as_price(raw["output"], model, "output"),
                cached_input=_as_price(raw.get("cached_input", input_price), model, "cached_input"),
                cache_write=_as_price(
                    raw.get("cache_write", input_price * _DEFAULT_CACHE_WRITE_MULTIPLIER),
                    model,
                    "cache_write",
                ),
            )
        except KeyError as error:
            raise ConfigError(
                f"{path.name}: model {model!r}: missing price field {error.args[0]!r}"
            ) from None
    return PriceTable(models=models)


def compute_cost(
    price: ModelPrice,
    *,
    tokens_in: int,
    tokens_out: int,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Decimal:
    """USD cost for one call, rounded to 6 decimal places to match `llm_calls.cost_usd`.

    `tokens_in` is all input. `cached_tokens` (read from the cache) and `cache_write_tokens`
    (written to it) are subsets billed at their own rates; the rest is standard input.
    """
    if min(tokens_in, tokens_out, cached_tokens, cache_write_tokens) < 0:
        raise ValueError("token counts must be >= 0")
    if cached_tokens + cache_write_tokens > tokens_in:
        raise ValueError("cached_tokens + cache_write_tokens cannot exceed tokens_in")

    uncached_in = tokens_in - cached_tokens - cache_write_tokens
    raw = (
        Decimal(uncached_in) * price.input
        + Decimal(cached_tokens) * price.cached_input
        + Decimal(cache_write_tokens) * price.cache_write
        + Decimal(tokens_out) * price.output
    ) / _MILLION
    return raw.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP)


def _as_price(value: object, model: str, field: str) -> Decimal:
    try:
        price = Decimal(str(value))
    except Exception:
        raise ConfigError(f"model {model!r}: {field} must be a number") from None
    if price < 0:
        raise ConfigError(f"model {model!r}: {field} must be >= 0")
    return price
