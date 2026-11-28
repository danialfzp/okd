from collections import defaultdict
from datetime import datetime, time, timedelta, timezone

from flask import request
from sqlalchemy import and_, case, func, select

from .extensions import db
from .helpers import InputError, currency_digits, iso_day, zone
from .models import Appointment, BusinessHour, Customer, Employee, EmployeeHour, STATUSES, now


def range_days(business):
    today = now().replace(tzinfo=timezone.utc).astimezone(zone(business.timezone)).date()
    choice = request.args.get("range", "30")
    if choice == "custom":
        start, end = iso_day(request.args.get("from")), iso_day(request.args.get("to"))
    else:
        start = {
            "today": today, "7": today - timedelta(days=6), "30": today - timedelta(days=29),
            "month": today.replace(day=1), "year": today.replace(month=1, day=1),
        }.get(choice, today - timedelta(days=29))
        end = today
    if not 0 <= (end - start).days <= 3650:
        raise InputError("Choose a date range of up to ten years.")
    return start, end


def utc_range(business, start, end):
    tz = zone(business.timezone)
    return tuple(datetime.combine(day, time.min, tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
                 for day in (start, end + timedelta(days=1)))


def dashboard(business):
    start, end = range_days(business)
    lower, upper = utc_range(business, start, end)
    tenant = Appointment.business_id == business.id
    scope = (tenant, Appointment.starts_at >= lower, Appointment.starts_at < upper)
    counts = dict(db.session.execute(select(Appointment.status, func.count()).where(*scope).group_by(Appointment.status)).all())
    clock = now()
    today = clock.replace(tzinfo=timezone.utc).astimezone(zone(business.timezone)).date()
    today_lower, today_upper = utc_range(business, today, today)
    total_today = db.session.scalar(select(func.count()).select_from(Appointment).where(tenant, Appointment.starts_at >= today_lower,
                                                                                    Appointment.starts_at < today_upper))
    upcoming = db.session.scalar(select(func.count()).select_from(Appointment).where(
        tenant, Appointment.starts_at >= clock, Appointment.status.in_(("pending", "confirmed"))
    ))
    customer_scope = (Customer.business_id == business.id,)
    total_customers = db.session.scalar(select(func.count()).select_from(Customer).where(*customer_scope, Customer.archived.is_(False)))
    new_customers = db.session.scalar(select(func.count()).select_from(Customer).where(
        *customer_scope, Customer.created_at >= lower, Customer.created_at < upper
    ))
    services = db.session.execute(select(Appointment.service_name, func.count().label("total")).where(
        *scope, Appointment.status.not_in(("cancelled", "rejected"))
    ).group_by(Appointment.service_name).order_by(func.count().desc()).limit(12)).all()
    employee_metrics = db.session.execute(select(
        Employee.id, Employee.name, func.count(Appointment.id),
        func.sum(case((Appointment.status == "completed", Appointment.duration), else_=0)),
    ).outerjoin(Appointment, and_(Appointment.employee_id == Employee.id, *scope)).where(
        Employee.business_id == business.id
    ).group_by(Employee.id, Employee.name).order_by(Employee.name)).all()
    business_hours = db.session.scalars(select(BusinessHour).where(BusinessHour.business_id == business.id)).all()
    employee_hours = db.session.scalars(select(EmployeeHour).join(Employee).where(Employee.business_id == business.id)).all()
    weekdays = [((end - start).days + 1 + 6 - ((day - start.weekday()) % 7)) // 7 for day in range(7)]
    capacities = defaultdict(int)
    for row in employee_hours:
        for opening in business_hours:
            if opening.weekday == row.weekday:
                capacities[row.employee_id] += weekdays[row.weekday] * max(
                    0, min(opening.end_minute, row.end_minute) - max(opening.start_minute, row.start_minute)
                )
    series = defaultdict(lambda: {"appointments": 0, "revenue": 0, "customers": 0})
    peaks = defaultdict(int)
    revenue = 0
    tz = zone(business.timezone)
    monthly = (end - start).days > 90
    cursor = start.replace(day=1) if monthly else start
    while cursor <= end:
        series[cursor.strftime("%Y-%m" if monthly else "%Y-%m-%d")]
        cursor = ((cursor.replace(day=28) + timedelta(days=4)).replace(day=1) if monthly else cursor + timedelta(days=1))
    for at, status, price in db.session.execute(select(Appointment.starts_at, Appointment.status, Appointment.price)
                                                .where(*scope).execution_options(yield_per=500)):
        local = at.replace(tzinfo=timezone.utc).astimezone(tz)
        label = local.strftime("%Y-%m" if monthly else "%Y-%m-%d")
        series[label]["appointments"] += 1
        if status not in {"cancelled", "rejected", "no_show"}:
            peaks[local.hour] += 1
        if status == "completed":
            series[label]["revenue"] += price
            revenue += price
    for at in db.session.scalars(select(Customer.created_at).where(
        *customer_scope, Customer.created_at >= lower, Customer.created_at < upper
    ).execution_options(yield_per=500)):
        label = at.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%Y-%m" if monthly else "%Y-%m-%d")
        series[label]["customers"] += 1
    attendance = counts.get("no_show", 0) + counts.get("completed", 0)
    return {
        "start": start.isoformat(), "end": end.isoformat(), "currency": business.currency,
        "currency_digits": currency_digits(business.currency),
        "today": total_today, "upcoming": upcoming, "customers": total_customers, "new_customers": new_customers,
        "completed": counts.get("completed", 0), "cancelled": counts.get("cancelled", 0),
        "no_show_rate": round(100 * counts.get("no_show", 0) / attendance, 1) if attendance else 0,
        "revenue": revenue, "statuses": {key: counts.get(key, 0) for key in STATUSES},
        "services": [list(row) for row in services],
        "employees": [{"name": name, "appointments": count, "utilization": round(100 * minutes / capacities[id], 1)
                       if capacities[id] else None} for id, name, count, minutes in employee_metrics],
        "series": [{"date": key, **value} for key, value in sorted(series.items())],
        "peaks": [{"hour": hour, "count": peaks[hour]} for hour in range(24)],
    }
