import uuid
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_from_directory, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from .analytics import dashboard, range_days, utc_range
from .booking import Forbidden, TRANSITIONS, change_booking, write_transaction
from .business_forms import appearance_fields, profile_fields, rule_fields, service_fields, weekly_fields
from .extensions import db
from .helpers import InputError, assigned_employee, audit, csv_file, ics_file, membership, scoped
from .models import (
    STATUSES, Appointment, AppointmentHistory, Business, BusinessHour, BusinessSettings, Category, Customer,
    Employee, EmployeeHour, Member, Service, ServiceCategory, now,
)
from .public import booking_context

bp = Blueprint("workspace", __name__, url_prefix="/workspace")
STEPS = {2: "Business information", 3: "Branding", 4: "Services", 5: "Availability", 6: "Review and launch"}


@bp.errorhandler(InputError)
def invalid(error):
    from .booking import Conflict
    code = 403 if isinstance(error, Forbidden) else 409 if isinstance(error, Conflict) else 400
    return render_template("error.html", code=code, description=str(error)), code


def view(template, member, **context):
    return render_template(template, member=member, business=member.business, **context)


def save(event, member, **details):
    audit(event, current_user.id, member.business_id, **details)
    db.session.commit()
    flash("Changes saved.", "success")


def categories():
    return db.session.scalars(select(Category).order_by(Category.name)).all()


def staff_for(business_id, active=False):
    query = select(Employee).where(Employee.business_id == business_id)
    if active:
        query = query.where(Employee.active.is_(True))
    return db.session.scalars(query.order_by(Employee.name)).all()


def catalog(business_id):
    return db.session.scalars(select(ServiceCategory).where(ServiceCategory.business_id == business_id).order_by(ServiceCategory.name)).all()


def services_for(business_id, active=False):
    query = select(Service).where(Service.business_id == business_id)
    if active:
        query = query.where(Service.active.is_(True))
    return db.session.scalars(query.order_by(Service.position, Service.name)).all()


def business_hours(business_id):
    return db.session.scalars(select(BusinessHour).where(BusinessHour.business_id == business_id).order_by(
        BusinessHour.weekday, BusinessHour.start_minute
    )).all()


def replace_hours(model, criterion, foreign_keys):
    rows = weekly_fields()
    db.session.execute(db.delete(model).where(criterion))
    db.session.add_all(model(**foreign_keys, weekday=day, start_minute=left, end_minute=right) for day, left, right in rows)
    return rows


@bp.route("/new", methods=["GET", "POST"])
@login_required
def create():
    business = Business(timezone="UTC", currency="USD")
    if request.method == "POST":
        actor_id, name = current_user.id, current_user.name
        try:
            with write_transaction():
                profile_fields(business)
                business.onboarding_step = 3
                business.settings = BusinessSettings()
                db.session.add(business)
                db.session.flush()
                employee = Employee(business_id=business.id, user_id=actor_id, name=name)
                db.session.add_all([Member(business_id=business.id, user_id=actor_id, role="owner"), employee])
                audit("business.created", actor_id, business.id)
            return redirect(url_for("workspace.onboarding", slug=business.slug, step=3))
        except (InputError, IntegrityError) as exc:
            flash(str(exc) if isinstance(exc, InputError) else "That booking link is already in use.", "error")
    return render_template("onboarding.html", step=2, steps=STEPS, business=business, categories=categories())


