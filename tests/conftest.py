from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.orm import Session

from fakes import fake_llm as fake_llm
from talent_radar.config import ConfigError, Settings, load_settings
from talent_radar.db.session import make_engine


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-live",
        action="store_true",
        default=False,
        help="Run tests marked 'live' (real network or LLM calls).",
    )
    parser.addoption(
        "--require-db",
        action="store_true",
        default=False,
        help="Fail db tests instead of skipping them when the test database isn't configured.",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-live"):
        return
    skip_live = pytest.mark.skip(reason="live test: pass --run-live to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


# --- Database ---


def create_database_if_missing(url: str) -> None:
    """Create the database named in `url`, connecting to the server's `postgres` database."""
    target = make_url(url)
    admin = create_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            exists = connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": target.database},
            )
            if not exists:
                quoted = admin.dialect.identifier_preparer.quote(target.database)
                connection.execute(text(f"CREATE DATABASE {quoted}"))
    finally:
        admin.dispose()


def make_alembic_config(settings: Settings, url: str) -> Config:
    config = Config(str(settings.project_root / "alembic.ini"))
    config.attributes["database_url"] = url
    config.attributes["configure_logger"] = False
    return config


def migrate(settings: Settings, url: str) -> None:
    command.upgrade(make_alembic_config(settings, url), "head")


@pytest.fixture(scope="session")
def db_engine(request: pytest.FixtureRequest) -> Iterator[Engine]:
    """Engine for TEST_DATABASE_URL, created and migrated once per test session.

    db tests are skipped when TEST_DATABASE_URL isn't configured (they fail instead with
    --require-db, as in CI), and fail if it is configured but the database can't be reached.
    """
    not_configured = pytest.fail if request.config.getoption("--require-db") else pytest.skip
    try:
        settings = load_settings()
    except ConfigError as error:
        not_configured(f"db tests need settings: {error}")
    url = settings.test_database_url
    if not url:
        not_configured("db tests need TEST_DATABASE_URL")
    if make_url(url) == make_url(settings.database_url):
        pytest.fail("TEST_DATABASE_URL must differ from DATABASE_URL; tests would touch real data")

    create_database_if_missing(url)
    migrate(settings, url)
    engine = make_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def alembic_config(db_engine: Engine) -> Config:
    """Alembic config pointed at the test database, for tests that run migrations themselves."""
    url = db_engine.url.render_as_string(hide_password=False)
    return make_alembic_config(load_settings(), url)


@pytest.fixture
def db_session(db_engine: Engine) -> Iterator[Session]:
    """A session inside a transaction that is rolled back after the test.

    `session.commit()` inside a test only releases a savepoint, so nothing persists.
    """
    with db_engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection, join_transaction_mode="create_savepoint")
        try:
            yield session
        finally:
            session.close()
            transaction.rollback()
