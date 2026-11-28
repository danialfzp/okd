import os
import secrets
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url


def database_url(value):
    url = make_url(value)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    if url.drivername not in {"sqlite", "sqlite+pysqlite", "postgresql+psycopg"}:
        raise RuntimeError("DATABASE_URL must select SQLite or PostgreSQL with Psycopg 3.")
    return url


def postgres_engine_options():
    size = int(os.getenv("DB_POOL_SIZE", "2"))
    overflow = int(os.getenv("DB_MAX_OVERFLOW", "1"))
    if size < 1 or overflow < 0:
        raise RuntimeError("DB_POOL_SIZE must be positive and DB_MAX_OVERFLOW must be non-negative.")
    return {
        "pool_size": size,
        "max_overflow": overflow,
        "pool_timeout": 5,
        "pool_pre_ping": True,
        "connect_args": {"connect_timeout": 3},
        "isolation_level": "READ COMMITTED",
    }


def settings():
    production = os.getenv("APP_ENV") == "production"
    secret = os.getenv("SECRET_KEY") or ""
    origin = os.getenv("PUBLIC_ORIGIN", "http://127.0.0.1:5000").rstrip("/")
    url = urlsplit(origin)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.path or url.query or url.fragment:
        raise RuntimeError("PUBLIC_ORIGIN must be an HTTP(S) origin.")
    if production and (len(secret) < 32 or url.scheme != "https"):
        raise RuntimeError("Production requires a strong SECRET_KEY and an HTTPS PUBLIC_ORIGIN.")
    return {
        "SECRET_KEY": secret or secrets.token_hex(32),
        "SQLALCHEMY_DATABASE_URI": os.getenv("DATABASE_URL", "sqlite:///appointments.sqlite"),
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "SESSION_COOKIE_SECURE": production,
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "TRUSTED_HOSTS": [url.hostname] if production else None,
        "MAX_CONTENT_LENGTH": 6 * 1024 * 1024,
        "PUBLIC_ORIGIN": origin,
        "PRODUCTION": production,
        "TRUSTED_PROXY": os.getenv("TRUSTED_PROXY") or None,
        "SMTP_HOST": os.getenv("SMTP_HOST"),
        "SMTP_PORT": int(os.getenv("SMTP_PORT", "587")),
        "SMTP_STARTTLS": os.getenv("SMTP_STARTTLS", "1") == "1",
        "SMTP_USERNAME": os.getenv("SMTP_USERNAME"),
        "SMTP_PASSWORD": os.getenv("SMTP_PASSWORD"),
        "SMTP_FROM": os.getenv("SMTP_FROM"),
    }
