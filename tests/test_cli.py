import logging
from collections.abc import Iterator

import pytest
from typer.testing import CliRunner

from talent_radar.cli import app

COMMANDS = [
    "ingest",
    "score",
    "digest",
    "run",
    "shortlist",
    "tailor",
    "review",
    "mark-applied",
    "label",
    "eval",
    "stats",
]

runner = CliRunner()


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    yield
    root.handlers, root.level = saved_handlers, saved_level


def test_help_lists_all_commands() -> None:
    result = runner.invoke(app, ["--help"], env={"COLUMNS": "200"})

    assert result.exit_code == 0
    for command in COMMANDS:
        assert command in result.output


@pytest.mark.parametrize("command", COMMANDS)
def test_stub_commands_print_not_implemented(command: str) -> None:
    result = runner.invoke(app, [command])

    assert result.exit_code == 0
    assert "not implemented" in result.output


def test_verbose_flag_is_accepted() -> None:
    result = runner.invoke(app, ["--verbose", "stats"])

    assert result.exit_code == 0
