"""Load versioned prompt files from `prompts/`.

Files are named `<name>_v<N>.md` and start with YAML front matter (`name`, `version`,
`description`). The body may contain `{placeholders}` filled in by `LoadedPrompt.render`.
Real prompt text is written in later stories; this module only loads and versions files.
Literal braces in a prompt body must be escaped as `{{` and `}}`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from string import Formatter

import yaml

from talent_radar.config import ConfigError, get_settings

_FILENAME = re.compile(r"^(?P<name>[A-Za-z0-9_]+)_v(?P<version>[1-9][0-9]*)\.md$")
_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)


class PromptError(ConfigError):
    """A prompt file is missing, malformed, or cannot be rendered."""


@dataclass(frozen=True)
class LoadedPrompt:
    """One prompt file, with front matter stripped from `text`."""

    name: str
    version: int
    description: str
    text: str

    @property
    def prompt_version(self) -> str:
        """Stable ID stored on assessments and `llm_calls`, e.g. `assess_v1`."""
        return f"{self.name}_v{self.version}"

    def render(self, **values: object) -> str:
        """Fill `{placeholders}`. Missing names raise `PromptError`."""
        needed = _placeholder_names(self.text)
        missing = sorted(needed - values.keys())
        if missing:
            raise PromptError(
                f"Missing placeholder value(s) for prompt {self.prompt_version}: "
                + ", ".join(missing)
            )
        try:
            return self.text.format(**values)
        except (KeyError, ValueError, IndexError) as error:
            raise PromptError(f"Could not render prompt {self.prompt_version}: {error}") from error


def load_prompt(
    name: str,
    version: int | None = None,
    *,
    prompts_dir: Path | None = None,
) -> LoadedPrompt:
    """Load `prompts/<name>_v<N>.md`. `version=None` selects the latest N."""
    directory = prompts_dir if prompts_dir is not None else get_settings().prompts_dir
    if not directory.is_dir():
        raise PromptError(f"Prompts directory not found: {directory}")

    available = _versions_for(directory, name)
    if not available:
        raise PromptError(f"No prompt files found for {name!r} in {directory}")

    chosen = max(available) if version is None else version
    if chosen not in available:
        known = ", ".join(f"v{item}" for item in available)
        raise PromptError(f"Prompt {name!r} has no version {chosen}. Available: {known}.")

    path = directory / f"{name}_v{chosen}.md"
    return _read_prompt(path, expected_name=name, expected_version=chosen)


def _versions_for(directory: Path, name: str) -> list[int]:
    versions: list[int] = []
    for path in directory.iterdir():
        match = _FILENAME.match(path.name)
        if match and match.group("name") == name:
            versions.append(int(match.group("version")))
    return sorted(versions)


def _read_prompt(path: Path, *, expected_name: str, expected_version: int) -> LoadedPrompt:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PromptError(f"Prompt file not found: {path}") from None

    match = _FRONT_MATTER.match(raw)
    if match is None:
        raise PromptError(f"{path.name}: expected YAML front matter delimited by ---")

    try:
        meta = yaml.safe_load(match.group(1))
    except yaml.YAMLError as error:
        raise PromptError(f"{path.name}: invalid front matter: {error}") from None
    if not isinstance(meta, dict):
        raise PromptError(f"{path.name}: front matter must be a mapping")

    for field in ("name", "version", "description"):
        if field not in meta:
            raise PromptError(f"{path.name}: front matter missing {field!r}")

    name = meta["name"]
    version = meta["version"]
    description = meta["description"]
    if name != expected_name:
        raise PromptError(
            f"{path.name}: front matter name {name!r} does not match filename {expected_name!r}"
        )
    if version != expected_version:
        raise PromptError(
            f"{path.name}: front matter version {version!r} "
            f"does not match filename v{expected_version}"
        )
    if not isinstance(description, str) or not description.strip():
        raise PromptError(f"{path.name}: front matter description must be a non-empty string")

    body = match.group(2)
    if not body.strip():
        raise PromptError(f"{path.name}: prompt body is empty")
    return LoadedPrompt(
        name=expected_name,
        version=expected_version,
        description=description.strip(),
        text=body,
    )


def _placeholder_names(text: str) -> set[str]:
    names: set[str] = set()
    try:
        parsed = list(Formatter().parse(text))
    except ValueError as error:
        raise PromptError(f"Invalid placeholder syntax: {error}") from error
    for _, field_name, _, _ in parsed:
        if field_name is None:
            continue
        if field_name == "":
            raise PromptError("Positional placeholders (`{}`) are not supported")
        names.add(field_name.split(".", 1)[0].split("[", 1)[0])
    return names
