import csv
import io
import re
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, DecimalException, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Response, abort, current_app, request
from flask_login import current_user
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select

from .extensions import db
from .models import AuditLog, Business, Customer, Employee, Member


class InputError(ValueError):
    pass


def field(name, length, required=False, source=None):
    values = request.form if source is None else source
    value = values.get(name, "")
    if not isinstance(value, str):
        raise InputError(f"Enter a valid {name.replace('_', ' ')}.")
    value = value.strip()
    if len(value) > length or (required and not value):
        raise InputError(f"Enter {name.replace('_', ' ')} using at most {length} characters.")
    return value


def integer(value, low, high, label):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise InputError(f"Enter a whole number for {label}.")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise InputError(f"Enter a whole number for {label}.") from None
    if not low <= result <= high:
        raise InputError(f"{label.capitalize()} must be between {low} and {high}.")
    return result


def iso_day(value):
    try:
        parsed = date.fromisoformat(value)
        if not 1900 <= parsed.year <= 9998:
            raise ValueError
        return parsed
    except (TypeError, ValueError):
        raise InputError("Choose a valid date.") from None


def utc_timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or not 1900 <= parsed.year <= 9998:
            raise ValueError
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        raise InputError("Choose a valid time slot.") from None


def zone(value):
    try:
        return ZoneInfo(value)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise InputError("Enter a valid IANA time zone, such as America/New_York.") from None


def normalized_email(value):
    value = value.strip().lower()
    if len(value) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        raise InputError("Enter a valid email address.")
    return value


def website(value):
    if value:
        try:
            parsed = urlsplit(value)
        except ValueError:
            raise InputError("Enter a valid website URL.") from None
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise InputError("Enter a website URL starting with https:// or http://.")
    return value


def scoped(model, business_id, record_id):
    row = db.session.scalar(select(model).where(model.business_id == business_id, model.id == record_id))
    if row is None:
        abort(404)
    return row


def membership(slug=None, business_id=None, owner=False):
    query = select(Member).join(Business).where(Member.user_id == current_user.id, Business.suspended.is_(False))
    query = query.where(Business.id == business_id) if slug is None else query.where(Business.slug == slug)
    member = db.session.scalar(query)
    if member is None or (owner and member.role != "owner"):
        abort(403)
    return member


def assigned_employee(member):
    return db.session.scalar(select(Employee).where(
        Employee.business_id == member.business_id, Employee.user_id == member.user_id, Employee.active.is_(True)
    ))


def customer_for_user(business_id, user):
    customer = db.session.scalar(select(Customer).where(Customer.business_id == business_id, Customer.user_id == user.id))
    if customer is None:
        customer = Customer(business_id=business_id, user_id=user.id, email=user.email, name=user.name, phone=user.phone)
        db.session.add(customer)
    customer.archived = False
    return customer


def audit(event, actor_id=None, business_id=None, **details):
    db.session.add(AuditLog(event=event, actor_id=actor_id, business_id=business_id, details=details))


def upload(name):
    file = request.files.get(name)
    if not file or not file.filename:
        return None
    try:
        with Image.open(file.stream) as original:
            if original.format not in {"JPEG", "PNG", "WEBP"} or original.width * original.height > 16_000_000:
                raise InputError("Upload a JPG, PNG or WebP image of at most 16 megapixels.")
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((1600, 1000))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise InputError("Upload a readable JPG, PNG or WebP image.") from None
    storage = Path(current_app.instance_path, "uploads")
    storage.mkdir(exist_ok=True)
    key = f"{uuid.uuid4().hex}.jpg"
    image.save(storage / key, format="JPEG", quality=86, optimize=True)
    return key


def minor_units(value, currency):
    digits = currency_digits(currency)
    try:
        result = Decimal(value) * (10 ** digits)
        if not result.is_finite() or result != result.to_integral_value() or not 0 <= result <= 100_000_000:
            raise InvalidOperation
    except (DecimalException, ValueError):
        raise InputError(f"Enter a valid price using at most {digits} decimal places.") from None
    return int(result)


def currency_digits(currency):
    return {"JPY": 0, "KRW": 0, "KWD": 3, "BHD": 3, "OMR": 3}.get(currency, 2)


def money(amount, currency):
    digits = currency_digits(currency)
    return f"{currency} {Decimal(amount).scaleb(-digits):,.{digits}f}"


def local_time(dt, timezone_name, pattern="%b %d, %Y · %H:%M"):
    return dt.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(timezone_name)).strftime(pattern)


def status_label(value):
    return value.replace("_", " ").capitalize()


def csv_file(filename, rows):
    def safe(value):
        text = str(value) if value is not None else ""
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text

    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerows([safe(value) for value in row] for row in rows)
    return Response(stream.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def ics_file(appointments):
    def safe(value):
        return value.replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Morrow//Appointments//EN", "CALSCALE:GREGORIAN"]
    from .models import now
    for item in appointments:
        lines.extend([
            "BEGIN:VEVENT", f"UID:appointment-{item.id}@morrow",
            f"DTSTAMP:{now():%Y%m%dT%H%M%SZ}", f"DTSTART:{item.starts_at:%Y%m%dT%H%M%SZ}",
            f"DTEND:{item.ends_at:%Y%m%dT%H%M%SZ}", f"SUMMARY:{safe(item.service_name)}",
            f"LOCATION:{safe(item.business.name)}", "END:VEVENT",
        ])
    lines.append("END:VCALENDAR")
    return Response("\r\n".join(lines) + "\r\n", mimetype="text/calendar", headers={"Content-Disposition": 'attachment; filename="appointments.ics"'})
