import re

from flask import request
from sqlalchemy import select

from .extensions import db
from .helpers import InputError, field, integer, minor_units, normalized_email, scoped, upload, website, zone
from .models import Business, Category, Employee, ServiceCategory


def numeric(name, low, high):
    return integer(request.form.get(name), low, high, name.replace("_", " "))


def profile_fields(business):
    name = field("name", 100, True)
    slug = field("slug", 80).lower() or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:80]
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise InputError("Use letters, numbers and single hyphens for the booking link.")
    if db.session.scalar(select(Business.id).where(Business.slug == slug, Business.id != (business.id or 0))):
        raise InputError("That booking link is already in use.")
    tz = field("timezone", 64, True)
    zone(tz)
    currency = field("currency", 3, True).upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise InputError("Enter a three-letter currency code.")
    if business.published and currency != business.currency:
        raise InputError("Currency is fixed once a business is published.")
    category_id = request.form.get("category", type=int)
    if not category_id or not db.session.get(Category, category_id):
        raise InputError("Select a business category.")
    address = field("address", 240)
    online = "online" in request.form
    if not (address or online):
        raise InputError("Enter a location or select online services.")
    email = field("email", 254)
    business.name = name
    business.slug = slug
    business.category_id = category_id
    business.timezone = tz
    business.currency = currency
    business.description = field("description", 3000)
    business.address = address
    business.online = online
    business.phone = field("phone", 35)
    business.email = normalized_email(email) if email else ""
    business.website = website(field("website", 500))


def appearance_fields(business):
    slug = field("slug", 80, True).lower()
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise InputError("Use letters, numbers and single hyphens for the booking link.")
    if db.session.scalar(select(Business.id).where(Business.slug == slug, Business.id != business.id)):
        raise InputError("That booking link is already in use.")
    accent = field("accent", 7, True)
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        raise InputError("Choose a valid brand color.")
    business.slug = slug
    business.accent = accent
    business.logo = upload("logo") or business.logo
    business.cover = upload("cover") or business.cover


def service_fields(service, business):
    ids = {integer(value, 1, 2_147_483_647, "staff ID") for value in request.form.getlist("employees")}
    employees = db.session.scalars(select(Employee).where(
        Employee.business_id == business.id, Employee.active.is_(True), Employee.id.in_(ids)
    )).all()
    if ids != {employee.id for employee in employees}:
        raise InputError("Choose staff from this business.")
    category = request.form.get("category", type=int)
    if category:
        scoped(ServiceCategory, business.id, category)
    service.category_id = category
    service.name = field("name", 100, True)
    service.description = field("description", 2000)
    service.location = field("location", 500)
    service.duration = numeric("duration", 5, 720)
    service.price = minor_units(field("price", 20, True), business.currency)
    service.buffer_before = numeric("buffer_before", 0, 180)
    service.buffer_after = numeric("buffer_after", 0, 180)
    service.position = numeric("position", 0, 9999)
    service.online = "online" in request.form
    service.employees = employees
    service.image = upload("image") or service.image or ""


def rule_fields(settings):
    settings.notice_minutes = numeric("notice_minutes", 0, 10080)
    settings.horizon_days = numeric("horizon_days", 1, 365)
    settings.interval_minutes = numeric("interval_minutes", 5, 120)
    settings.cancellation_minutes = numeric("cancellation_minutes", 0, 43200)
    settings.require_confirmation = "require_confirmation" in request.form
    settings.policy = field("policy", 1500)
    reminders = field("reminder_hours", 80, True).split(",")
    settings.reminder_hours = ",".join(str(hour) for hour in sorted({integer(value, 1, 168, "reminder hours") for value in reminders}))


def clock_minutes(value):
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d|24:00", value):
        raise InputError("Enter times as HH:MM, using 24:00 for the end of the day.")
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


def interval(starts, ends):
    left, right = clock_minutes(starts), clock_minutes(ends)
    if left >= right:
        raise InputError("End time must be after start time.")
    return left, right


def weekly_fields():
    rows = []
    for weekday in range(7):
        intervals = [interval(*part.strip().split("-")) for part in field(f"day_{weekday}", 180).split(",")
                     if part.strip() and part.count("-") == 1]
        expected = [part for part in request.form.get(f"day_{weekday}", "").split(",") if part.strip()]
        if len(intervals) != len(expected):
            raise InputError("Enter schedule intervals as 09:00-13:00, 14:00-17:00.")
        intervals.sort()
        if any(previous[1] > following[0] for previous, following in zip(intervals, intervals[1:])):
            raise InputError("Schedule intervals cannot overlap.")
        rows.extend((weekday, left, right) for left, right in intervals)
    return rows


def weekly_text(hours):
    def clock(minute):
        return f"{minute // 60:02d}:{minute % 60:02d}"
    return [", ".join(f"{clock(row.start_minute)}-{clock(row.end_minute)}" for row in hours if row.weekday == day)
            for day in range(7)]
