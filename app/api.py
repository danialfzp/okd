from datetime import timedelta, timezone

from flask import Blueprint, abort, jsonify, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_, select

from .booking import Conflict, Forbidden, change_booking, create_booking, slots
from .extensions import db
from .helpers import InputError, assigned_employee, integer, iso_day, local_time, membership, utc_timestamp, zone
from .models import BLOCKING, Appointment, BlockedTime, Business, Customer, Employee, Holiday, Notification, ScheduleException, Service, TimeOff
from .public import public_businesses, public_services

bp = Blueprint("api", __name__, url_prefix="/api")


def result(data, status=200):
    return jsonify(data=data), status


@bp.errorhandler(InputError)
def invalid(error):
    code = 409 if isinstance(error, Conflict) else 403 if isinstance(error, Forbidden) else 400
    return jsonify(error=str(error)), code


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise InputError("Send a JSON object.")
    return data


def ident(value, name):
    return integer(value, 1, 2_147_483_647, name)


def optional_id(value, name):
    return ident(value, name) if value not in (None, "") else None


def utc_json(value):
    return value.replace(tzinfo=timezone.utc).isoformat()


@bp.get("/businesses")
def businesses():
    page = max(1, request.args.get("page", 1, type=int))
    query = public_businesses().order_by(Business.name, Business.id)
    if search := request.args.get("q", "")[:100]:
        query = query.where(Business.name.icontains(search, autoescape=True))
    records = db.paginate(query, page=page, per_page=20, error_out=False)
    return result({"items": [{"id": b.id, "name": b.name, "slug": b.slug, "timezone": b.timezone} for b in records],
                   "has_next": records.has_next})


@bp.get("/services")
def services():
    business_id = ident(request.args.get("business"), "business")
    db.first_or_404(public_businesses().where(Business.id == business_id))
    return result([{"id": s.id, "name": s.name, "duration": s.duration, "price": s.price} for s in
                   db.session.scalars(public_services(business_id))])


@bp.get("/availability")
def availability():
    business_id = ident(request.args.get("business"), "business")
    day = iso_day(request.args.get("day"))
    service_id = ident(request.args.get("service"), "service")
    employee_id = optional_id(request.args.get("employee"), "employee")
    appointment_id = optional_id(request.args.get("appointment"), "appointment")
    manual = request.args.get("workspace") == "1"
    snapshot = None
    if manual:
        if not current_user.is_authenticated:
            abort(401)
        business = membership(business_id=business_id, owner=True).business
    else:
        business = db.first_or_404(public_businesses().where(Business.id == business_id))
    service = db.session.scalar(select(Service).where(Service.id == service_id, Service.business_id == business.id,
                                                     Service.active.is_(True)))
    if not service or (not manual and not service.online):
        abort(404)
    if appointment_id:
        if not current_user.is_authenticated:
            abort(401)
        snapshot = db.session.scalar(select(Appointment).join(Customer).where(
            Appointment.id == appointment_id, Appointment.business_id == business.id, Appointment.service_id == service.id,
            *([] if manual else [Customer.user_id == current_user.id]),
        ))
        if not snapshot:
            abort(404)
    available = slots(business, service, day, employee_id, exclude=appointment_id, snapshot=snapshot, manual=manual)
    customer_id = optional_id(request.args.get("customer"), "customer") if manual else None
    if available and (customer_id or snapshot or (current_user.is_authenticated and not manual)):
        customer = (select(Customer.id).where(Customer.id == customer_id) if customer_id else
                    select(Customer.id).where(Customer.id == snapshot.customer_id) if snapshot else
                    select(Customer.id).where(Customer.user_id == current_user.id))
        duration = timedelta(minutes=(snapshot or service).duration)
        query = select(Appointment.starts_at, Appointment.ends_at).where(
            Appointment.customer_id.in_(customer.where(Customer.business_id == business_id)),
            Appointment.starts_at < available[-1][0] + duration, Appointment.ends_at > available[0][0],
            Appointment.status.in_(BLOCKING),
        )
        if appointment_id:
            query = query.where(Appointment.id != appointment_id)
        occupied = db.session.execute(query).all()
        available = [(start, staff) for start, staff in available
                     if not any(start < end and left < start + duration for left, end in occupied)]
    labels = {e.id: e.name for e in service.employees}
    options = {}
    for start, staff in available:
        stamp = utc_json(start)
        if not employee_id and not appointment_id and stamp in options:
            continue
        index = (stamp, staff) if appointment_id else stamp
        options[index] = {"time": stamp, "employee": staff, "employee_name": labels[staff],
                          "label": local_time(start, business.timezone, "%H:%M %Z")}
    return result(list(options.values()))


@bp.post("/appointments")
@login_required
def create():
    data = body()
    key = data.get("request_key")
    if not isinstance(key, str) or len(key) != 32 or any(ch not in "abcdef0123456789" for ch in key):
        raise InputError("Reload the booking page and try again.")
    item = create_booking(ident(data.get("business"), "business"), current_user.id, ident(data.get("service"), "service"),
                          optional_id(data.get("employee"), "employee"), utc_timestamp(data.get("time")), key,
                          optional_id(data.get("customer"), "customer"))
    target = url_for("workspace.appointment", slug=item.business.slug, appointment_id=item.id) if data.get("customer") else url_for(
        "account.appointment", appointment_id=item.id, booked=1
    )
    return result({"id": item.id, "status": item.status, "url": target}, 201)