@bp.route("/<slug>/setup/<int:step>", methods=["GET", "POST"])
@login_required
def onboarding(slug, step):
    member = membership(slug, owner=True)
    business = member.business
    if business.published:
        return redirect(url_for("workspace.overview", slug=slug))
    if step not in STEPS or step > business.onboarding_step:
        return redirect(url_for("workspace.onboarding", slug=slug, step=business.onboarding_step))
    if request.method == "POST":
        actor_id = current_user.id
        try:
            with write_transaction():
                member = membership(slug, owner=True)
                business = member.business
                if step == 2:
                    profile_fields(business)
                elif step == 3:
                    appearance_fields(business)
                elif step == 4:
                    if request.form.get("action") != "continue":
                        service = Service(business_id=business.id, active=True)
                        service_fields(service, business)
                        if not service.employees:
                            raise InputError("Assign at least one employee.")
                        db.session.add(service)
                    elif not services_for(business.id, active=True):
                        raise InputError("Create a service before continuing.")
                elif step == 5:
                    rows = replace_hours(BusinessHour, BusinessHour.business_id == business.id, {"business_id": business.id})
                    if not rows:
                        raise InputError("Enter opening hours on at least one day.")
                    for employee in staff_for(business.id, active=True):
                        db.session.execute(db.delete(EmployeeHour).where(EmployeeHour.employee_id == employee.id))
                        db.session.add_all(EmployeeHour(employee_id=employee.id, weekday=day, start_minute=left, end_minute=right)
                                           for day, left, right in rows)
                    rule_fields(business.settings)
                else:
                    if not business_hours(business.id) or not any(
                        service.online and any(employee.active for employee in service.employees)
                        for service in services_for(business.id, active=True)
                    ):
                        raise InputError("Add opening hours and an online service with an active employee before publishing.")
                    business.published = True
                    audit("business.published", actor_id, business.id)
                next_step = step if step == 4 and request.form.get("action") == "add" else min(step + 1, 6)
                business.onboarding_step = max(business.onboarding_step, next_step)
            return redirect(url_for("workspace.overview", slug=business.slug) if business.published else
                            url_for("workspace.onboarding", slug=business.slug, step=next_step))
        except (InputError, IntegrityError) as exc:
            flash(str(exc) if isinstance(exc, InputError) else "Changes conflict with an existing record.", "error")
    from .business_forms import weekly_text
    from .helpers import currency_digits
    return view("onboarding.html", member, step=step, steps=STEPS, categories=categories(),
                services=services_for(business.id), staff=staff_for(business.id, active=True), service=None,
                service_categories=catalog(business.id), schedule=weekly_text(business_hours(business.id)),
                rules=business.settings, price_scale=10 ** currency_digits(business.currency))


@bp.get("/<slug>")
@login_required
def overview(slug):
    member = membership(slug)
    if member.role != "owner":
        return redirect(url_for("workspace.appointments", slug=slug))
    if not member.business.published:
        return redirect(url_for("workspace.onboarding", slug=slug, step=member.business.onboarding_step))
    query = select(Appointment).where(Appointment.business_id == member.business_id, Appointment.starts_at >= now(),
                                     Appointment.status.in_(("confirmed", "pending"))).order_by(Appointment.starts_at).limit(5)
    rows = db.session.scalars(query.options(db.joinedload(Appointment.customer), db.joinedload(Appointment.employee))).all()
    return view("overview.html", member, stats=dashboard(member.business), rows=rows,
                public_link=current_app.config["PUBLIC_ORIGIN"] + url_for("public.profile", slug=slug))


def appointment_scope(member):
    query = select(Appointment).where(Appointment.business_id == member.business_id)
    if member.role == "employee":
        employee = assigned_employee(member)
        query = query.where(Appointment.employee_id == (employee.id if employee else -1))
    return query.options(db.joinedload(Appointment.customer), db.joinedload(Appointment.employee))


@bp.get("/<slug>/search")
@login_required
def search(slug):
    member = membership(slug)
    term = request.args.get("q", "").strip()[:100]
    appointments, customers, services = [], [], []
    if term:
        appointments = db.session.scalars(appointment_scope(member).join(Customer).where(or_(
            Customer.name.icontains(term, autoescape=True), Appointment.service_name.icontains(term, autoescape=True)
        )).order_by(Appointment.starts_at.desc()).limit(12)).all()
        if member.role == "owner":
            customers = db.session.scalars(select(Customer).where(Customer.business_id == member.business_id,
                Customer.archived.is_(False), or_(Customer.name.icontains(term, autoescape=True),
                Customer.email.icontains(term, autoescape=True))).order_by(Customer.name).limit(12)).all()
            services = db.session.scalars(select(Service).where(Service.business_id == member.business_id,
                Service.name.icontains(term, autoescape=True)).order_by(Service.name).limit(12)).all()
    return view("search.html", member, search=term, appointments=appointments, customers=customers, services=services)


@bp.get("/<slug>/appointments")
@login_required
def appointments(slug):
    member = membership(slug)
    query = appointment_scope(member)
    status = request.args.get("status")
    if status in STATUSES:
        query = query.where(Appointment.status == status)
    if search := request.args.get("q", "").strip()[:100]:
        query = query.join(Customer).where(db.or_(Customer.name.icontains(search, autoescape=True), Appointment.service_name.icontains(search, autoescape=True)))
    page = db.paginate(query.order_by(Appointment.starts_at.desc(), Appointment.id.desc()), per_page=20, error_out=False)
    return view("appointments.html", member, page=page, statuses=STATUSES)


