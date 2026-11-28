import secrets
from datetime import datetime, timedelta

from flask import abort, current_app, flash, redirect, request, send_from_directory, url_for
from flask_login import current_user, login_required
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from .auth import digest, send_link
from .booking import write_transaction
from .business_forms import (
    appearance_fields, interval, profile_fields, rule_fields, service_fields, weekly_text,
)
from .extensions import db
from .helpers import InputError, assigned_employee, audit, csv_file, field, iso_day, membership, normalized_email, scoped
from .models import (
    Appointment, BlockedTime, BusinessHour, Customer, CustomerNote, CustomerTag, Employee, EmployeeHour,
    Holiday, Invitation, Member, PlatformSetting, Review, ScheduleException, Service, ServiceCategory, TimeOff, User, now,
)
from .notifications import enqueue
from .workspace import bp, business_hours, catalog, categories, replace_hours, save, services_for, staff_for, view


@bp.route("/<slug>/profile", methods=["GET", "POST"])
@bp.route("/<slug>/appearance", methods=["GET", "POST"])
@bp.route("/<slug>/booking-settings", methods=["GET", "POST"])
@login_required
def settings(slug):
    member = membership(slug, owner=True)
    section = request.path.rsplit("/", 1)[-1]
    if request.method == "POST":
        try:
            actor_id = current_user.id
            with write_transaction():
                member = membership(slug, owner=True)
                business = member.business
                if section == "profile":
                    profile_fields(business)
                elif section == "appearance":
                    appearance_fields(business)
                else:
                    rule_fields(business.settings)
                audit(f"business.{section}_updated", actor_id, business.id)
            flash("Settings saved.", "success")
            return redirect(url_for("workspace.settings", slug=business.slug).rsplit("/", 1)[0] + "/" + section)
        except IntegrityError:
            flash("That booking link is already in use.", "error")
    return view("settings.html", member, section=section, categories=categories(), rules=member.business.settings)


@bp.get("/<slug>/services")
@login_required
def services(slug):
    member = membership(slug, owner=True)
    query = select(Service).where(Service.business_id == member.business_id)
    if search := request.args.get("q", "").strip()[:100]:
        query = query.where(Service.name.icontains(search, autoescape=True))
    page = db.paginate(query.order_by(Service.position, Service.name), per_page=24, error_out=False)
    return view("services.html", member, page=page, service_categories=catalog(member.business_id))


@bp.post("/<slug>/service-categories")
@login_required
def service_category(slug):
    action = request.form.get("action", "add")
    if action not in {"add", "rename", "remove"}:
        abort(400)
    try:
        with write_transaction():
            member = membership(slug, owner=True)
            category = (ServiceCategory(business_id=member.business_id) if action == "add" else
                        scoped(ServiceCategory, member.business_id, request.form.get("id", type=int)))
            if action == "remove":
                db.session.execute(db.update(Service).where(Service.business_id == member.business_id,
                                                            Service.category_id == category.id).values(category_id=None))
                db.session.delete(category)
            else:
                category.name = field("name", 80, True)
                db.session.add(category)
            audit(f"service.category_{action}", current_user.id, member.business_id)
        flash("Service category saved.", "success")
    except IntegrityError:
        flash("A category with that name already exists.", "error")
    return redirect(url_for("workspace.services", slug=slug))


