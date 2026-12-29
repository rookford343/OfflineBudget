"""Test isolation: this MUST run before anything imports `backend`, so the
engine in backend.database binds to a throwaway SQLite file and never to the
live data/budget.db (the default DATABASE_URL is cwd-relative)."""
import atexit
import os
import shutil
import tempfile

# Always override, ignoring any exported DATABASE_URL: the suite must never be
# able to reach a real database, however the shell is set up.
_TEST_DB_DIR = tempfile.mkdtemp(prefix="offlinebudget-tests-")
atexit.register(shutil.rmtree, _TEST_DB_DIR, ignore_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_DIR}/test.db"
os.environ["AMAZON_PURGE_ON_STARTUP"] = "false"
os.environ["AMAZON_RETYPE_ON_STARTUP"] = "false"

# Tripwire: the engine the suite will really use must not be the live database.
from pathlib import Path  # noqa: E402
from backend.database import engine as _engine  # noqa: E402

_REPO = Path(__file__).resolve().parents[2]
_LIVE = {(_REPO / "data" / "budget.db").resolve(), (_REPO / "backend" / "data" / "budget.db").resolve()}
if Path(_engine.url.database).resolve() in _LIVE:
    import pytest as _pytest
    _pytest.exit("refusing to run tests against the live data/budget.db", returncode=2)

from decimal import Decimal
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from backend import models
from backend.database import Base


@pytest.fixture()
def db_session():
    """Fresh in-memory SQLite session per test — no fixtures shared across tests.

    StaticPool keeps a single physical connection alive for the whole engine
    (instead of SQLAlchemy's default one-connection-per-thread pool for
    `:memory:` URLs), so a TestClient dispatching a request onto a worker
    thread sees the same schema/data the fixture set up on the main thread.

    PRAGMA foreign_keys=ON mirrors database.py's production setting -- a test
    suite that runs looser than production can't catch an FK-violating delete
    before it ships."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk_pragma(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def test_user(db_session):
    """A bare user row -- shared shape for tests that just need a valid
    user_id and don't care about identity details."""
    user = models.User(username="testuser", hashed_password="x", display_name="Test User")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def test_account(db_session, test_user):
    """A checking account owned by test_user, for tests that need a valid
    account_id."""
    account = models.Account(
        user_id=test_user.id, name="Test Checking",
        type=models.AccountType.checking, current_balance=Decimal("1000.00"),
    )
    db_session.add(account)
    db_session.commit()
    return account


@pytest.fixture()
def test_card(db_session, test_user):
    """A credit card owned by test_user, for tests that need a valid
    card_id."""
    card = models.CreditCard(
        user_id=test_user.id, name="Test Card", credit_limit=Decimal("5000.00"),
        statement_day=15, due_day=1, current_balance=Decimal("0.00"),
    )
    db_session.add(card)
    db_session.commit()
    return card


@pytest.fixture()
def pin_today(monkeypatch):
    """pin_today(date): the "today" the forecast engine reads, so a fixed-date
    scenario keeps its meaning as the calendar moves on."""
    from datetime import date as _date

    def _pin(fixed):
        class _FixedDate(_date):
            @classmethod
            def today(cls):
                return fixed
        monkeypatch.setattr("backend.services.forecast_engine.date", _FixedDate)
        monkeypatch.setattr("backend.routers.forecast._today", lambda: fixed)
    return _pin


@pytest.fixture(autouse=True)
def _no_startup_purge(monkeypatch):
    """No test may trigger the real Amazon purge through the app lifespan."""
    import backend.main as main

    monkeypatch.setattr(main, "_run_amazon_purge", lambda: None)