@bp.patch("/appointments/<int:appointment_id>")
@login_required
def modify(appointment_id):
    data = body()
    workspace_id = optional_id(data.get("workspace"), "workspace")
    status = data.get("status")
    if status is not None and not isinstance(status, str):
        raise InputError("Choose a valid status.")
    item = change_booking(appointment_id, current_user.id, status=status, workspace_id=workspace_id,
                          starts_at=utc_timestamp(data["time"]) if "time" in data else None,
                          employee_id=optional_id(data.get("employee"), "employee"))
    return result({"id": item.id, "status": item.status, "time": utc_json(item.starts_at)})


@bp.post("/appointments/<int:appointment_id>/cancel")
@login_required
def cancel(appointment_id):
    item = change_booking(appointment_id, current_user.id, status="cancelled")
    return result({"id": item.id, "status": item.status})


@bp.get("/calendar/events")
@login_required
def events():
    member = membership(business_id=ident(request.args.get("workspace"), "workspace"))
    business = member.business
    employee = assigned_employee(member) if member.role == "employee" else None
    if member.role == "employee" and not employee:
        return result([])
    start, end = utc_timestamp(request.args.get("start")), utc_timestamp(request.args.get("end"))
    if not timedelta(0) < end - start <= timedelta(days=63):
        raise InputError("Choose a calendar range of at most 63 days.")
    employee_id = employee.id if employee else optional_id(request.args.get("employee"), "employee")
    service_id = optional_id(request.args.get("service"), "service")
    status = request.args.get("status")
    query = select(Appointment).where(Appointment.business_id == business.id, Appointment.starts_at < end,
                                     Appointment.ends_at > start).options(
        db.joinedload(Appointment.customer), db.joinedload(Appointment.employee)
    )
    if employee_id:
        query = query.where(Appointment.employee_id == employee_id)
    if service_id:
        query = query.where(Appointment.service_id == service_id)
    if status:
        query = query.where(Appointment.status == status)
    output = []
    for item in db.session.scalars(query.order_by(Appointment.starts_at).limit(3000)):
        output.append({"id": str(item.id), "title": f"{item.customer.name} · {item.service_name}",
                       "start": utc_json(item.starts_at), "end": utc_json(item.ends_at),
                       "url": url_for("workspace.appointment", slug=business.slug, appointment_id=item.id),
                       "editable": member.role == "owner" and item.status in {"pending", "confirmed"},
                       "durationEditable": False, "classNames": [f"event-{item.status}"],
                       "extendedProps": {"staff": item.employee.name, "status": item.status, "duration": item.duration}})
    block_query = select(BlockedTime).where(BlockedTime.business_id == business.id, BlockedTime.starts_at < end, BlockedTime.ends_at > start)
    if employee_id:
        block_query = block_query.where(or_(BlockedTime.employee_id == employee_id, BlockedTime.employee_id.is_(None)))
    output.extend({"title": b.reason or "Blocked time", "start": utc_json(b.starts_at), "end": utc_json(b.ends_at),
                   "editable": False, "display": "background"} for b in db.session.scalars(block_query))
    tz = zone(business.timezone)
    first, last = (point.replace(tzinfo=timezone.utc).astimezone(tz).date() for point in (start, end))
    for holiday in db.session.scalars(select(Holiday).where(Holiday.business_id == business.id, Holiday.day.between(first, last))):
        output.append({"title": holiday.reason or "Holiday", "start": holiday.day.isoformat(),
                       "allDay": True, "editable": False, "classNames": ["event-holiday"]})
    exception_query = select(ScheduleException).where(ScheduleException.business_id == business.id,
                                                      ScheduleException.day.between(first, last))
    if employee_id:
        exception_query = exception_query.where(or_(ScheduleException.employee_id.is_(None), ScheduleException.employee_id == employee_id))
    from .booking import working_intervals
    for exception in db.session.scalars(exception_query):
        for left, right in working_intervals(exception.day, [exception], tz):
            output.append({"title": exception.reason or "Schedule exception", "start": utc_json(left),
                           "end": utc_json(right), "editable": False, "display": "background"})
    away = select(TimeOff).join(Employee).where(Employee.business_id == business.id, TimeOff.status == "approved",
                                              TimeOff.start_day <= last, TimeOff.end_day >= first)
    if employee_id:
        away = away.where(TimeOff.employee_id == employee_id)
    for item in db.session.scalars(away):
        output.append({"title": "Staff time off", "start": item.start_day.isoformat(),
                       "end": (item.end_day + timedelta(days=1)).isoformat(), "allDay": True, "editable": False})
    return result(output)


@bp.get("/dashboard/statistics")
@login_required
def statistics():
    from .analytics import dashboard
    member = membership(business_id=ident(request.args.get("workspace"), "workspace"), owner=True)
    return result(dashboard(member.business))


@bp.get("/notifications")
@login_required
def notifications():
    rows = db.session.scalars(select(Notification).where(Notification.user_id == current_user.id).order_by(
        Notification.id.desc()
    ).limit(50))
    return result([{"id": n.id, "body": n.body, "read": n.read, "created_at": utc_json(n.created_at)} for n in rows])
