import smtplib
from datetime import timedelta
from email.message import EmailMessage

from flask import current_app
from sqlalchemy import or_, select

from .booking import write_transaction
from .extensions import db
from .models import Appointment, Notification, NotificationPreference, User, now


def send_mail(recipient, subject, body):
    config = current_app.config
    if not config["SMTP_HOST"] or not config["SMTP_FROM"]:
        return False
    message = EmailMessage()
    message["From"] = config["SMTP_FROM"]
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    with smtplib.SMTP(config["SMTP_HOST"], config["SMTP_PORT"], timeout=10) as smtp:
        if config["SMTP_STARTTLS"]:
            smtp.starttls()
        if config["SMTP_USERNAME"]:
            smtp.login(config["SMTP_USERNAME"], config["SMTP_PASSWORD"] or "")
        smtp.send_message(message)
    return True


def enqueue(user_id, body, key=None, reminder=False):
    preference = db.session.scalar(select(NotificationPreference).where(NotificationPreference.user_id == user_id))
    if reminder and preference and not preference.reminders:
        return False
    if key and db.session.scalar(select(Notification.id).where(Notification.dedupe_key == key)):
        return False
    db.session.add(Notification(user_id=user_id, body=body, dedupe_key=key, email_pending=bool(preference and preference.email)))
    return True


def run_reminders():
    clock = now()
    with write_transaction():
        appointments = db.session.scalars(select(Appointment).where(
            Appointment.starts_at > clock, Appointment.starts_at <= clock + timedelta(days=7),
            Appointment.status == "confirmed",
        ).options(db.joinedload(Appointment.customer), db.joinedload(Appointment.business),
                  db.joinedload(Appointment.employee))).all()
        count = 0
        for item in appointments:
            if item.business.suspended:
                continue
            for hour in sorted(map(int, item.business.settings.reminder_hours.split(","))):
                if not clock + timedelta(hours=max(0, hour - 1)) < item.starts_at <= clock + timedelta(hours=hour):
                    continue
                for target in {item.customer.user_id, item.employee.user_id} - {None}:
                    key = f"reminder:{item.id}:{item.starts_at.isoformat()}:{hour}:{target}"
                    count += enqueue(target, f"Upcoming appointment · {item.service_name} at {item.business.name}.", key, reminder=True)
    return count


def deliver_pending():
    if not current_app.config["SMTP_HOST"] or not current_app.config["SMTP_FROM"]:
        return 0
    clock = now()
    with write_transaction():
        rows = db.session.scalars(select(Notification).where(
            Notification.email_pending.is_(True),
            or_(Notification.claimed_at.is_(None), Notification.claimed_at < clock - timedelta(hours=1)),
        ).order_by(Notification.id).limit(20)).all()
        batch = []
        for row in rows:
            user = db.session.get(User, row.user_id)
            preference = db.session.scalar(select(NotificationPreference).where(NotificationPreference.user_id == row.user_id))
            if user and user.is_active and preference and preference.email:
                row.claimed_at = clock
                batch.append((row.id, user.email, row.body))
            else:
                row.email_pending = False
    count = 0
    for record_id, email, body in batch:
        try:
            sent = send_mail(email, "Morrow notification", body)
        except (OSError, smtplib.SMTPException):
            current_app.logger.warning("SMTP delivery failed for notification %s", record_id)
            continue
        if sent:
            row = db.session.get(Notification, record_id)
            if row and row.claimed_at == clock:
                row.email_pending = False
                db.session.commit()
                count += 1
    return count
