import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.booking import Conflict, change_booking, create_booking, wall_times
from app.extensions import db
from app.models import Appointment, BlockedTime, Employee, EmployeeHour, Holiday, NotificationPreference, ScheduleException, Service, TimeOff, now
from app.notifications import deliver_pending, enqueue, run_reminders


def book(data, actor="customer", start=None, key=None):
    return create_booking(data["business"], data[actor], data["service"], data["staff_id"],
                          start or data["start"], key or uuid.uuid4().hex)


def test_booking_snapshot_idempotency_and_buffer(app, data):
    with app.app_context():
        key = uuid.uuid4().hex
        first = book(data, key=key)
        same = book(data, key=key)
        assert first.id == same.id
        assert first.price == 8000
        assert first.occupied_to == first.starts_at + timedelta(hours=1)
        with pytest.raises(Conflict):
            book(data, actor="visitor", start=first.starts_at + timedelta(minutes=45))
        service = db.session.get(Service, data["service"])
        service.price = 9000
        service.duration = 30
        db.session.commit()
        first = db.session.get(Appointment, first.id)
        assert first.price == 8000 and first.duration == 45
        assert book(data, actor="visitor", start=first.starts_at + timedelta(hours=1)).price == 9000


def test_concurrent_overlap(app, data):
    barrier = Barrier(2)
    def attempt(actor, offset):
        with app.app_context():
            barrier.wait(timeout=10)
            try:
                return book(data, actor, data["start"] + timedelta(minutes=offset)).id
            except Conflict:
                return None
    with ThreadPoolExecutor(max_workers=2) as executor:
        requests = [executor.submit(attempt, actor, offset) for actor, offset in (("customer", 0), ("visitor", 15))]
        results = [request.result(timeout=15) for request in requests]
    assert sum(value is not None for value in results) == 1
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Appointment)) == 1


def test_reschedule_conflict_keeps_original_and_cancel_releases_slot(app, data):
    with app.app_context():
        original = book(data)
        original_id = original.id
        second = book(data, "visitor", data["start"] + timedelta(hours=1))
        with pytest.raises(Conflict):
            change_booking(original_id, data["customer"], starts_at=second.starts_at)
        assert db.session.get(Appointment, original_id).starts_at == data["start"]
        change_booking(second.id, data["visitor"], status="cancelled")
        rescheduled = change_booking(original_id, data["customer"], starts_at=data["start"] + timedelta(hours=1))
        assert rescheduled.id == original_id and rescheduled.starts_at.hour == 11


@pytest.mark.parametrize("blocker", ["business", "staff", "holiday", "break", "timeoff", "blocked", "past"])
def test_unavailable_slots(app, data, blocker):
    with app.app_context():
        start, business, employee = data["start"], data["business"], data["staff_id"]
        day = data["day"]
        blockers = {
            "holiday": Holiday(business_id=business, day=day),
            "break": ScheduleException(business_id=business, employee_id=employee, day=day, start_minute=600, end_minute=620),
            "timeoff": TimeOff(employee_id=employee, start_day=day, end_day=day, status="approved"),
            "blocked": BlockedTime(business_id=business, starts_at=start, ends_at=start + timedelta(minutes=30)),
        }
        if blocker in blockers:
            db.session.add(blockers[blocker])
            db.session.commit()
        start += {"staff": timedelta(minutes=-30), "business": timedelta(hours=8), "past": timedelta(days=-3)}.get(blocker, timedelta())
        with pytest.raises(Conflict):
            book(data, start=start)


def test_business_timezone_dst():
    tz = ZoneInfo("America/New_York")
    assert wall_times(datetime(2027, 3, 14, 2, 30), tz) == []
    assert wall_times(datetime(2027, 11, 7, 1, 30), tz) == [
        datetime(2027, 11, 7, 5, 30), datetime(2027, 11, 7, 6, 30),
    ]


def test_linked_customer_cannot_overlap_other_staff_inside_business(app, data):
    with app.app_context():
        employee = Employee(business_id=data["business"], name="Second staff member")
        service = db.session.get(Service, data["service"])
        service.employees.append(employee)
        db.session.flush()
        db.session.add(EmployeeHour(employee_id=employee.id, weekday=data["day"].weekday(), start_minute=600, end_minute=960))
        db.session.commit()
        book(data)
        with pytest.raises(Conflict, match="customer already has"):
            create_booking(data["business"], data["customer"], service.id, employee.id, data["start"], uuid.uuid4().hex)
        assert create_booking(data["business"], data["visitor"], service.id, employee.id, data["start"], uuid.uuid4().hex)


def test_cancellation_deadline(app, data):
    with app.app_context():
        item = book(data)
        item.business.settings.cancellation_minutes = 43200
        db.session.commit()
        with pytest.raises(Conflict, match="deadline"):
            change_booking(item.id, data["customer"], status="cancelled")
        assert change_booking(item.id, data["owner"], status="cancelled", workspace_id=data["business"]).status == "cancelled"


def test_foreign_keys_and_reminders(app, data):
    with app.app_context():
        db.session.add(BlockedTime(business_id=99999, starts_at=data["start"], ends_at=data["start"] + timedelta(minutes=10)))
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()
        appointment = book(data)
        appointment.starts_at = now() + timedelta(minutes=45)
        appointment.ends_at = appointment.starts_at + timedelta(minutes=45)
        appointment.occupied_from = appointment.starts_at
        appointment.occupied_to = appointment.ends_at + timedelta(minutes=15)
        db.session.commit()
        assert run_reminders() == 2
        assert run_reminders() == 0


def test_opted_in_delivery_claims_and_sends_once(app, data, monkeypatch):
    delivered = []

    class MailCapture:
        def __init__(self, host, port, timeout):
            assert host == "mail.test"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            pass

        def send_message(self, message):
            delivered.append((message["To"], message.get_content().strip()))

    monkeypatch.setattr("app.notifications.smtplib.SMTP", MailCapture)
    app.config.update(SMTP_HOST="mail.test", SMTP_FROM="morrow@example.com")
    with app.app_context():
        db.session.add(NotificationPreference(user_id=data["customer"], email=True))
        enqueue(data["customer"], "Your appointment is confirmed.")
        enqueue(data["visitor"], "In-app only.")
        db.session.commit()
        assert deliver_pending() == 1
        assert deliver_pending() == 0
    assert delivered == [("customer@example.com", "Your appointment is confirmed.")]
