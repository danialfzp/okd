from datetime import datetime, time, timedelta

import pytest

from app import create_app
from app.extensions import db
from app.models import Business, BusinessHour, BusinessSettings, Category, Employee, EmployeeHour, Member, Service, User, now

PASSWORD = "Test-account-password!"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "testing")
    application = create_app({
        "TESTING": True,
        "SECRET_KEY": "testing-only-key",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{(tmp_path / 'test.sqlite').as_posix()}",
        "WTF_CSRF_ENABLED": False,
        "SMTP_HOST": None,
        "SMTP_FROM": None,
    })
    with application.app_context():
        db.create_all()
    return application


@pytest.fixture
def data(app):
    with app.app_context():
        accounts = {}
        for name in ("owner", "customer", "visitor", "staff", "admin"):
            user = User(name=name.title(), email=f"{name}@example.com", administrator=name == "admin")
            user.set_password(PASSWORD)
            db.session.add(user)
            accounts[name] = user
        category = Category(name="Consulting")
        a = Business(name="Harbor Studio", slug="harbor", category=category, address="Seattle", published=True)
        b = Business(name="Other Studio", slug="other", category=category, address="Chicago", published=True)
        for business in (a, b):
            business.settings = BusinessSettings(notice_minutes=0, cancellation_minutes=0, horizon_days=10)
        db.session.add_all([a, b])
        db.session.flush()
        employee = Employee(name="Harbor Staff", business_id=a.id, user_id=accounts["staff"].id)
        other_employee = Employee(name="Other Staff", business_id=b.id)
        db.session.add_all([
            employee, other_employee, Member(business_id=a.id, user_id=accounts["owner"].id, role="owner"),
            Member(business_id=a.id, user_id=accounts["staff"].id, manage_hours=True),
            Member(business_id=b.id, user_id=accounts["visitor"].id, role="owner"),
        ])
        db.session.flush()
        service = Service(name="Consultation", business_id=a.id, duration=45, price=8000, buffer_after=15, employees=[employee])
        other_service = Service(name="Other service", business_id=b.id, employees=[other_employee])
        db.session.add_all([service, other_service])
        for weekday in range(7):
            db.session.add(BusinessHour(business_id=a.id, weekday=weekday, start_minute=540, end_minute=1020))
            db.session.add(EmployeeHour(employee_id=employee.id, weekday=weekday, start_minute=600, end_minute=960))
        db.session.commit()
        day = now().date() + timedelta(days=2)
        return {**{key: user.id for key, user in accounts.items()}, "business": a.id, "other": b.id, "staff_id": employee.id,
                "other_staff": other_employee.id, "service": service.id, "other_service": other_service.id,
                "start": datetime.combine(day, time(10)), "day": day}


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def sign_in(client):
    def sign_in_as(name, password=PASSWORD):
        response = client.post("/auth/login", data={"email": f"{name}@example.com", "password": password})
        assert response.status_code == 302, response.get_data(as_text=True)
        return response
    return sign_in_as
