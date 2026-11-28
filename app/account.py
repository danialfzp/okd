from datetime import timedelta

from pathlib import Path

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_from_directory, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import select

from .auth import assess_password, rate_limit
from .booking import LIVE, change_booking, write_transaction
from .extensions import db
from .helpers import InputError, audit, csv_file, field, ics_file, integer, upload
from .models import (
    AccountToken, Appointment, Business, Customer, Employee, Favorite, Member, Notification, NotificationPreference, Review, User, now,
)
from .notifications import enqueue
from .public import booking_context, public_business, public_businesses

bp = Blueprint("account", __name__, url_prefix="/account")


@bp.errorhandler(InputError)
def invalid(error):
    return render_template("error.html", code=400, description=str(error)), 400


def mine():
    return select(Appointment).join(Customer).where(Customer.user_id == current_user.id).options(
        db.joinedload(Appointment.business), db.joinedload(Appointment.employee), db.joinedload(Appointment.service)
    )


@bp.get("/")
@login_required
def home():
    query = mine()
    upcoming_condition = (Appointment.starts_at >= now(), Appointment.status.in_(LIVE))
    upcoming = db.session.scalars(query.where(*upcoming_condition).order_by(Appointment.starts_at).limit(10)).all()
    history = db.paginate(query.where(~db.and_(*upcoming_condition)).order_by(Appointment.starts_at.desc()),
                          per_page=10, error_out=False)
    favorites = db.session.scalars(select(Favorite).join(Favorite.business).where(
        Favorite.user_id == current_user.id, Favorite.business.has(published=True, suspended=False)
    ).options(db.joinedload(Favorite.business)).limit(18)).all()
    recommendations = db.session.scalars(public_businesses().where(Business.id.not_in(select(Favorite.business_id).where(
        Favorite.user_id == current_user.id
    ))).order_by(Business.created_at.desc()).limit(3)).all()
    unread = db.session.scalar(select(db.func.count()).select_from(Notification).where(
        Notification.user_id == current_user.id, Notification.read.is_(False)
    ))
    return render_template("account.html", upcoming=upcoming, history=history, favorites=favorites,
                           recommendations=recommendations, unread=unread)


@bp.post("/favorites/<slug>")
@login_required
def favorite(slug):
    with write_transaction():
        business = public_business(slug)
        row = db.session.scalar(select(Favorite).where(Favorite.business_id == business.id, Favorite.user_id == current_user.id))
        if row:
            db.session.delete(row)
            flash("Removed from favorites.", "success")
        else:
            db.session.add(Favorite(business_id=business.id, user_id=current_user.id))
            flash("Saved to favorites.", "success")
    return redirect(url_for("public.profile", slug=slug))


@bp.get("/appointments/<int:appointment_id>")
@login_required
def appointment(appointment_id):
    item = db.first_or_404(mine().where(Appointment.id == appointment_id))
    review = db.session.scalar(select(Review).where(Review.appointment_id == item.id))
    return render_template("customer_appointment.html", item=item, review=review, change_allowed=can_change(item))


def can_change(item):
    clock = now()
    return not item.business.suspended and item.status in LIVE and item.starts_at > clock and (
        item.starts_at >= clock + timedelta(minutes=item.business.settings.cancellation_minutes)
    )


@bp.post("/appointments/<int:appointment_id>/cancel")
@login_required
def cancel(appointment_id):
    db.first_or_404(mine().where(Appointment.id == appointment_id))
    try:
        change_booking(appointment_id, current_user.id, status="cancelled")
        flash("Appointment cancelled.", "success")
    except InputError as error:
        flash(str(error), "error")
    return redirect(url_for("account.appointment", appointment_id=appointment_id))


@bp.get("/appointments/<int:appointment_id>/reschedule")
@login_required
def reschedule(appointment_id):
    item = db.first_or_404(mine().where(Appointment.id == appointment_id))
    if not can_change(item) or not (item.service.active and item.service.online and item.business.published):
        flash("Online rescheduling is unavailable. Contact the business for help.", "error")
        return redirect(url_for("account.appointment", appointment_id=item.id))
    return render_template("book.html", **booking_context(item.business, [item.service], rescheduling=item, selected=item.service_id))


@bp.get("/appointments/<int:appointment_id>.ics")
@login_required
def calendar(appointment_id):
    item = db.first_or_404(mine().where(Appointment.id == appointment_id))
    return ics_file([item])


@bp.post("/appointments/<int:appointment_id>/review")
@login_required
def review(appointment_id):
    with write_transaction():
        item = db.first_or_404(mine().where(Appointment.id == appointment_id, Appointment.status == "completed"))
        if db.session.scalar(select(Review.id).where(Review.appointment_id == item.id)):
            abort(409, "You already reviewed this appointment.")
        rating = integer(request.form.get("rating"), 1, 5, "rating")
        db.session.add(Review(appointment_id=item.id, business_id=item.business_id, user_id=current_user.id,
                              rating=rating, body=field("body", 1500, True)))
        for owner in db.session.scalars(select(Member.user_id).where(Member.business_id == item.business_id, Member.role == "owner")):
            enqueue(owner, f"A customer reviewed {item.service_name}.")
    flash("Review submitted.", "success")
    return redirect(url_for("account.appointment", appointment_id=appointment_id))