@bp.route("/<slug>/services/new", methods=["GET", "POST"])
@bp.route("/<slug>/services/<int:service_id>", methods=["GET", "POST"])
@login_required
def service_edit(slug, service_id=None):
    member = membership(slug, owner=True)
    service = scoped(Service, member.business_id, service_id) if service_id else None
    if request.method == "POST":
        with write_transaction():
            member = membership(slug, owner=True)
            service = scoped(Service, member.business_id, service_id) if service_id else Service(business_id=member.business_id)
            action = request.form.get("action", "save")
            if action in {"archive", "restore"} and service_id:
                service.active = action == "restore"
            elif action == "duplicate" and service_id:
                copy = Service(business_id=member.business_id, name=f"{service.name[:93]} (copy)", category_id=service.category_id,
                               description=service.description, location=service.location, duration=service.duration,
                               price=service.price, buffer_before=service.buffer_before, buffer_after=service.buffer_after,
                               position=service.position, online=False, employees=list(service.employees))
                db.session.add(copy)
            else:
                service_fields(service, member.business)
                db.session.add(service)
            audit(f"service.{action}", current_user.id, member.business_id, service_id=service_id)
        flash("Service saved.", "success")
        return redirect(url_for("workspace.services", slug=slug))
    from .helpers import currency_digits
    return view("service_edit.html", member, service=service, staff=staff_for(member.business_id, active=True),
                service_categories=catalog(member.business_id), price_scale=10 ** currency_digits(member.business.currency))


@bp.get("/<slug>/team")
@login_required
def team(slug):
    member = membership(slug, owner=True)
    return view("team.html", member, staff=staff_for(member.business_id))


@bp.route("/<slug>/team/new", methods=["GET", "POST"])
@bp.route("/<slug>/team/<int:employee_id>", methods=["GET", "POST"])
@login_required
def team_edit(slug, employee_id=None):
    member = membership(slug, owner=True)
    employee = scoped(Employee, member.business_id, employee_id) if employee_id else None
    if request.method == "POST":
        with write_transaction():
            member = membership(slug, owner=True)
            employee = scoped(Employee, member.business_id, employee_id) if employee_id else Employee(business_id=member.business_id)
            employee.name = field("name", 100, True)
            employee.bio = field("bio", 1200)
            employee.active = "active" in request.form
            db.session.add(employee)
            db.session.flush()
            replace_hours(EmployeeHour, EmployeeHour.employee_id == employee.id, {"employee_id": employee.id})
            if employee.user_id:
                employee_member = db.session.scalar(select(Member).where(Member.business_id == member.business_id,
                                                                        Member.user_id == employee.user_id))
                if employee_member and employee_member.role == "employee":
                    employee_member.manage_hours = "manage_hours" in request.form and employee.active
            audit("team.updated", current_user.id, member.business_id, employee_id=employee.id)
        flash("Team member saved.", "success")
        return redirect(url_for("workspace.team", slug=slug))
    rows = db.session.scalars(select(EmployeeHour).where(EmployeeHour.employee_id == employee.id).order_by(
        EmployeeHour.weekday, EmployeeHour.start_minute
    )).all() if employee else business_hours(member.business_id)
    permission = employee and employee.user_id and db.session.scalar(select(Member.manage_hours).where(
        Member.business_id == member.business_id, Member.user_id == employee.user_id
    ))
    return view("team_edit.html", member, employee=employee, schedule=weekly_text(rows), permission=permission)


@bp.post("/<slug>/team/<int:employee_id>/invite")
@login_required
def team_invite(slug, employee_id):
    email = normalized_email(field("email", 254, True))
    raw = secrets.token_urlsafe(32)
    with write_transaction():
        member = membership(slug, owner=True)
        employee = scoped(Employee, member.business_id, employee_id)
        if employee.user_id or not employee.active:
            raise InputError("Invite an active staff member who has no linked account.")
        db.session.execute(db.update(Invitation).where(Invitation.employee_id == employee.id).values(used=True))
        db.session.add(Invitation(employee_id=employee.id, email=email, digest=digest(raw), expires_at=now() + timedelta(days=7)))
        recipient = db.session.scalar(select(User).where(User.email == email))
        if recipient:
            enqueue(recipient.id, f"An invitation to join {member.business.name} was created. Ask your manager for the link.")
        audit("team.invited", current_user.id, member.business_id, employee_id=employee.id)
    send_link(email, "Join your team on Morrow", "auth.invite", raw)
    return view("invite_link.html", member, link=current_app.config["PUBLIC_ORIGIN"] + url_for("auth.invite", raw=raw), email=email)


