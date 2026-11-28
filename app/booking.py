from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import or_, select, text
from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeoutError

from .extensions import db
from .helpers import InputError, audit, customer_for_user, zone
from .models import (
    BLOCKING, Appointment, AppointmentHistory, BlockedTime, Business, BusinessHour, Customer, Employee,
    EmployeeHour, Holiday, Member, ScheduleException, Service, TimeOff, User, now,
)

UTC = timezone.utc
MINUTE = timedelta(minutes=1)
TRANSITIONS = {
    "pending": {"confirmed", "rejected", "cancelled"},
    "confirmed": {"in_progress", "completed", "no_show", "cancelled"},
    "in_progress": {"completed", "no_show"},
}
LIVE = {"pending", "confirmed"}


class Conflict(InputError):
    pass


class Forbidden(InputError):
    pass


@contextmanager
def write_transaction():
    db.session.rollback()
    try:
        if db.engine.dialect.name == "sqlite":
            db.session.execute(text("BEGIN IMMEDIATE"))
        else:
            db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
            # The same application-wide lock guards booking and schedule writes
            # across all workers. Subsequent reads see the previous holder's commit.
            db.session.execute(text("SELECT pg_advisory_xact_lock(1297044050, 1)"))
        yield
        db.session.commit()
    except PoolTimeoutError as exc:
        db.session.rollback()
        raise Conflict("The booking system is busy. Please try again.") from exc
    except DBAPIError as exc:
        db.session.rollback()
        sqlite_code = getattr(exc.orig, "sqlite_errorcode", 0) & 255
        sqlstate = getattr(exc.orig, "sqlstate", None)
        if sqlite_code in {5, 6} or sqlstate in {"55P03", "40P01", "40001"}:
            raise Conflict("The booking system is busy. Please try again.") from exc
        raise
    except BaseException:
        db.session.rollback()
        raise


def wall_times(value, tz):
    results = set()
    for fold in (0, 1):
        instant = value.replace(tzinfo=tz, fold=fold).astimezone(UTC)
        if instant.astimezone(tz).replace(tzinfo=None) == value:
            results.add(instant.replace(tzinfo=None))
    return sorted(results)


def merge_intervals(intervals):
    result = []
    for start, end in sorted(intervals):
        if result and start <= result[-1][1]:
            start, end = result[-1][0], max(result[-1][1], end)
            result.pop()
        result.append((start, end))
    return result


def working_intervals(day, hours, tz):
    midnight = datetime.combine(day, time.min)
    intervals = []
    for hour in hours:
        start = midnight + hour.start_minute * MINUTE
        stop = midnight + hour.end_minute * MINUTE
        starts, ends = wall_times(start, tz), wall_times(stop, tz)
        if len(starts) == len(ends) == 1 and ends[0] - starts[0] == stop - start:
            intervals.append((starts[0], ends[0]))
        else:
            while start < stop:
                intervals.extend((point, point + MINUTE) for point in wall_times(start, tz))
                start += MINUTE
    return merge_intervals(intervals)


