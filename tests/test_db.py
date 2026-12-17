import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

pytestmark = pytest.mark.db


def test_vector_extension_exists(db_session: Session) -> None:
    installed = db_session.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
    assert installed == 1


def insert_probe_row(session: Session) -> None:
    # Fails on a duplicate table or key if an earlier test's changes were kept.
    session.execute(text("CREATE TABLE rollback_probe (id integer PRIMARY KEY)"))
    session.execute(text("INSERT INTO rollback_probe (id) VALUES (1)"))
    session.commit()
    assert session.scalar(text("SELECT count(*) FROM rollback_probe")) == 1


def test_rollback_isolation_first(db_session: Session) -> None:
    insert_probe_row(db_session)


def test_rollback_isolation_second(db_session: Session) -> None:
    insert_probe_row(db_session)