@bp.route("/<slug>/availability", methods=["GET", "POST"])
@login_required
def availability(slug):
    member = membership(slug)
    employee = assigned_employee(member) if member.role == "employee" else None
    if member.role == "employee" and employee is None:
        abort(403)
    if request.method == "POST":
        with write_transaction():
            member = membership(slug)
            owner = member.role == "owner"
            employee = None if owner else assigned_employee(member)
            if not owner and employee is None:
                abort(403)
            action = request.form.get("action", "")
            staff_id = request.form.get("employee", type=int) if owner else employee.id
            if owner and staff_id:
                scoped(Employee, member.business_id, staff_id)
            if action == "hours" and owner:
                replace_hours(BusinessHour, BusinessHour.business_id == member.business_id, {"business_id": member.business_id})
            elif action == "staff_hours" and not owner and member.manage_hours:
                replace_hours(EmployeeHour, EmployeeHour.employee_id == staff_id, {"employee_id": staff_id})
            elif action == "time_off" and staff_id:
                start, end = iso_day(request.form.get("from_day")), iso_day(request.form.get("to_day"))
                if end < start:
                    raise InputError("End date must be on or after the start date.")
                db.session.add(TimeOff(employee_id=staff_id, start_day=start, end_day=end,
                                       reason=field("reason", 150), status="approved" if owner else "pending"))
                if not owner:
                    for recipient in db.session.scalars(select(Member.user_id).where(
                        Member.business_id == member.business_id, Member.role == "owner"
                    )):
                        enqueue(recipient, f"{employee.name} requested time off at {member.business.name}.")
            elif action == "holiday" and owner:
                day = iso_day(request.form.get("day"))
                if db.session.scalar(select(Holiday.id).where(Holiday.business_id == member.business_id, Holiday.day == day)):
                    raise InputError("That date is already marked as a holiday.")
                db.session.add(Holiday(business_id=member.business_id, day=day, reason=field("reason", 150)))
            elif action in {"break", "block"} and owner:
                reason = field("reason", 150)
                if action == "break":
                    start, end = interval(field("start", 5, True), field("end", 5, True))
                    db.session.add(ScheduleException(business_id=member.business_id, employee_id=staff_id,
                        day=iso_day(request.form.get("day")), start_minute=start, end_minute=end, reason=reason))
                else:
                    from .booking import wall_times
                    from .helpers import zone
                    try:
                        start, end = [datetime.fromisoformat(field(key, 35, True)) for key in ("start", "end")]
                        if start.tzinfo or end.tzinfo:
                            raise ValueError
                    except ValueError:
                        raise InputError("Choose valid local start and end times.") from None
                    tz = zone(member.business.timezone)
                    starts, ends = wall_times(start, tz), wall_times(end, tz)
                    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
                        raise InputError("Choose an unambiguous local time window with an end after its start.")
                    db.session.add(BlockedTime(business_id=member.business_id, employee_id=staff_id,
                                              starts_at=starts[0], ends_at=ends[0], reason=reason))
            elif action in {"approve", "reject", "remove_time_off"}:
                item_id = request.form.get("id", type=int)
                item = db.session.scalar(select(TimeOff).join(Employee).where(TimeOff.id == item_id,
                    Employee.business_id == member.business_id, *([] if owner else [TimeOff.employee_id == employee.id])))
                if not item or (not owner and (action != "remove_time_off" or item.status != "pending")):
                    abort(403)
                if action == "remove_time_off":
                    db.session.delete(item)
                elif owner and item.status == "pending":
                    item.status = "approved" if action == "approve" else "rejected"
                    staff = db.session.get(Employee, item.employee_id)
                    if staff.user_id:
                        enqueue(staff.user_id, f"Your time-off request was {item.status}.")
            elif action in {"remove_break", "remove_block", "remove_holiday"} and owner:
                model = {"remove_break": ScheduleException, "remove_block": BlockedTime, "remove_holiday": Holiday}[action]
                db.session.delete(scoped(model, member.business_id, request.form.get("id", type=int)))
            else:
                abort(403)
            audit(f"schedule.{action}", current_user.id, member.business_id)
            if owner:
                for user_id in db.session.scalars(select(Employee.user_id).where(Employee.business_id == member.business_id,
                        Employee.active.is_(True), Employee.user_id.is_not(None), Employee.user_id != current_user.id)):
                    enqueue(user_id, f"The schedule at {member.business.name} has changed.")
        flash("Availability updated.", "success")
        return redirect(url_for("workspace.availability", slug=slug))
    biz = member.business_id
    if employee:
        rows = db.session.scalars(select(EmployeeHour).where(EmployeeHour.employee_id == employee.id).order_by(
            EmployeeHour.weekday, EmployeeHour.start_minute)).all()
    else:
        rows = business_hours(biz)
    holiday = db.session.scalars(select(Holiday).where(Holiday.business_id == biz).order_by(Holiday.day.desc()).limit(50)).all()
    def exceptions(model, column):
        query = select(model).where(model.business_id == biz)
        if employee:
            query = query.where(or_(model.employee_id.is_(None), model.employee_id == employee.id))
        return db.session.scalars(query.order_by(column.desc()).limit(50)).all()
    away = select(TimeOff, Employee.name).join(Employee).where(Employee.business_id == biz)
    if employee:
        away = away.where(TimeOff.employee_id == employee.id)
    return view("availability.html", member, schedule=weekly_text(rows), staff=staff_for(biz, active=True) if not employee else [],
                holidays=holiday, breaks=exceptions(ScheduleException, ScheduleException.day),
                blocks=exceptions(BlockedTime, BlockedTime.starts_at),
                away=db.session.execute(away.order_by(TimeOff.start_day.desc()).limit(50)).all())


