"""S3.2: versioned prompt files and placeholder rendering."""

from pathlib import Path

import pytest

from talent_radar.llm.prompts import PromptError, load_prompt


def write_prompt(
    directory: Path,
    name: str,
    version: int,
    body: str,
    *,
    description: str = "Fixture prompt",
    front_name: str | None = None,
    front_version: int | None = None,
) -> Path:
    path = directory / f"{name}_v{version}.md"
    path.write_text(
        "---\n"
        f"name: {front_name or name}\n"
        f"version: {front_version if front_version is not None else version}\n"
        f"description: {description}\n"
        "---\n"
        f"{body}",
        encoding="utf-8",
    )
    return path


def test_load_latest_version_by_default(tmp_path: Path) -> None:
    write_prompt(tmp_path, "assess", 1, "Score {job} with v1.\n")
    write_prompt(tmp_path, "assess", 2, "Score {job} with v2.\n")
    write_prompt(tmp_path, "tailor", 9, "Ignore other prompts {job}.\n")

    prompt = load_prompt("assess", prompts_dir=tmp_path)

    assert prompt.version == 2
    assert prompt.prompt_version == "assess_v2"
    assert "v2" in prompt.text
    assert prompt.render(job="Acme") == "Score Acme with v2.\n"


def test_load_specific_version(tmp_path: Path) -> None:
    write_prompt(tmp_path, "assess", 1, "Score {job} with v1.\n")
    write_prompt(tmp_path, "assess", 2, "Score {job} with v2.\n")

    prompt = load_prompt("assess", version=1, prompts_dir=tmp_path)

    assert prompt.version == 1
    assert prompt.render(job="Acme") == "Score Acme with v1.\n"


def test_missing_placeholder_raises_clear_error(tmp_path: Path) -> None:
    write_prompt(tmp_path, "assess", 1, "Job: {job}\nProfile: {profile}\n")
    prompt = load_prompt("assess", prompts_dir=tmp_path)

    with pytest.raises(PromptError, match="Missing placeholder value\\(s\\).*profile"):
        prompt.render(job="Acme")


def test_unknown_prompt_or_version(tmp_path: Path) -> None:
    write_prompt(tmp_path, "assess", 1, "Hello {job}\n")

    with pytest.raises(PromptError, match="No prompt files found for 'tailor'"):
        load_prompt("tailor", prompts_dir=tmp_path)
    with pytest.raises(PromptError, match="no version 3"):
        load_prompt("assess", version=3, prompts_dir=tmp_path)


def test_front_matter_must_match_filename(tmp_path: Path) -> None:
    write_prompt(tmp_path, "assess", 1, "Hello {job}\n", front_version=2)

    with pytest.raises(PromptError, match="does not match filename"):
        load_prompt("assess", prompts_dir=tmp_path)


def test_missing_front_matter(tmp_path: Path) -> None:
    (tmp_path / "assess_v1.md").write_text("no front matter {job}\n", encoding="utf-8")

    with pytest.raises(PromptError, match="YAML front matter"):
        load_prompt("assess", prompts_dir=tmp_path)
