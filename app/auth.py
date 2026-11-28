import hashlib
import re
import secrets
import smtplib
from datetime import timedelta, timezone

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from .booking import Conflict, write_transaction
from .extensions import db
from .helpers import InputError, audit, field, normalized_email
from .models import AccountToken, Employee, Invitation, Member, RateBucket, User, now
from .notifications import enqueue, send_mail

bp = Blueprint("auth", __name__, url_prefix="/auth")
DUMMY_HASH = generate_password_hash(secrets.token_hex(24))


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def rate_limit(operation, limit=12):
    key = digest(f"{operation}:{request.remote_addr}")
    window = int(now().replace(tzinfo=timezone.utc).timestamp() // 900)
    with write_transaction():
        db.session.execute(delete(RateBucket).where(RateBucket.window < window - 2))
        insert = sqlite_insert if db.engine.dialect.name == "sqlite" else postgres_insert
        statement = insert(RateBucket).values(key=key, window=window, attempts=1)
        attempts = db.session.scalar(statement.on_conflict_do_update(
            index_elements=["key", "window"], set_={"attempts": RateBucket.attempts + 1}
        ).returning(RateBucket.attempts))
    if attempts > limit:
        abort(429)


def assess_password(password):
    if not 12 <= len(password) <= 128:
        raise InputError("Use a password with 12 to 128 characters.")


def issue_reset_token(user):
    raw = secrets.token_urlsafe(32)
    previous = db.session.scalars(select(AccountToken).where(
        AccountToken.user_id == user.id, AccountToken.purpose == "reset", AccountToken.used.is_(False)
    )).all()
    for token in previous:
        token.used = True
    db.session.add(AccountToken(
        user_id=user.id, purpose="reset", digest=digest(raw),
        expires_at=now() + timedelta(hours=1),
    ))
    return raw


def send_link(email, subject, endpoint, raw):
    link = current_app.config["PUBLIC_ORIGIN"] + url_for(endpoint, raw=raw)
    try:
        if send_mail(email, subject, link):
            return
    except (OSError, smtplib.SMTPException):
        current_app.logger.warning("SMTP could not deliver an account email.")
    if not current_app.config["PRODUCTION"] and not current_app.testing:
        current_app.logger.warning("Development account link for %s: %s", email, link)


def remember_destination():
    slug = request.args.get("booking", "")
    if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) and len(slug) <= 80:
        session["book_slug"] = slug
        session["book_service"] = request.args.get("service", type=int)
        session["book_employee"] = request.args.get("employee", type=int)
        session["book_day"] = request.args.get("day", "")[:10]
    if request.args.get("intent") == "owner":
        session["intent"] = "owner"


def intended_destination():
    if raw := session.pop("invite_token", None):
        return url_for("auth.invite", raw=raw)
    if slug := session.pop("book_slug", None):
        return url_for("public.book", slug=slug, service=session.pop("book_service", None),
                       employee=session.pop("book_employee", None), day=session.pop("book_day", None))
    if session.pop("intent", None) == "owner":
        return url_for("workspace.create")
    return url_for("account.home")


@bp.route("/register", methods=["GET", "POST"])
def register():
    remember_destination()
    if current_user.is_authenticated:
        return redirect(intended_destination())
    if request.method == "POST":
        try:
            rate_limit("register", 8)
            name = field("name", 100, True)
            email = normalized_email(field("email", 254, True))
            password = request.form.get("password", "")
            assess_password(password)
            user = User(name=name, email=email)
            user.set_password(password)
            with write_transaction():
                db.session.add(user)
                db.session.flush()
                audit("account.registered", user.id)
            login_user(user)
            flash("Your account is ready.", "success")
            return redirect(intended_destination())
        except (InputError, IntegrityError) as exc:
            db.session.rollback()
            flash(str(exc) if isinstance(exc, InputError) else "That account could not be registered. Try signing in.", "error")
    return render_template("auth.html", mode="register", title="Create your account")


