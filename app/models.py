from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def pk():
    return db.Column(db.Integer, primary_key=True)


def ref(table, nullable=False, index=True):
    return db.Column(db.Integer, db.ForeignKey(f"{table}.id"), nullable=nullable, index=index)


def string(length, default=""):
    return db.Column(db.String(length), nullable=False, default=default)


def flag(default=False):
    return db.Column(db.Boolean, default=default, nullable=False)


def number(default=0):
    return db.Column(db.Integer, default=default, nullable=False)


class Record:
    id = pk()
    created_at = db.Column(db.DateTime, default=now, nullable=False)
    updated_at = db.Column(db.DateTime, default=now, onupdate=now, nullable=False)


class User(UserMixin, Record, db.Model):
    __tablename__ = "users"
    name = string(100)
    email = db.Column(db.String(254), unique=True, nullable=False)
    password_hash = string(256)
    phone = string(35)
    avatar = string(64)
    theme = string(10, "system")
    verified = flag()  # Legacy column retained for existing databases.
    suspended = flag()
    administrator = flag()
    session_version = number()

    @property
    def is_active(self):
        return not self.suspended

    def get_id(self):
        return f"{self.id}:{self.session_version}"

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
        self.session_version = (self.session_version or 0) + 1

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Category(Record, db.Model):
    __tablename__ = "business_categories"
    name = db.Column(db.String(80), unique=True, nullable=False)


class Business(Record, db.Model):
    __tablename__ = "businesses"
    category_id = ref("business_categories", nullable=True)
    category = db.relationship(Category, lazy="joined")
    slug = db.Column(db.String(80), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False, index=True)
    description = string(3000)
    address = string(240)
    online = flag()
    phone = string(35)
    email = string(254)
    website = string(500)
    timezone = string(64, "UTC")
    currency = string(3, "USD")
    accent = string(7, "#4F46E5")
    logo = string(64)
    cover = string(64)
    demo = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    published = flag()
    suspended = flag()
    onboarding_step = number(2)
    settings = db.relationship("BusinessSettings", uselist=False, backref="business", lazy="joined")


class BusinessSettings(Record, db.Model):
    __tablename__ = "business_settings"
    business_id = db.Column(db.Integer, db.ForeignKey("businesses.id"), unique=True, nullable=False)
    notice_minutes = number(60)
    horizon_days = number(60)
    interval_minutes = number(15)
    cancellation_minutes = number(1440)
    require_confirmation = flag()
    reminder_hours = string(80, "24,1")
    policy = string(1500)


class Member(Record, db.Model):
    __tablename__ = "business_members"
    __table_args__ = (UniqueConstraint("business_id", "user_id"), CheckConstraint("role in ('owner','employee')"))
    business_id = ref("businesses")
    user_id = ref("users")
    role = string(12, "employee")
    manage_hours = flag()
    business = db.relationship(Business)
    user = db.relationship(User)


class Employee(Record, db.Model):
    __tablename__ = "employees"
    __table_args__ = (UniqueConstraint("business_id", "user_id"),)
    business_id = ref("businesses")
    user_id = ref("users", nullable=True)
    name = string(100)
    bio = string(1200)
    active = flag(True)


class Customer(Record, db.Model):
    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("business_id", "user_id"),
        Index("ix_customers_business_email", "business_id", "email"),
        Index("uq_customers_manual_email", "business_id", "email", unique=True,
              sqlite_where=db.text("user_id IS NULL"), postgresql_where=db.text("user_id IS NULL")),
    )
    business_id = ref("businesses")
    user_id = ref("users", nullable=True)
    name = string(100)
    email = string(254)
    phone = string(35)
    archived = flag()
    user = db.relationship(User)


class CustomerNote(Record, db.Model):
    __tablename__ = "customer_notes"
    customer_id = ref("customers")
    author_id = ref("users", nullable=True)
    body = string(2500)


class CustomerTag(Record, db.Model):
    __tablename__ = "customer_tags"
    __table_args__ = (UniqueConstraint("customer_id", "name"),)
    customer_id = ref("customers")
    name = string(50)


class ServiceCategory(Record, db.Model):
    __tablename__ = "service_categories"
    __table_args__ = (UniqueConstraint("business_id", "name"),)
    business_id = ref("businesses")
    name = string(80)


class Service(Record, db.Model):
    __tablename__ = "services"
    __table_args__ = (CheckConstraint("duration > 0 and price >= 0 and buffer_before >= 0 and buffer_after >= 0"),)
    business_id = ref("businesses")
    category_id = ref("service_categories", nullable=True)
    category = db.relationship(ServiceCategory)
    name = string(100)
    description = string(2000)
    location = string(500)
    image = string(64)
    duration = number(30)
    price = number()
    buffer_before = number()
    buffer_after = number()
    position = number()
    active = flag(True)
    online = flag(True)
    employees = db.relationship(Employee, secondary="employee_services", lazy="selectin")


class EmployeeService(db.Model):
    __tablename__ = "employee_services"
    employee_id = db.Column(db.Integer, db.ForeignKey("employees.id"), primary_key=True)
    service_id = db.Column(db.Integer, db.ForeignKey("services.id"), primary_key=True, index=True)


class Weekly:
    weekday = number()
    start_minute = number(540)
    end_minute = number(1020)


def valid_hours():
    return (CheckConstraint("weekday between 0 and 6 and start_minute >= 0 and end_minute <= 1440 and end_minute > start_minute"),)


