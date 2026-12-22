"""Price table loading and token cost math."""

from decimal import Decimal
from pathlib import Path

import pytest

from talent_radar.config import ConfigError
from talent_radar.llm.cost import compute_cost, load_price_table

REPO_ROOT = Path(__file__).resolve().parents[1]
PRICES = REPO_ROOT / "config" / "llm_prices.yaml"


def test_committed_price_table_loads() -> None:
    table = load_price_table(PRICES)
    haiku = table.price_for("claude-haiku-5-5")
    assert haiku.input == Decimal("0.10")
    assert haiku.output == Decimal("0.50")
    sonnet = table.price_for("claude-sonnet-5-6")
    assert sonnet.input == Decimal("2.00")
    assert sonnet.cached_input == Decimal("0.10")


def test_unknown_model_is_an_error() -> None:
    table = load_price_table(PRICES)
    with pytest.raises(ConfigError, match="No price configured for model 'not-a-model'"):
        table.price_for("not-a-model")


def test_compute_cost_from_token_usage() -> None:
    price = load_price_table(PRICES).price_for("claude-haiku-5-5")
    # 1_000_000 input * $0.10 + 1_000_000 output * $0.50 = $0.60
    cost = compute_cost(price, tokens_in=1_000_000, tokens_out=1_000_000)
    assert cost == Decimal("0.600000")


def test_cached_tokens_use_the_cached_rate() -> None:
    price = load_price_table(PRICES).price_for("claude-haiku-5-5")
    cost = compute_cost(price, tokens_in=1_000_000, tokens_out=0, cached_tokens=1_000_000)
    assert cost == Decimal("0.010000")


def test_cache_writes_use_the_cache_write_rate() -> None:
    price = load_price_table(PRICES).price_for("claude-haiku-5-5")
    cost = compute_cost(price, tokens_in=1_000_000, tokens_out=0, cache_write_tokens=1_000_000)
    assert cost == Decimal("0.125000")


def test_cache_write_price_defaults_to_a_quarter_above_input(tmp_path: Path) -> None:
    path = tmp_path / "llm_prices.yaml"
    path.write_text('models:\n  m:\n    input: "4"\n    output: "20"\n', encoding="utf-8")
    assert load_price_table(path).price_for("m").cache_write == Decimal("5")


def test_cache_tokens_cannot_exceed_input_tokens() -> None:
    price = load_price_table(PRICES).price_for("claude-haiku-5-5")
    with pytest.raises(ValueError, match="cannot exceed"):
        compute_cost(price, tokens_in=10, tokens_out=0, cached_tokens=6, cache_write_tokens=6)


def test_missing_price_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_price_table(tmp_path / "missing.yaml")


def test_invalid_price_table(tmp_path: Path) -> None:
    path = tmp_path / "llm_prices.yaml"
    path.write_text("models: []\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="top-level 'models:' mapping"):
        load_price_table(path)
