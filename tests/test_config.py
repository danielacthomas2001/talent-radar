from pathlib import Path

import pytest

from talent_radar.config import (
    ConfigError,
    Settings,
    find_project_root,
    load_companies,
    load_settings,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DB_URL = "postgresql+psycopg://u:p@localhost:5432/db"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [*Settings.model_fields, "project_root"]:
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway project root, selected through PROJECT_ROOT."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    return tmp_path


def write_env(project: Path, text: str) -> None:
    (project / ".env").write_text(text)


# --- Settings ---


def test_missing_database_url_names_the_variable(project: Path) -> None:
    with pytest.raises(ConfigError, match="Missing required setting\\(s\\): DATABASE_URL"):
        load_settings()


def test_empty_database_url_counts_as_missing(project: Path) -> None:
    write_env(project, "DATABASE_URL=\n")
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        load_settings()


def test_invalid_value_names_the_variable(project: Path) -> None:
    write_env(project, f"DATABASE_URL={DB_URL}\nLLM_PROVIDER=gemini\n")
    with pytest.raises(ConfigError, match="Invalid setting\\(s\\): LLM_PROVIDER"):
        load_settings()


def test_reads_env_file_from_project_root(project: Path) -> None:
    write_env(project, f"DATABASE_URL={DB_URL}\nLLM_API_KEY=sk-test\nMAX_DAILY_COST_USD=2.5\n")
    settings = load_settings()

    assert settings.database_url == DB_URL
    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "sk-test"
    assert settings.max_daily_cost_usd == 2.5
    assert settings.project_root == project


def test_environment_overrides_env_file(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_env(project, f"DATABASE_URL={DB_URL}\n")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://other/db")
    assert load_settings().database_url == "postgresql+psycopg://other/db"


def test_defaults(project: Path) -> None:
    write_env(project, f"DATABASE_URL={DB_URL}\n")
    settings = load_settings()

    assert settings.max_daily_cost_usd == 1.0
    assert settings.llm_provider == "anthropic"
    assert settings.digest_channel == "email"
    assert settings.llm_api_key is None
    assert not hasattr(settings, "backfill_days")


def test_secrets_are_hidden_in_repr(project: Path) -> None:
    write_env(project, f"DATABASE_URL={DB_URL}\nLLM_API_KEY=sk-secret\n")
    assert "sk-secret" not in repr(load_settings())


def test_unset_stage_model_falls_back_to_default(project: Path) -> None:
    write_env(project, f"DATABASE_URL={DB_URL}\nLLM_MODEL_DEFAULT=cheap\nLLM_MODEL_TAILOR=strong\n")
    settings = load_settings()

    assert settings.model_for_stage("tailor") == "strong"
    assert settings.model_for_stage("extract") == "cheap"
    assert settings.model_for_stage("assess") == "cheap"
    assert settings.model_for_stage("verify") == "cheap"


def test_stage_model_without_default_raises(project: Path) -> None:
    write_env(project, f"DATABASE_URL={DB_URL}\n")
    with pytest.raises(ConfigError, match="LLM_MODEL_ASSESS or LLM_MODEL_DEFAULT"):
        load_settings().model_for_stage("assess")


# --- Paths ---


def test_find_project_root_from_nested_directory(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert find_project_root(nested) == tmp_path


@pytest.mark.parametrize("cwd", [REPO_ROOT / "src" / "talent_radar", REPO_ROOT / "tests"])
def test_paths_resolve_from_a_subdirectory(monkeypatch: pytest.MonkeyPatch, cwd: Path) -> None:
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    monkeypatch.chdir(cwd)
    settings = load_settings(env_file=Path("/nonexistent/.env"))

    assert settings.project_root == REPO_ROOT
    assert settings.config_dir == REPO_ROOT / "config"
    assert settings.profile_dir == REPO_ROOT / "profile"
    assert settings.prompts_dir == REPO_ROOT / "prompts"
    assert settings.output_dir == REPO_ROOT / "output"
    assert settings.evals_dir == REPO_ROOT / "evals"
    assert settings.companies_path.is_file()
    assert settings.llm_prices_path.is_file()
    assert settings.resolved_profile_path == REPO_ROOT / "profile" / "experience_bank.yaml"


def test_absolute_profile_path_is_kept(project: Path, tmp_path: Path) -> None:
    profile = tmp_path / "elsewhere" / "bank.yaml"
    write_env(project, f"DATABASE_URL={DB_URL}\nPROFILE_PATH={profile}\n")
    assert load_settings().resolved_profile_path == profile


# --- Company watchlist ---


def write_companies(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "companies.yaml"
    path.write_text(text)
    return path


def test_committed_watchlist_is_valid() -> None:
    companies = load_companies(REPO_ROOT / "config" / "companies.yaml")
    assert len(companies) >= 2


def test_valid_watchlist(tmp_path: Path) -> None:
    path = write_companies(
        tmp_path,
        """
companies:
  - name: Acme
    ats_type: ashby
    ats_slug: acme
    careers_url: https://acme.example/careers
  - name: Globex
    ats_type: greenhouse
    ats_slug: globex
    careers_url: https://globex.example/jobs
    notes: hiring AI engineers
    priority: 200
""",
    )
    acme, globex = load_companies(path)

    assert acme.ats_type == "ashby"
    assert acme.notes is None
    assert acme.priority is None
    assert globex.notes == "hiring AI engineers"
    assert globex.priority == 200


def test_invalid_ats_type_names_the_company(tmp_path: Path) -> None:
    path = write_companies(
        tmp_path,
        """
companies:
  - name: Initech
    ats_type: workday
    ats_slug: initech
    careers_url: https://initech.example
""",
    )
    with pytest.raises(ConfigError, match="company 'Initech'.*ats_type"):
        load_companies(path)


def test_missing_field_names_the_company(tmp_path: Path) -> None:
    path = write_companies(
        tmp_path,
        """
companies:
  - name: Hooli
    ats_type: lever
    careers_url: https://hooli.example
""",
    )
    with pytest.raises(ConfigError, match="company 'Hooli'.*ats_slug"):
        load_companies(path)


def test_unknown_field_is_rejected(tmp_path: Path) -> None:
    path = write_companies(
        tmp_path,
        """
companies:
  - name: Hooli
    ats_type: lever
    ats_slug: hooli
    careers_url: https://hooli.example
    atstype: lever
""",
    )
    with pytest.raises(ConfigError, match="atstype"):
        load_companies(path)


def test_entry_without_name_is_identified_by_position(tmp_path: Path) -> None:
    path = write_companies(tmp_path, "companies:\n  - ats_type: lever\n")
    with pytest.raises(ConfigError, match="entry 1"):
        load_companies(path)


@pytest.mark.parametrize("text", ["", "- just a list\n", "companies: nope\n"])
def test_wrong_top_level_shape(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError, match="top-level 'companies:' list"):
        load_companies(write_companies(tmp_path, text))


def test_missing_watchlist_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_companies(tmp_path / "missing.yaml")