@bp.route("/login", methods=["GET", "POST"])
def login_view():
    remember_destination()
    if current_user.is_authenticated:
        return redirect(intended_destination())
    if request.method == "POST":
        try:
            rate_limit("login", 12)
            email = normalized_email(field("email", 254, True))
            password = request.form.get("password", "")
            user = db.session.scalar(select(User).where(User.email == email))
            valid = len(password) <= 128 and check_password_hash(user.password_hash if user else DUMMY_HASH, password)
            if valid and user and user.is_active:
                login_user(user)
                return redirect(intended_destination())
        except (InputError, Conflict):
            pass
        flash("The email or password was incorrect.", "error")
    return render_template("auth.html", mode="login", title="Welcome back")


@bp.post("/logout")
@login_required
def logout():
    logout_user()
    session.clear()
    return redirect(url_for("public.home"))


@bp.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "POST":
        rate_limit("reset-request", 6)
        try:
            email = normalized_email(field("email", 254, True))
        except InputError:
            email = None
        if email:
            with write_transaction():
                user = db.session.scalar(select(User).where(User.email == email, User.suspended.is_(False)))
                raw = issue_reset_token(user) if user else None
            if raw:
                send_link(email, "Reset your Morrow password", "auth.reset", raw)
        flash("If the account exists, a password reset link will be sent.", "success")
        return redirect(url_for("auth.login_view"))
    return render_template("auth.html", mode="forgot", title="Reset your password")


def reset_token(raw):
    token = db.session.scalar(select(AccountToken).where(
        AccountToken.digest == digest(raw), AccountToken.purpose == "reset",
        AccountToken.used.is_(False), AccountToken.expires_at > now(),
    ))
    if not token:
        abort(404)
    user = db.session.get(User, token.user_id)
    if user.suspended:
        abort(404)
    return token, user


@bp.route("/reset/<raw>", methods=["GET", "POST"])
def reset(raw):
    if request.method == "POST":
        rate_limit("reset", 8)
        password = request.form.get("password", "")
        try:
            assess_password(password)
            with write_transaction():
                token, user = reset_token(raw)
                token.used = True
                user.set_password(password)
                audit("account.password_reset", user.id)
            logout_user()
            flash("Password changed. Sign in with your new password.", "success")
            return redirect(url_for("auth.login_view"))
        except InputError as exc:
            flash(str(exc), "error")
    reset_token(raw)
    return render_template("auth.html", mode="reset", title="Choose a new password")


@bp.route("/invite/<raw>", methods=["GET", "POST"])
def invite(raw):
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", raw):
        abort(404)
    if not current_user.is_authenticated:
        session["invite_token"] = raw
        return render_template("auth.html", mode="invite_guest", title="Join your team")
    user_id, email = current_user.id, current_user.email

    def invitation():
        token = db.session.scalar(select(Invitation).where(
            Invitation.digest == digest(raw), Invitation.email == email,
            Invitation.used.is_(False), Invitation.expires_at > now(),
        ))
        if not token:
            abort(404)
        employee = db.session.get(Employee, token.employee_id)
        if not employee.active or employee.user_id is not None:
            abort(409, "This invitation is no longer available.")
        return token, employee

    if request.method == "POST":
        with write_transaction():
            token, employee = invitation()
            user = db.session.get(User, user_id)
            if not user or not user.is_active or user.email != email:
                abort(403)
            if db.session.scalar(select(Member).where(Member.business_id == employee.business_id, Member.user_id == user_id)):
                abort(409, "You already have access to this business.")
            token.used = True
            employee.user_id = user_id
            db.session.add(Member(business_id=employee.business_id, user_id=user_id))
            enqueue(user_id, "Your team invitation was accepted.")
            audit("team.invitation_accepted", user_id, employee.business_id)
        flash("Team invitation accepted.", "success")
        return redirect(url_for("account.home"))
    invitation()
    return render_template("auth.html", mode="invite", title="Join your team")
