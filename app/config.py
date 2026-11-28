import os
import secrets
from urllib.parse import urlsplit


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
        "SMTP_HOST": os.getenv("SMTP_HOST"),
        "SMTP_PORT": int(os.getenv("SMTP_PORT", "587")),
        "SMTP_STARTTLS": os.getenv("SMTP_STARTTLS", "1") == "1",
        "SMTP_USERNAME": os.getenv("SMTP_USERNAME"),
        "SMTP_PASSWORD": os.getenv("SMTP_PASSWORD"),
        "SMTP_FROM": os.getenv("SMTP_FROM"),
    }