@bp.get("/<slug>/appointments/new")
@login_required
def manual(slug):
    member = membership(slug, owner=True)
    customers = db.session.scalars(select(Customer).where(Customer.business_id == member.business_id,
        Customer.archived.is_(False)).order_by(Customer.name).limit(100)).all()
    customer_id = request.args.get("customer", type=int)
    if customer_id and all(customer.id != customer_id for customer in customers):
        selected = scoped(Customer, member.business_id, customer_id)
        if not selected.archived:
            customers.append(selected)
    return render_template("book.html", **booking_context(
        member.business, services_for(member.business_id, active=True), member=member, manual=True,
        customers=customers, selected_customer=customer_id, prefill=request.args.get("day", ""),
    ))


@bp.get("/<slug>/appointments/<int:appointment_id>")
@login_required
def appointment(slug, appointment_id):
    member = membership(slug)
    item = db.first_or_404(appointment_scope(member).where(Appointment.id == appointment_id))
    statuses = TRANSITIONS.get(item.status, set())
    if member.role == "employee":
        statuses = statuses & {"in_progress", "completed", "no_show"}
    history = db.session.scalars(select(AppointmentHistory).where(AppointmentHistory.appointment_id == item.id).order_by(
        AppointmentHistory.created_at.desc()
    ).limit(30)).all()
    return view("appointment.html", member, item=item, statuses=sorted(statuses), history=history)


@bp.post("/<slug>/appointments/<int:appointment_id>/status")
@login_required
def appointment_status(slug, appointment_id):
    member = membership(slug)
    status = request.form.get("status", "")
    try:
        change_booking(appointment_id, current_user.id, status=status, workspace_id=member.business_id)
        flash("Appointment updated.", "success")
    except InputError as exc:
        flash(str(exc), "error")
    return redirect(url_for("workspace.appointment", slug=slug, appointment_id=appointment_id))


@bp.get("/<slug>/appointments/<int:appointment_id>/reschedule")
@login_required
def reschedule(slug, appointment_id):
    member = membership(slug, owner=True)
    item = db.first_or_404(appointment_scope(member).where(Appointment.id == appointment_id))
    return render_template("book.html", **booking_context(member.business, [item.service], member=member,
                           selected=item.service_id, rescheduling=item, manual=True))


@bp.get("/<slug>/calendar")
@login_required
def calendar(slug):
    member = membership(slug)
    return view("calendar.html", member, staff=staff_for(member.business_id, active=True) if member.role == "owner" else [],
                services=services_for(member.business_id), statuses=STATUSES)


@bp.get("/<slug>/calendar.ics")
@login_required
def calendar_export(slug):
    member = membership(slug)
    rows = db.session.scalars(appointment_scope(member).where(
        Appointment.status.in_(("pending", "confirmed", "in_progress")), Appointment.starts_at >= now(),
        Appointment.starts_at <= now() + timedelta(days=365),
    ).order_by(Appointment.starts_at).limit(5000)).all()
    return ics_file(rows)


@bp.get("/<slug>/analytics")
@login_required
def analytics(slug):
    member = membership(slug, owner=True)
    return view("analytics.html", member, stats=dashboard(member.business))


@bp.get("/<slug>/reports")
@login_required
def reports(slug):
    member = membership(slug, owner=True)
    return view("reports.html", member)


@bp.get("/<slug>/reports/appointments.csv")
@login_required
def report_export(slug):
    member = membership(slug, owner=True)
    lower, upper = utc_range(member.business, *range_days(member.business))
    items = db.session.scalars(appointment_scope(member).where(
        Appointment.starts_at >= lower, Appointment.starts_at < upper
    ).order_by(Appointment.starts_at).limit(25000))
    rows = [("Start UTC", "Customer", "Service", "Staff", "Status", "Estimated price (minor units)", "Currency")]
    rows.extend((r.starts_at.isoformat() + "Z", r.customer.name, r.service_name, r.employee.name, r.status, r.price, r.currency) for r in items)
    return csv_file("appointments.csv", rows)


@bp.get("/<slug>/setup/cover")
@login_required
def preview_cover(slug):
    business = membership(slug, owner=True).business
    if not business.cover:
        abort(404)
    return send_from_directory(current_app.instance_path + "/uploads", business.cover, mimetype="image/jpeg")


from . import management  # noqa: E402