@bp.route("/notifications", methods=["GET", "POST"])
@login_required
def notifications():
    if request.method == "POST":
        stmt = db.update(Notification).where(Notification.user_id == current_user.id, Notification.read.is_(False))
        if request.form.get("action") != "all":
            stmt = stmt.where(Notification.id == request.form.get("id", type=int))
        db.session.execute(stmt.values(read=True))
        db.session.commit()
        return redirect(url_for("account.notifications"))
    page = db.paginate(select(Notification).where(Notification.user_id == current_user.id).order_by(
        Notification.id.desc()
    ), per_page=20, error_out=False)
    return render_template("notifications.html", page=page)


@bp.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    user_id = current_user.id
    if request.method == "POST":
        action = request.form.get("action", "profile")
        if action in {"password", "delete"}:
            rate_limit("account-settings", 8)
        old_avatar = None
        try:
            with write_transaction():
                user = db.session.get(User, user_id)
                if action == "profile":
                    user.name = field("name", 100, True)
                    user.phone = field("phone", 35)
                    if new_avatar := upload("avatar"):
                        old_avatar, user.avatar = user.avatar, new_avatar
                    theme = field("theme", 10)
                    if theme not in {"light", "dark", "system"}:
                        raise InputError("Choose a supported theme.")
                    user.theme = theme
                elif action == "notifications":
                    preference = db.session.scalar(select(NotificationPreference).where(NotificationPreference.user_id == user_id))
                    if preference is None:
                        preference = NotificationPreference(user_id=user_id)
                        db.session.add(preference)
                    preference.email = "email" in request.form
                    preference.reminders = "reminders" in request.form
                elif action in {"password", "delete"}:
                    password = request.form.get("current_password", "")
                    if len(password) > 128 or not user.check_password(password):
                        raise InputError("The current password was incorrect.")
                    if action == "password":
                        new_password = request.form.get("password", "")
                        assess_password(new_password)
                        user.set_password(new_password)
                        db.session.execute(db.update(AccountToken).where(AccountToken.user_id == user_id, AccountToken.purpose == "reset").values(used=True))
                    else:
                        old_avatar = user.avatar
                        delete_account(user)
                else:
                    abort(400)
                audit(f"account.{action}", user_id)
            if old_avatar:
                try:
                    Path(current_app.instance_path, "uploads", old_avatar).unlink(missing_ok=True)
                except OSError:
                    current_app.logger.warning("Could not remove a retired avatar for account %s", user_id)
            if action == "password":
                login_user(user)
            if action == "delete":
                logout_user()
                flash("Account deleted.", "success")
                return redirect(url_for("public.home"))
            flash("Settings saved.", "success")
        except InputError as exc:
            flash(str(exc), "error")
        return redirect(url_for("account.settings"))
    preference = db.session.scalar(select(NotificationPreference).where(NotificationPreference.user_id == user_id))
    return render_template("account_settings.html", preference=preference)


def delete_account(user):
    if user.administrator or db.session.scalar(select(Member.id).where(Member.user_id == user.id, Member.role == "owner").limit(1)):
        raise InputError("Business owners and administrators must contact platform support to close their account.")
    if db.session.scalar(mine().with_only_columns(Appointment.id).where(
        Appointment.status.in_(("pending", "confirmed", "in_progress")), Appointment.ends_at > now()
    ).limit(1)):
        raise InputError("Resolve upcoming appointments before deleting your account.")
    db.session.execute(db.delete(Favorite).where(Favorite.user_id == user.id))
    db.session.execute(db.delete(Notification).where(Notification.user_id == user.id))
    db.session.execute(db.delete(NotificationPreference).where(NotificationPreference.user_id == user.id))
    db.session.execute(db.delete(AccountToken).where(AccountToken.user_id == user.id))
    db.session.execute(db.delete(Member).where(Member.user_id == user.id))
    db.session.execute(db.update(Employee).where(Employee.user_id == user.id).values(user_id=None, active=False))
    customers = db.session.scalars(select(Customer).where(Customer.user_id == user.id)).all()
    for row in customers:
        row.user_id, row.name, row.email, row.phone, row.archived = None, "Deleted account", f"deleted-{row.id}@invalid.example", "", True
    db.session.execute(db.update(Review).where(Review.user_id == user.id).values(user_id=None))
    user.name, user.email, user.phone, user.avatar = "Deleted account", f"deleted-user-{user.id}@invalid.example", "", ""
    user.password_hash, user.suspended = "", True
    user.session_version += 1


@bp.get("/export.csv")
@login_required
def export():
    rows = [("Name", "Email", "Phone"), (current_user.name, current_user.email, current_user.phone), (),
            ("Business", "Service", "Starts UTC", "Status")]
    rows.extend((i.business.name, i.service_name, i.starts_at.isoformat() + "Z", i.status)
                for i in db.session.scalars(mine().order_by(Appointment.starts_at)))
    return csv_file("my-morrow-data.csv", rows)


@bp.get("/avatar")
@login_required
def avatar():
    if not current_user.avatar:
        abort(404)
    return send_from_directory(current_app.instance_path + "/uploads", current_user.avatar, mimetype="image/jpeg")
