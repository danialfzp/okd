import getpass
import sqlite3
import uuid
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import click
from sqlalchemy import select

from .auth import assess_password
from .booking import set_times, write_transaction
from .extensions import db
from .helpers import normalized_email, zone
from .models import (
    Appointment, AppointmentHistory, Business, BusinessHour, BusinessSettings, Category, Customer, Employee,
    EmployeeHour, Member, Notification, Review, Service, User, now,
)
from .notifications import deliver_pending, run_reminders

CATEGORIES = ("Beauty & wellness", "Fitness", "Consulting", "Photography", "Personal care", "Education", "Professional services")


def register(app):
    @app.cli.command("seed-demo")
    def seed_command():
        if app.config["PRODUCTION"]:
            raise click.ClickException("Demo data is available in development only.")
        with write_transaction():
            if db.session.scalar(select(User.id).where(User.email == "owner@morrow.example")):
                click.echo("Demo accounts already exist.")
                return
            seed()
        click.echo("Demo ready. Sign in with owner@morrow.example, customer@morrow.example or staff@morrow.example.")
        click.echo("Shared demonstration password: MorrowDemo2026!")

    @app.cli.command("create-admin")
    @click.argument("email")
    def create_admin(email):
        email = normalized_email(email)
        password = getpass.getpass("Administrator password: ")
        assess_password(password)
        if password != getpass.getpass("Confirm password: "):
            raise click.ClickException("Passwords do not match.")
        with write_transaction():
            user = db.session.scalar(select(User).where(User.email == email))
            if user:
                raise click.ClickException("An account already uses that email.")
            user = User(name="Administrator", email=email, administrator=True)
            user.set_password(password)
            db.session.add(user)
        click.echo("Administrator created.")

    @app.cli.command("send-reminders")
    def send_reminders():
        click.echo(f"Created {run_reminders()} in-app reminders. Delivered {deliver_pending()} emails.")

    @app.cli.command("backup-db")
    @click.argument("destination", type=click.Path(path_type=Path))
    def backup(destination):
        if db.engine.dialect.name != "sqlite":
            raise click.ClickException("Use pg_dump to back up PostgreSQL. See DEPLOYMENT_OKD.md.")
        source = Path(db.engine.url.database).resolve()
        destination = destination.resolve()
        if not source.is_file() or destination.exists():
            raise click.ClickException("Use an initialized database and a new destination file.")
        with sqlite3.connect(str(source)) as original, sqlite3.connect(str(destination)) as snapshot:
            original.backup(snapshot)
        click.echo(f"Backup written to {destination}")


def seed():
    categories = {row.name: row for row in db.session.scalars(select(Category))}
    for label in CATEGORIES:
        if label not in categories:
            categories[label] = Category(name=label)
            db.session.add(categories[label])
    accounts = {}
    for identity, name in (("owner", "Alex Morgan"), ("customer", "Jamie Park"), ("staff", "Casey Ellis")):
        user = User(name=name, email=f"{identity}@morrow.example")
        user.set_password("MorrowDemo2026!")
        db.session.add(user)
        accounts[identity] = user
    db.session.flush()
    examples = [
        ("Juniper Studio", "juniper-studio", "Beauty & wellness", "Portland, OR", "Quiet, detail-oriented treatments in a light-filled studio.",
         (("Signature facial", 60, 8500), ("Brow shaping", 25, 3500), ("Restorative massage", 50, 9500))),
        ("Fieldwork Strength", "fieldwork-strength", "Fitness", "Seattle, WA", "One-to-one training built around the way you want to move.",
         (("Movement assessment", 45, 6500), ("Personal training", 60, 9000))),
        ("Daymark Photography", "daymark-photography", "Photography", "Austin, TX", "Natural-light headshots and portraits for people and small teams.",
         (("Studio headshots", 30, 12500), ("Portrait session", 60, 18000))),
    ]
    for offset, (name, slug, category, address, description, offerings) in enumerate(examples):
        tz = "America/Chicago" if offset == 2 else "America/Los_Angeles"
        business = Business(name=name, slug=slug, category=categories[category], address=address,
                            description=description, timezone=tz, published=True, onboarding_step=6, demo=True)
        business.settings = BusinessSettings(notice_minutes=30, cancellation_minutes=120)
        db.session.add(business)
        db.session.flush()
        db.session.add(Member(business_id=business.id, user_id=accounts["owner"].id, role="owner"))
        employee = Employee(business_id=business.id, user_id=accounts["staff"].id, name=accounts["staff"].name,
                            bio="Appointments available Monday through Saturday.")
        customer = Customer(business_id=business.id, user_id=accounts["customer"].id,
                            name=accounts["customer"].name, email=accounts["customer"].email)
        db.session.add_all([employee, customer, Member(business_id=business.id, user_id=accounts["staff"].id, manage_hours=True)])
        db.session.flush()
        for weekday in range(6):
            for start, end in ((540, 780), (840, 1080)):
                db.session.add(BusinessHour(business_id=business.id, weekday=weekday, start_minute=start, end_minute=end))
                db.session.add(EmployeeHour(employee_id=employee.id, weekday=weekday, start_minute=start, end_minute=end))
        for index, (title, duration, price) in enumerate(offerings):
            service = Service(business_id=business.id, name=title, duration=duration, price=price,
                              description="A focused, individual appointment with your practitioner.",
                              buffer_after=10, position=index, employees=[employee])
            db.session.add(service)
            db.session.flush()
            if index:
                continue
            today = now().replace(tzinfo=timezone.utc).astimezone(zone(tz)).date()
            for days, status in ((-15, "completed"), (-9, "no_show"), (-6, "cancelled"), (-3, "completed"), (2, "confirmed"), (4, "pending")):
                day = today + timedelta(days=days)
                while day.weekday() == 6:
                    day += timedelta(days=1)
                start = datetime.combine(day, time(10), zone(tz)).astimezone(timezone.utc).replace(tzinfo=None)
                item = Appointment(business_id=business.id, employee_id=employee.id, customer_id=customer.id,
                                   service_id=service.id, actor_id=accounts["customer"].id, request_key=uuid.uuid4().hex,
                                   status=status, currency="USD", price=price, service_name=title, duration=duration,
                                   buffer_after=10, buffer_before=0)
                set_times(item, start)
                db.session.add(item)
                db.session.flush()
                db.session.add(AppointmentHistory(appointment_id=item.id, actor_id=accounts["customer"].id, action=status))
                if days == -3:
                    db.session.add(Review(appointment_id=item.id, business_id=business.id, user_id=accounts["customer"].id,
                                          rating=5, body="Easy to book and everything started right on time."))
    for user in accounts.values():
        db.session.add(Notification(user_id=user.id, body="Welcome to the Morrow demo workspace."))
