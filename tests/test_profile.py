"""S5.1: experience bank schema, loader, and lookup helpers."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from talent_radar.cli import app
from talent_radar.config import get_settings
from talent_radar.profile import (
    FactTier,
    ProfileError,
    example_profile_path,
    load_profile,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_PATH = REPO_ROOT / "profile" / "experience_bank.example.yaml"
runner = CliRunner()


def load_example_data() -> dict:
    data = yaml.safe_load(EXAMPLE_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def write_bank(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "bank.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def test_example_bank_loads() -> None:
    bank = load_profile(EXAMPLE_PATH)

    assert bank.person.name == "Alex Rivera"
    assert len(bank.experience) == 2
    assert bank.preferences.min_base_salary is None
    assert example_profile_path(REPO_ROOT / "profile") == EXAMPLE_PATH


def test_helpers_return_facts_and_skills() -> None:
    bank = load_profile(EXAMPLE_PATH)
    facts = bank.all_facts()

    assert {fact.id for fact in facts} >= {
        "northwind.api",
        "ledger.cli",
        "compiler.parser",
        "stateu.os",
    }
    api = bank.get_fact("northwind.api")
    assert api.tier == FactTier.PROFESSIONAL
    assert api.parent_id == "northwind"
    assert bank.get_fact("ledger.cli").tier == FactTier.PERSONAL
    assert bank.get_fact("compiler.parser").tier == FactTier.ACADEMIC
    assert bank.get_fact("stateu.os").tier == FactTier.ACADEMIC
    assert bank.get_skill("skill.python").name == "Python"
    assert bank.skill_tier("skill.python") == FactTier.PROFESSIONAL
    assert bank.skill_tier("skill.rust") == FactTier.ACADEMIC


def test_unknown_lookup_raises() -> None:
    bank = load_profile(EXAMPLE_PATH)

    with pytest.raises(ProfileError, match="Unknown fact id"):
        bank.get_fact("missing.fact")
    with pytest.raises(ProfileError, match="Unknown skill id"):
        bank.get_skill("skill.missing")


def test_duplicate_fact_id_is_rejected(tmp_path: Path) -> None:
    data = load_example_data()
    data["experience"][0]["facts"].append(
        {"id": "northwind.api", "text": "Repeated the API fact under the same id."}
    )

    with pytest.raises(ProfileError, match="duplicate"):
        load_profile(write_bank(tmp_path, data))


def test_malformed_fact_id_is_rejected(tmp_path: Path) -> None:
    data = load_example_data()
    data["experience"][0]["facts"][0]["id"] = "Not A Fact"

    with pytest.raises(ProfileError, match="section.slug"):
        load_profile(write_bank(tmp_path, data))


def test_fact_id_must_match_parent(tmp_path: Path) -> None:
    data = load_example_data()
    data["experience"][0]["facts"][0]["id"] = "other.api"

    with pytest.raises(ProfileError, match="must start with"):
        load_profile(write_bank(tmp_path, data))


def test_bad_dates_are_rejected(tmp_path: Path) -> None:
    data = load_example_data()
    data["experience"][0]["dates"] = "2024-03 to now"

    with pytest.raises(ProfileError, match="dates"):
        load_profile(write_bank(tmp_path, data))


def test_unknown_skill_evidence_is_rejected(tmp_path: Path) -> None:
    data = load_example_data()
    data["skills"][0]["evidence"] = ["missing.fact"]

    with pytest.raises(ProfileError, match="unknown fact id"):
        load_profile(write_bank(tmp_path, data))


def test_skill_without_evidence_is_a_warning(tmp_path: Path) -> None:
    data = load_example_data()
    data["skills"].append({"id": "skill.go", "name": "Go", "evidence": []})
    bank = load_profile(write_bank(tmp_path, data))

    assert bank.warnings() == ["skill skill.go has no evidence facts"]
    assert bank.skill_tier("skill.go") is None


def test_missing_file_says_to_copy_the_example(tmp_path: Path) -> None:
    missing = tmp_path / "missing.yaml"

    with pytest.raises(ProfileError, match="Copy .*experience_bank.example.yaml"):
        load_profile(missing, example_path=EXAMPLE_PATH)


def test_profile_check_prints_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("PROFILE_PATH", str(EXAMPLE_PATH))

    result = runner.invoke(app, ["profile", "check"])
    get_settings.cache_clear()

    assert result.exit_code == 0
    assert "profile ok" in result.output
    assert "Alex Rivera" in result.output
    assert "facts:" in result.output


def test_profile_check_reports_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("PROFILE_PATH", str(tmp_path / "missing.yaml"))

    result = runner.invoke(app, ["profile", "check"])
    get_settings.cache_clear()

    assert result.exit_code == 1
    assert "Copy" in result.output
    assert "experience_bank.example.yaml" in result.output


def test_no_test_reads_the_real_profile() -> None:
    tests_dir = Path(__file__).parent
    real_profile = "profile/" + "experience_bank.yaml"
    for path in tests_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert real_profile not in text, path.name