def customer_query(business_id):
    archive = request.args.get("archive") == "1"
    query = select(Customer).where(Customer.business_id == business_id, Customer.archived == archive)
    if search := request.args.get("q", "").strip()[:100]:
        query = query.where(or_(Customer.name.icontains(search, autoescape=True),
                                Customer.email.icontains(search, autoescape=True),
                                Customer.phone.icontains(search, autoescape=True)))
    if tag := request.args.get("tag", "").strip()[:50]:
        query = query.where(Customer.id.in_(select(CustomerTag.customer_id).where(CustomerTag.name == tag)))
    order = Customer.created_at.desc() if request.args.get("sort") == "new" else Customer.name
    return query.order_by(order, Customer.id)


@bp.get("/<slug>/customers")
@login_required
def customers(slug):
    member = membership(slug, owner=True)
    page = db.paginate(customer_query(member.business_id), per_page=25, error_out=False)
    tags = db.session.scalars(select(CustomerTag.name).join(Customer).where(Customer.business_id == member.business_id)
                             .distinct().order_by(CustomerTag.name)).all()
    return view("customers.html", member, page=page, tags=tags)


@bp.get("/<slug>/customers.csv")
@login_required
def customers_export(slug):
    member = membership(slug, owner=True)
    rows = [("Name", "Email", "Phone", "Since")]
    rows.extend((r.name, r.email, r.phone, r.created_at.isoformat()) for r in db.session.scalars(customer_query(member.business_id).limit(25000)))
    return csv_file("customers.csv", rows)