def slots(business, service, day, employee_id=None, exclude=None, snapshot=None, manual=False, clock=None):
    clock = clock or now()
    tz = zone(business.timezone)
    today = clock.replace(tzinfo=UTC).astimezone(tz).date()
    if not today <= day <= today + timedelta(days=business.settings.horizon_days):
        return []
    if db.session.scalar(select(Holiday.id).where(Holiday.business_id == business.id, Holiday.day == day)):
        return []
    staff = [employee for employee in service.employees if employee.active and employee.business_id == business.id
             and (employee_id is None or employee.id == employee_id)]
    if not staff:
        return []
    staff_ids = [employee.id for employee in staff]
    business_hours = db.session.scalars(select(BusinessHour).where(
        BusinessHour.business_id == business.id, BusinessHour.weekday == day.weekday()
    )).all()
    if not business_hours:
        return []
    employees_hours = db.session.scalars(select(EmployeeHour).where(
        EmployeeHour.employee_id.in_(staff_ids), EmployeeHour.weekday == day.weekday()
    )).all()
    away = set(db.session.scalars(select(TimeOff.employee_id).where(
        TimeOff.employee_id.in_(staff_ids), TimeOff.status == "approved", TimeOff.start_day <= day, TimeOff.end_day >= day
    )))
    exceptions = db.session.scalars(select(ScheduleException).where(
        ScheduleException.business_id == business.id, ScheduleException.day == day
    )).all()
    midnight = datetime.combine(day, time.min)
    low, high = midnight - timedelta(days=1), midnight + timedelta(days=2)
    blocks = db.session.scalars(select(BlockedTime).where(
        BlockedTime.business_id == business.id, BlockedTime.starts_at < high, BlockedTime.ends_at > low,
        or_(BlockedTime.employee_id.is_(None), BlockedTime.employee_id.in_(staff_ids)),
    )).all()
    query = select(Appointment.employee_id, Appointment.occupied_from, Appointment.occupied_to).where(
        Appointment.business_id == business.id, Appointment.employee_id.in_(staff_ids),
        Appointment.status.in_(BLOCKING), Appointment.occupied_from < high, Appointment.occupied_to > low,
    )
    if exclude is not None:
        query = query.where(Appointment.id != exclude)
    booked = db.session.execute(query).all()
    business_windows = working_intervals(day, business_hours, tz)
    minimum = clock + (0 if manual else business.settings.notice_minutes) * MINUTE
    duration = snapshot or service
    starts = [point for offset in range(0, 1440, business.settings.interval_minutes)
              for point in wall_times(midnight + offset * MINUTE, tz) if point >= minimum]
    output = []
    for employee in staff:
        if employee.id in away:
            continue
        employee_windows = working_intervals(day, [h for h in employees_hours if h.employee_id == employee.id], tz)
        unavailable = [(row[1], row[2]) for row in booked if row.employee_id == employee.id]
        unavailable.extend((b.starts_at, b.ends_at) for b in blocks if b.employee_id in (None, employee.id))
        unavailable.extend(working_intervals(day, [e for e in exceptions if e.employee_id in (None, employee.id)], tz))
        for start in starts:
            left = start - duration.buffer_before * MINUTE
            right = start + (duration.duration + duration.buffer_after) * MINUTE
            if not all(any(a <= left and right <= b for a, b in windows) for windows in (business_windows, employee_windows)):
                continue
            if any(left < b and a < right for a, b in unavailable):
                continue
            output.append((start, employee.id))
    return sorted(output)


def choose_slot(business, service, starts_at, employee_id, **kwargs):
    day = starts_at.replace(tzinfo=UTC).astimezone(zone(business.timezone)).date()
    match = next((staff for start, staff in slots(business, service, day, employee_id, **kwargs)
                  if start == starts_at), None)
    if match is None:
        raise Conflict("This time slot is no longer available. Please choose another time.")
    return match


def resolve_actor(actor_id, business_id):
    actor = db.session.get(User, actor_id)
    if not actor or not actor.is_active:
        raise Forbidden("Sign in with an active account to manage appointments.")
    member = db.session.scalar(select(Member).where(Member.business_id == business_id, Member.user_id == actor_id))
    return actor, member


def notify_change(item, actor_id, action, details=None, previous_employee=None):
    from .notifications import enqueue
    db.session.flush()
    db.session.add(AppointmentHistory(appointment_id=item.id, actor_id=actor_id, action=action, details=details or {}))
    audit(f"appointment.{action}", actor_id, item.business_id, appointment_id=item.id)
    targets = {item.customer.user_id, item.employee.user_id, previous_employee}
    targets.update(db.session.scalars(select(Member.user_id).where(Member.business_id == item.business_id, Member.role == "owner")))
    for target in targets - {None}:
        enqueue(target, f"{item.service_name} at {item.business.name} · {action.replace('_', ' ')}.")


def ensure_customer_available(customer, start, duration, exclude=None):
    if not customer.id:
        return
    query = select(Appointment.id).where(
        Appointment.customer_id == customer.id,
        Appointment.starts_at < start + duration * MINUTE, Appointment.ends_at > start,
        Appointment.status.in_(BLOCKING),
    )
    if exclude is not None:
        query = query.where(Appointment.id != exclude)
    if db.session.scalar(query.limit(1)):
        raise Conflict("The customer already has an appointment during this time.")


def set_times(item, start):
    item.starts_at = start
    item.ends_at = start + item.duration * MINUTE
    item.occupied_from = start - item.buffer_before * MINUTE
    item.occupied_to = item.ends_at + item.buffer_after * MINUTE


