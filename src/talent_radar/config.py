"""Settings (from `.env` and the environment) and the seed company watchlist.

`config/companies.yaml` is the hand-curated **seed / pinned** list. After import (S2.5),
the DB `companies` table is the runtime source of truth. Data files under `config/`,
`profile/`, `prompts/` etc. are always located through the paths on `Settings`, so
commands work from any directory.
"""

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

Stage = Literal["extract", "assess", "tailor", "verify"]
LLMProvider = Literal["anthropic", "openai"]
ATSType = Literal["greenhouse", "lever", "ashby"]


class ConfigError(Exception):
    """Settings or the company watchlist are missing or invalid."""


def find_project_root(start: Path | None = None) -> Path:
    """Return the nearest directory at or above `start` that contains `pyproject.toml`.

    Without `start`, searches upward from this package first, then from the current directory.
    """
    starts = [start] if start else [Path(__file__).resolve().parent, Path.cwd()]
    for begin in starts:
        for directory in [begin.resolve(), *begin.resolve().parents]:
            if (directory / "pyproject.toml").is_file():
                return directory
    raise ConfigError(
        "Could not find the project root (a directory containing pyproject.toml). "
        "Set PROJECT_ROOT in the environment."
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    database_url: str
    test_database_url: str | None = None

    project_root: Path = Field(default_factory=find_project_root)
    profile_path: Path = Path("profile/experience_bank.yaml")

    llm_provider: LLMProvider = "anthropic"
    llm_api_key: SecretStr | None = None
    llm_model_default: str | None = None
    llm_model_extract: str | None = None
    llm_model_assess: str | None = None
    llm_model_tailor: str | None = None
    llm_model_verify: str | None = None
    llm_verify_provider: LLMProvider | None = None
    llm_verify_api_key: SecretStr | None = None

    embedding_model: str | None = None
    max_daily_cost_usd: float = Field(default=1.0, ge=0)
    score_concurrency: int = Field(default=5, ge=1, le=20)

    digest_channel: Literal["email", "webhook", "both"] = "email"
    digest_to: str | None = None
    digest_top_n: int = Field(default=10, ge=1)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    webhook_url: SecretStr | None = None

    # Optional HTTP knobs for source adapters (S2.1). Cache is off unless a directory is set.
    http_timeout_seconds: float = Field(default=30.0, gt=0)
    http_min_host_delay_seconds: float = Field(default=1.0, ge=0)
    http_cache_dir: Path | None = None

    @property
    def config_dir(self) -> Path:
        return self.project_root / "config"

    @property
    def resolved_http_cache_dir(self) -> Path | None:
        """Absolute HTTP cache directory, or None when caching is disabled."""
        if self.http_cache_dir is None:
            return None
        if self.http_cache_dir.is_absolute():
            return self.http_cache_dir
        return self.project_root / self.http_cache_dir

    @property
    def profile_dir(self) -> Path:
        return self.project_root / "profile"

    @property
    def base_resume_path(self) -> Path:
        return self.profile_dir / "base_resume.yaml"

    @property
    def prompts_dir(self) -> Path:
        return self.project_root / "prompts"

    @property
    def output_dir(self) -> Path:
        return self.project_root / "output"

    @property
    def evals_dir(self) -> Path:
        return self.project_root / "evals"

    @property
    def companies_path(self) -> Path:
        return self.config_dir / "companies.yaml"

    @property
    def discovery_sources_dir(self) -> Path:
        return self.config_dir / "discovery_sources"

    @property
    def llm_prices_path(self) -> Path:
        return self.config_dir / "llm_prices.yaml"

    @property
    def resolved_profile_path(self) -> Path:
        """`PROFILE_PATH`, with relative paths taken from the project root."""
        if self.profile_path.is_absolute():
            return self.profile_path
        return self.project_root / self.profile_path

    def model_for_stage(self, stage: Stage) -> str:
        """The stage's `LLM_MODEL_<STAGE>` override, falling back to `LLM_MODEL_DEFAULT`."""
        model = getattr(self, f"llm_model_{stage}") or self.llm_model_default
        if not model:
            raise ConfigError(
                f"No model configured for stage '{stage}'. "
                f"Set LLM_MODEL_{stage.upper()} or LLM_MODEL_DEFAULT in .env."
            )
        return model


def _format_settings_error(error: ValidationError) -> str:
    missing = [str(e["loc"][0]).upper() for e in error.errors() if e["type"] == "missing"]
    invalid = [
        f"{str(e['loc'][0]).upper()}: {e['msg']}" for e in error.errors() if e["type"] != "missing"
    ]
    parts = []
    if missing:
        parts.append(f"Missing required setting(s): {', '.join(missing)}.")
    if invalid:
        parts.append(f"Invalid setting(s): {'; '.join(invalid)}.")
    parts.append("Set them in .env (see .env.example).")
    return " ".join(parts)


def load_settings(env_file: Path | None = None) -> Settings:
    """Build settings from the environment and `env_file` (default: `<project root>/.env`).

    `PROJECT_ROOT` is read from the process environment, since it decides where `.env` is.
    """
    if env_file is None:
        root_override = os.environ.get("PROJECT_ROOT")
        root = Path(root_override) if root_override else find_project_root()
        env_file = root / ".env"
    try:
        return Settings(_env_file=env_file)
    except ValidationError as error:
        raise ConfigError(_format_settings_error(error)) from None


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings, loaded once."""
    return load_settings()


class Company(BaseModel):
    """One entry in the seed / pinned YAML list (`config/companies.yaml`)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    ats_type: ATSType
    ats_slug: str = Field(min_length=1)
    careers_url: str = Field(min_length=1)
    notes: str | None = None
    priority: int | None = None


def load_companies(path: Path) -> list[Company]:
    """Load and validate the seed / pinned watchlist YAML (a top-level `companies:` list)."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"Company watchlist not found: {path}") from None
    except yaml.YAMLError as error:
        raise ConfigError(f"{path.name}: invalid YAML: {error}") from None

    entries = data.get("companies") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ConfigError(f"{path.name}: expected a top-level 'companies:' list")

    companies = []
    for index, entry in enumerate(entries, start=1):
        label = f"entry {index}"
        if isinstance(entry, dict) and entry.get("name"):
            label = f"company '{entry['name']}' ({label})"
        try:
            companies.append(Company.model_validate(entry))
        except ValidationError as error:
            details = "; ".join(
                f"{'.'.join(str(part) for part in e['loc']) or 'entry'}: {e['msg']}"
                for e in error.errors()
            )
            raise ConfigError(f"{path.name}: {label}: {details}") from None
    return companies