@bp.route("/<slug>/customers/new", methods=["GET", "POST"])
@bp.route("/<slug>/customers/<int:customer_id>", methods=["GET", "POST"])
@login_required
def customer(slug, customer_id=None):
    member = membership(slug, owner=True)
    row = scoped(Customer, member.business_id, customer_id) if customer_id else None
    if request.method == "POST":
        action = request.form.get("action", "save")
        try:
            with write_transaction():
                member = membership(slug, owner=True)
                row = scoped(Customer, member.business_id, customer_id) if customer_id else Customer(business_id=member.business_id)
                if customer_id and action == "note":
                    db.session.add(CustomerNote(customer_id=row.id, author_id=current_user.id, body=field("note", 2500, True)))
                elif customer_id and action == "tag":
                    tag = field("tag", 50, True)
                    if db.session.scalar(select(CustomerTag.id).where(CustomerTag.customer_id == row.id, CustomerTag.name == tag)):
                        raise InputError("This tag is already assigned.")
                    db.session.add(CustomerTag(customer_id=row.id, name=tag))
                elif customer_id and action == "untag":
                    db.session.execute(db.delete(CustomerTag).where(CustomerTag.customer_id == row.id, CustomerTag.id == request.form.get("tag_id", type=int)))
                elif customer_id and action in {"archive", "restore"}:
                    row.archived = action == "archive"
                else:
                    row.name = field("name", 100, True)
                    row.phone = field("phone", 35)
                    if not row.user_id:
                        email = normalized_email(field("email", 254, True))
                        if email != row.email and db.session.scalar(select(Customer.id).where(
                            Customer.business_id == member.business_id, Customer.email == email,
                            Customer.user_id.is_not(None),
                        ).limit(1)):
                            raise InputError("A customer with that email already exists in this business.")
                        row.email = email
                    db.session.add(row)
                    db.session.flush()
                audit(f"customer.{action}", current_user.id, member.business_id, customer_id=row.id)
            flash("Customer saved.", "success")
            return redirect(url_for("workspace.customer", slug=slug, customer_id=row.id))
        except IntegrityError:
            flash("A customer with that email already exists in this business.", "error")
            row = scoped(Customer, member.business_id, customer_id) if customer_id else None
    notes, tags, upcoming, page = [], [], [], None
    stats = {}
    if row:
        notes = db.session.scalars(select(CustomerNote).where(CustomerNote.customer_id == row.id).order_by(CustomerNote.id.desc()).limit(50)).all()
        tags = db.session.scalars(select(CustomerTag).where(CustomerTag.customer_id == row.id).order_by(CustomerTag.name)).all()
        query = select(Appointment).where(Appointment.business_id == member.business_id, Appointment.customer_id == row.id)
        upcoming = db.session.scalars(query.where(Appointment.starts_at >= now(),
            Appointment.status.in_(("pending", "confirmed", "in_progress"))).order_by(Appointment.starts_at).limit(5)).all()
        page = db.paginate(query.order_by(Appointment.starts_at.desc()), per_page=20, error_out=False)
        for status, count, amount, last in db.session.execute(select(
                Appointment.status, func.count(), func.sum(Appointment.price), func.max(Appointment.starts_at)
        ).where(Appointment.business_id == member.business_id, Appointment.customer_id == row.id).group_by(Appointment.status)):
            stats[status] = {"count": count, "price": amount, "last": last}
    return view("customer_edit.html", member, customer=row, notes=notes, tags=tags, upcoming=upcoming, page=page, stats=stats)


@bp.get("/<slug>/customers/<int:customer_id>/avatar")
@login_required
def customer_avatar(slug, customer_id):
    member = membership(slug, owner=True)
    row = scoped(Customer, member.business_id, customer_id)
    if not row.user or not row.user.avatar:
        abort(404)
    return send_from_directory(current_app.instance_path + "/uploads", row.user.avatar, mimetype="image/jpeg")


@bp.route("/<slug>/reviews", methods=["GET", "POST"])
@login_required
def reviews(slug):
    member = membership(slug, owner=True)
    if request.method == "POST":
        review = scoped(Review, member.business_id, request.form.get("review", type=int))
        if request.form.get("action") == "report":
            review.reported = True
        else:
            review.response = field("response", 1500)
        save("review.updated", member, review_id=review.id)
        return redirect(url_for("workspace.reviews", slug=slug))
    page = db.paginate(select(Review).where(Review.business_id == member.business_id).options(
        db.joinedload(Review.user)
    ).order_by(Review.id.desc()), per_page=20, error_out=False)
    return view("reviews.html", member, page=page)


@bp.get("/<slug>/help")
@login_required
def help_page(slug):
    setting = db.session.get(PlatformSetting, "support_email")
    return view("help.html", membership(slug), support_email=setting.value if setting else None)