def create_booking(business_id, actor_id, service_id, employee_id, starts_at, request_key, customer_id=None):
    with write_transaction():
        actor, member = resolve_actor(actor_id, business_id)
        business = db.session.get(Business, business_id)
        service = db.session.get(Service, service_id)
        manual = customer_id is not None
        if manual and (member is None or member.role != "owner"):
            raise Forbidden("Only owners can create appointments on behalf of customers.")
        if not business or business.suspended or (not manual and not business.published):
            raise Forbidden("This business is unavailable.")
        existing = db.session.scalar(select(Appointment).where(
            Appointment.business_id == business_id, Appointment.actor_id == actor_id, Appointment.request_key == request_key
        ))
        if existing:
            if existing.service_id == service_id and (customer_id is None or existing.customer_id == customer_id):
                return existing
            raise Conflict("This booking request was already used.")
        if not service or service.business_id != business_id or not service.active or (not manual and not service.online):
            raise InputError("Choose an available service.")
        staff = choose_slot(business, service, starts_at, employee_id, manual=manual)
        customer = db.session.get(Customer, customer_id) if manual else customer_for_user(business_id, actor)
        if not customer or customer.business_id != business_id or customer.archived:
            raise InputError("Choose an active customer.")
        ensure_customer_available(customer, starts_at, service.duration)
        item = Appointment(
            business_id=business_id, employee_id=staff, customer=customer, service_id=service.id, actor_id=actor_id,
            request_key=request_key, service_name=service.name, currency=business.currency, price=service.price,
            duration=service.duration, buffer_before=service.buffer_before, buffer_after=service.buffer_after,
            status="pending" if business.settings.require_confirmation and not manual else "confirmed",
        )
        set_times(item, starts_at)
        db.session.add(item)
        notify_change(item, actor_id, item.status)
        return item


def change_booking(appointment_id, actor_id, *, status=None, starts_at=None, employee_id=None, workspace_id=None):
    with write_transaction():
        item = db.session.get(Appointment, appointment_id)
        if not item or item.business.suspended or (workspace_id is not None and item.business_id != workspace_id):
            raise Forbidden("This appointment is unavailable.")
        _, member = resolve_actor(actor_id, item.business_id)
        owner = workspace_id is not None and member and member.role == "owner"
        employee = workspace_id is not None and member and item.employee.active and item.employee.user_id == actor_id
        customer = workspace_id is None and item.customer.user_id == actor_id
        if not (owner or employee or customer):
            raise Forbidden("This appointment is unavailable.")
        if customer and (not item.status in LIVE or item.starts_at <= now()
                         or item.starts_at < now() + item.business.settings.cancellation_minutes * MINUTE):
            raise Conflict("The deadline for online changes has passed. Contact the business for help.")
        if starts_at is not None:
            if not (owner or customer) or item.status not in LIVE or item.starts_at <= now():
                raise Forbidden("You cannot reschedule this appointment.")
            if (not item.service.active or (customer and not item.service.online)):
                raise InputError("This service is no longer available for rescheduling.")
            old = {"starts_at": item.starts_at.isoformat(), "employee_id": item.employee_id}
            requested_employee = employee_id if employee_id is not None else item.employee_id
            new_employee = choose_slot(item.business, item.service, starts_at, requested_employee,
                                       exclude=item.id, snapshot=item, manual=bool(owner))
            ensure_customer_available(item.customer, starts_at, item.duration, exclude=item.id)
            previous_employee = item.employee.user_id
            item.employee = db.session.get(Employee, new_employee)
            set_times(item, starts_at)
            notify_change(item, actor_id, "rescheduled", old, previous_employee)
        else:
            if status not in TRANSITIONS.get(item.status, set()):
                raise Conflict("This status change is unavailable.")
            if customer and status != "cancelled":
                raise Forbidden("Customers can only cancel appointments.")
            if employee and not owner and status not in {"in_progress", "completed", "no_show"}:
                raise Forbidden("This status requires owner access.")
            if status in {"in_progress", "completed", "no_show"} and item.starts_at > now():
                raise Conflict("This appointment has not started yet.")
            old = item.status
            item.status = status
            notify_change(item, actor_id, status, {"previous_status": old})
        return item
