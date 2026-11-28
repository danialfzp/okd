from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

import pytest
from sqlalchemy import delete, event, inspect, select, text
from sqlalchemy.exc import OperationalError
from werkzeug.exceptions import TooManyRequests

from app import create_app
from app.auth import rate_limit
from app.booking import Conflict, create_booking, write_transaction
from app.extensions import db
from app.models import BusinessHour, Category, RateBucket, now

MIGRATIONS = str(Path(__file__).resolve().parents[1] / "migrations")


def second_replica(app):
    keys = ("TESTING", "SECRET_KEY", "SQLALCHEMY_DATABASE_URI", "WTF_CSRF_ENABLED", "SMTP_HOST", "SMTP_FROM")
    return create_app({key: app.config[key] for key in keys})


def test_schema_migrations_and_health(empty_app):
    client = empty_app.test_client()
    assert client.get("/live").status_code == 200
    assert client.get("/health").json == {"status": "ok"}

    runner = empty_app.test_cli_runner()
    upgrade = runner.invoke(args=["db", "upgrade", "--directory", MIGRATIONS])
    assert upgrade.exit_code == 0, (upgrade.output, upgrade.exception)
    check = runner.invoke(args=["db", "check", "--directory", MIGRATIONS])
    assert check.exit_code == 0, (check.output, check.exception)
    with empty_app.app_context():
        assert db.session.scalar(select(Category).where(Category.name == "Consulting"))
        version = db.session.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert version == "029ca77ab041"
        dialect = db.engine.dialect.name
        partial = next(index for index in inspect(db.engine).get_indexes("customers")
                       if index["name"] == "uq_customers_manual_email")
        assert partial["unique"]
        assert "user_id is null" in str(partial["dialect_options"][f"{dialect}_where"]).lower()
        if dialect == "postgresql":
            assert db.session.execute(text("SHOW transaction_isolation")).scalar_one() == "read committed"


def test_shared_session_works_on_independent_replica(app, client, data, sign_in):
    sign_in("customer")
    cookie = client.get_cookie("session")
    replica = second_replica(app)
    try:
        with app.app_context():
            original_engine = db.engine
        with replica.app_context():
            assert db.engine is not original_engine
        other = replica.test_client()
        other.set_cookie(cookie.key, cookie.value)
        assert other.get("/account/").status_code == 200
    finally:
        with replica.app_context():
            db.engine.dispose()


def test_rate_limit_is_atomic_across_replicas(app, monkeypatch):
    replica = second_replica(app)
    current_time = now()
    monkeypatch.setattr("app.auth.now", lambda: current_time)
    gate = Barrier(8)

    def attempt(application):
        with application.test_request_context(environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            gate.wait(timeout=15)
            try:
                rate_limit("concurrent-test", limit=3)
            except TooManyRequests:
                return 429
            return 200

    try:
        with ThreadPoolExecutor(max_workers=8) as workers:
            requests = [workers.submit(attempt, target) for target in [app, replica] * 4]
            results = [request.result(timeout=20) for request in requests]
        assert results.count(200) == 3
        assert results.count(429) == 5
        with app.app_context():
            assert db.session.scalars(select(RateBucket)).one().attempts == 8
    finally:
        with replica.app_context():
            db.engine.dispose()


def test_booking_rechecks_schedule_after_another_replica_commits(app, data):
    replica = second_replica(app)
    waiting = Event()

    def attempted_lock(_conn, _cursor, statement, *_args):
        if "BEGIN IMMEDIATE" in statement or "pg_advisory_xact_lock" in statement:
            waiting.set()

    with replica.app_context():
        event.listen(db.engine, "before_cursor_execute", attempted_lock)

    def book():
        with replica.app_context():
            return create_booking(data["business"], data["customer"], data["service"], data["staff_id"],
                                  data["start"], "schedule-commit-test")

    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            with app.app_context(), write_transaction():
                db.session.execute(delete(BusinessHour).where(BusinessHour.business_id == data["business"]))
                attempt = worker.submit(book)
                assert waiting.wait(timeout=5)
            with pytest.raises(Conflict):
                attempt.result(timeout=10)
    finally:
        with replica.app_context():
            db.engine.dispose()


def test_transaction_rollback_releases_writer(app):
    with app.app_context():
        with pytest.raises(RuntimeError, match="test failure"):
            with write_transaction():
                db.session.add(Category(name="Rolled back"))
                db.session.flush()
                raise RuntimeError("test failure")
        with write_transaction():
            db.session.add(Category(name="Committed"))
        assert db.session.scalars(select(Category.name)).all() == ["Committed"]


def test_liveness_ignores_database_outage(app, client, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, RuntimeError("database down"))

    monkeypatch.setattr(db.session, "execute", unavailable)
    client.set_cookie("session", "unused")
    assert client.get("/health").status_code == 503
    assert client.get("/live").status_code == 200

    app.config["TRUSTED_HOSTS"] = ["localhost"]
    assert client.get("/live", base_url="http://other.example.test").status_code == 400