class BusinessHour(Weekly, Record, db.Model):
    __tablename__ = "business_hours"
    __table_args__ = valid_hours()
    business_id = ref("businesses")


class EmployeeHour(Weekly, Record, db.Model):
    __tablename__ = "employee_hours"
    __table_args__ = valid_hours()
    employee_id = ref("employees")


class ScheduleException(Record, db.Model):
    __tablename__ = "schedule_exceptions"
    business_id = ref("businesses")
    employee_id = ref("employees", nullable=True)
    day = db.Column(db.Date, nullable=False, index=True)
    start_minute = number()
    end_minute = number(1440)
    reason = string(150)


class Holiday(Record, db.Model):
    __tablename__ = "holidays"
    __table_args__ = (UniqueConstraint("business_id", "day"),)
    business_id = ref("businesses")
    day = db.Column(db.Date, nullable=False)
    reason = string(150)


class TimeOff(Record, db.Model):
    __tablename__ = "time_off"
    employee_id = ref("employees")
    start_day = db.Column(db.Date, nullable=False)
    end_day = db.Column(db.Date, nullable=False)
    reason = string(150)
    status = string(12, "pending")


class BlockedTime(Record, db.Model):
    __tablename__ = "blocked_times"
    business_id = ref("businesses")
    employee_id = ref("employees", nullable=True)
    starts_at = db.Column(db.DateTime, nullable=False, index=True)
    ends_at = db.Column(db.DateTime, nullable=False)
    reason = string(150)


STATUSES = ("pending", "confirmed", "in_progress", "completed", "cancelled", "rejected", "no_show")
BLOCKING = ("pending", "confirmed", "in_progress", "completed", "no_show")


class Appointment(Record, db.Model):
    __tablename__ = "appointments"
    __table_args__ = (
        UniqueConstraint("business_id", "actor_id", "request_key"),
        Index("ix_appointment_employee_occupancy", "employee_id", "occupied_from", "occupied_to"),
        Index("ix_appointment_business_start", "business_id", "starts_at"),
        CheckConstraint("occupied_from <= starts_at and starts_at < ends_at and ends_at <= occupied_to"),
        CheckConstraint("status in ('pending','confirmed','in_progress','completed','cancelled','rejected','no_show')"),
    )
    business_id = ref("businesses")
    employee_id = ref("employees")
    customer_id = ref("customers")
    service_id = ref("services")
    actor_id = ref("users", nullable=True)
    request_key = string(64)
    starts_at = db.Column(db.DateTime, nullable=False)
    ends_at = db.Column(db.DateTime, nullable=False)
    occupied_from = db.Column(db.DateTime, nullable=False)
    occupied_to = db.Column(db.DateTime, nullable=False)
    service_name = string(100)
    price = number()
    currency = string(3)
    duration = number()
    buffer_before = number()
    buffer_after = number()
    status = string(12, "confirmed")

    business = db.relationship(Business)
    employee = db.relationship(Employee)
    customer = db.relationship(Customer)
    service = db.relationship(Service)


class AppointmentHistory(Record, db.Model):
    __tablename__ = "appointment_history"
    appointment_id = ref("appointments")
    actor_id = ref("users", nullable=True)
    action = string(30)
    details = db.Column(db.JSON, default=dict, nullable=False)


class Review(Record, db.Model):
    __tablename__ = "reviews"
    __table_args__ = (CheckConstraint("rating between 1 and 5"),)
    appointment_id = db.Column(db.Integer, db.ForeignKey("appointments.id"), nullable=False, unique=True)
    business_id = ref("businesses")
    user_id = ref("users", nullable=True)
    rating = number(5)
    body = string(1500)
    response = string(1500)
    reported = flag()
    hidden = flag()
    user = db.relationship(User)


class Favorite(Record, db.Model):
    __tablename__ = "favorites"
    __table_args__ = (UniqueConstraint("business_id", "user_id"),)
    business_id = ref("businesses")
    user_id = ref("users")
    business = db.relationship(Business)


class Notification(Record, db.Model):
    __tablename__ = "notifications"
    user_id = ref("users")
    body = string(350)
    read = flag()
    email_pending = flag()
    claimed_at = db.Column(db.DateTime)
    dedupe_key = db.Column(db.String(160), unique=True)


class NotificationPreference(Record, db.Model):
    __tablename__ = "notification_preferences"
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False)
    email = flag()
    reminders = flag(True)


class AuditLog(Record, db.Model):
    __tablename__ = "audit_logs"
    actor_id = ref("users", nullable=True)
    business_id = ref("businesses", nullable=True)
    event = string(100)
    details = db.Column(db.JSON, default=dict, nullable=False)


class Invitation(Record, db.Model):
    __tablename__ = "invitation_tokens"
    employee_id = ref("employees")
    email = string(254)
    digest = db.Column(db.String(64), unique=True, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    used = flag()


class AccountToken(Record, db.Model):
    __tablename__ = "password_reset_tokens"
    user_id = ref("users")
    digest = db.Column(db.String(64), unique=True, nullable=False)
    purpose = string(16)
    expires_at = db.Column(db.DateTime, nullable=False)
    used = flag()


class RateBucket(db.Model):
    __tablename__ = "rate_buckets"
    key = db.Column(db.String(64), primary_key=True)
    window = db.Column(db.Integer, primary_key=True)
    attempts = number()


class PlatformSetting(db.Model):
    __tablename__ = "platform_settings"
    key = db.Column(db.String(40), primary_key=True)
    value = string(500)
