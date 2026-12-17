from pathlib import Path

import pytest

import talent_radar

CONFTEST = Path(__file__).parent / "conftest.py"

LIVE_TEST = """
import pytest

@pytest.mark.live
def test_live():
    pass
"""


def test_package_imports() -> None:
    assert talent_radar.__name__ == "talent_radar"


def test_live_tests_skipped_by_default(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makepyfile(LIVE_TEST)
    pytester.makeini("[pytest]\nmarkers =\n    live: live test\n")

    pytester.runpytest().assert_outcomes(skipped=1)


def test_live_tests_run_with_flag(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makepyfile(LIVE_TEST)
    pytester.makeini("[pytest]\nmarkers =\n    live: live test\n")

    pytester.runpytest("--run-live").assert_outcomes(passed=1)


DB_TEST = """
import pytest

@pytest.mark.db
def test_db(db_session):
    pass
"""

UNCONFIGURED_DB = [
    pytest.param({}, id="no-settings"),
    pytest.param({"DATABASE_URL": "postgresql+psycopg://u:p@localhost/db"}, id="no-test-url"),
]


@pytest.fixture
def unconfigured_db_project(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> pytest.Pytester:
    """A pytester project whose settings have no TEST_DATABASE_URL (and no .env file)."""
    monkeypatch.setenv("PROJECT_ROOT", str(pytester.path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    for name, value in request.param.items():
        monkeypatch.setenv(name, value)
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makepyfile(DB_TEST)
    pytester.makeini("[pytest]\nmarkers =\n    db: db test\n")
    return pytester


@pytest.mark.parametrize("unconfigured_db_project", UNCONFIGURED_DB, indirect=True)
def test_unconfigured_db_tests_are_skipped(unconfigured_db_project: pytest.Pytester) -> None:
    unconfigured_db_project.runpytest().assert_outcomes(skipped=1)


@pytest.mark.parametrize("unconfigured_db_project", UNCONFIGURED_DB, indirect=True)
def test_unconfigured_db_tests_fail_with_require_db(
    unconfigured_db_project: pytest.Pytester,
) -> None:
    unconfigured_db_project.runpytest("--require-db").assert_outcomes(errors=1)
