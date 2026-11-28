from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from .booking import write_transaction
from .extensions import db
from .helpers import InputError, audit, field
from .models import Appointment, AuditLog, Business, Category, PlatformSetting, Review, User

bp = Blueprint("admin", __name__, url_prefix="/admin")
SECTIONS = {"users": User, "businesses": Business, "categories": Category, "reviews": Review, "audit": AuditLog, "settings": PlatformSetting}


@bp.route("/", defaults={"section": "users"}, methods=["GET", "POST"])
@bp.route("/<section>", methods=["GET", "POST"])
@login_required
def index(section):
    if not current_user.administrator:
        abort(403)
    model = SECTIONS.get(section)
    if not model:
        abort(404)
    if request.method == "POST":
        try:
            actor_id = current_user.id
            with write_transaction():
                actor = db.session.get(User, actor_id)
                if not actor.is_active or not actor.administrator:
                    abort(403)
                record_id = request.form.get("id", type=int)
                business_id = None
                if section in {"users", "businesses"}:
                    item = db.get_or_404(model, record_id)
                    if section == "users" and item.administrator:
                        raise InputError("Administrator accounts are managed through the deployment.")
                    item.suspended = not item.suspended
                    if section == "users":
                        item.session_version += 1
                    else:
                        business_id = item.id
                elif section == "settings":
                    setting = db.session.get(PlatformSetting, "support_email")
                    from .helpers import normalized_email
                    val = normalized_email(field("value", 254, True))
                    if setting:
                        setting.value = val
                    else:
                        db.session.add(PlatformSetting(key="support_email", value=val))
                elif section == "categories":
                    name = field("name", 80, True)
                    if record_id:
                        db.get_or_404(Category, record_id).name = name
                    else:
                        db.session.add(Category(name=name))
                elif section == "reviews":
                    item = db.get_or_404(Review, record_id)
                    item.hidden = request.form.get("action") == "hide"
                    item.reported = False
                    business_id = item.business_id
                else:
                    abort(405)
                audit(f"platform.{section}_updated", actor_id, business_id, record_id=record_id)
            flash("Platform record saved.", "success")
        except (InputError, IntegrityError) as exc:
            flash(str(exc) if isinstance(exc, InputError) else "A record with that name already exists.", "error")
        return redirect(url_for("admin.index", section=section))
    query = select(model)
    if section == "reviews":
        query = query.where(or_(Review.reported.is_(True), Review.hidden.is_(True)))
    if search := request.args.get("q", "")[:100]:
        columns = {"users": [User.name, User.email], "businesses": [Business.name, Business.slug],
                   "categories": [Category.name], "reviews": [Review.body], "audit": [AuditLog.event],
                   "settings": [PlatformSetting.key]}[section]
        query = query.where(or_(*(column.icontains(search, autoescape=True) for column in columns)))
    key = model.key if section == "settings" else model.id
    page = db.paginate(query.order_by(key.desc()), per_page=25, error_out=False)
    stats = {label: db.session.scalar(select(func.count()).select_from(table))
             for label, table in (("Users", User), ("Businesses", Business), ("Appointments", Appointment), ("Audit events", AuditLog))}
    return render_template("admin.html", page=page, stats=stats, section=section, sections=SECTIONS)
