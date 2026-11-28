import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from flask_login import current_user
from flask_wtf.csrf import CSRFError
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException, SecurityError

from .config import database_url, postgres_engine_options, settings
from .extensions import csrf, db, login, migrate


@event.listens_for(Engine, "connect")
def configure_sqlite(connection, _):
    if isinstance(connection, sqlite3.Connection):
        cursor = connection.cursor()
        cursor.execute("PRAGMA busy_timeout = 5000")
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.close()


def create_app(overrides=None):
    load_dotenv()
    instance = os.getenv("MORROW_INSTANCE_PATH") or None
    app = Flask(__name__, instance_relative_config=True, instance_path=instance)
    app.config.update(settings())
    if overrides:
        app.config.update(overrides)
    url = database_url(app.config["SQLALCHEMY_DATABASE_URI"])
    app.config["SQLALCHEMY_DATABASE_URI"] = url
    if url.get_backend_name() == "postgresql":
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
            **postgres_engine_options(), **app.config.get("SQLALCHEMY_ENGINE_OPTIONS", {}),
        }
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db)
    login.init_app(app)
    csrf.init_app(app)

    from . import account, admin, api, auth, cli, public, workspace
    from .booking import Conflict
    from .helpers import local_time, money, status_label
    from .models import Member, User

    for module in (public, auth, account, workspace, admin, api):
        app.register_blueprint(module.bp)
    cli.register(app)
    app.jinja_env.filters.update(money=money, local_time=local_time, status_label=status_label)

    @login.user_loader
    def load_user(session_id):
        try:
            user_id, version = map(int, session_id.split(":"))
        except (TypeError, ValueError):
            return None
        user = db.session.get(User, user_id)
        return user if user and user.is_active and version == user.session_version else None

    @login.unauthorized_handler
    def unauthorized():
        if request.path.startswith("/api/"):
            return jsonify(error="Sign in to continue."), 401
        from flask import redirect, url_for
        return redirect(url_for("auth.login_view"))

    @app.context_processor
    def common():
        memberships = []
        if current_user.is_authenticated and request.blueprint in {"account", "workspace", "admin"}:
            memberships = db.session.scalars(
                db.select(Member).where(Member.user_id == current_user.id).options(db.joinedload(Member.business))
            ).all()
        return {"memberships": memberships}

    @app.after_request
    def headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        if app.config["PRODUCTION"]:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if (request.endpoint in {"health", "live"} or response.mimetype == "text/html"
                or request.blueprint == "auth" or current_user.is_authenticated):
            response.headers.setdefault("Cache-Control", "private, no-store")
        return response

    @app.errorhandler(Conflict)
    def write_conflict(error):
        if request.path.startswith("/api/"):
            return jsonify(error=str(error)), 409
        return render_template("error.html", code=409, description=str(error)), 409

    @app.errorhandler(HTTPException)
    def http_error(error):
        if isinstance(error, SecurityError):
            # A rejected Host has no URL adapter for the shared HTML template.
            return "Invalid request.", 400
        if error.code >= 500:
            db.session.rollback()
        details = {
            400: "Check the information you entered and try again.",
            403: "You don’t have access to this page.",
            404: "This page could not be found.",
            405: "That action is unavailable here.",
            413: "The uploaded file is too large.",
            429: "Too many attempts. Try again later.",
            500: "Something went wrong. Please try again.",
        }
        description = details.get(error.code, "The request could not be completed.")
        if isinstance(error, CSRFError):
            description = "Reload this page and try again. The form has expired."
        elif error.code == 409 or (error.code == 400 and error.description != type(error).description):
            description = error.description
        if request.path.startswith("/api/"):
            return jsonify(error=description), error.code
        return render_template("error.html", code=error.code, description=description), error.code

    @app.get("/health")
    def health():
        try:
            db.session.execute(text("SELECT 1"))
        except SQLAlchemyError:
            db.session.rollback()
            return {"status": "unavailable"}, 503
        return {"status": "ok"}

    @app.get("/live")
    def live():
        return {"status": "ok"}

    return app
