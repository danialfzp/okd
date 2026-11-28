import re
import uuid
from datetime import timedelta, timezone

from sqlalchemy import select

from app.auth import digest
from app.booking import create_booking
from app.extensions import db
from app.models import Business, Customer, CustomerNote, Employee, Invitation, Member, Notification, Service, ServiceCategory, TimeOff, now


def test_registration_and_password_recovery(app, client, monkeypatch):
    links = {}
    monkeypatch.setattr("app.auth.send_link", lambda email, subject, endpoint, token: links.update({endpoint: token}))
    failure = client.post("/auth/register", data={"name": "Taylor", "email": "invalid", "password": "short"})
    assert "Enter a valid email" in failure.get_data(as_text=True)
    details = {"name": "Taylor", "email": "taylor@example.com", "password": "Initial-password-2026"}
    registration = client.post("/auth/register?intent=owner", data=details)
    assert registration.location == "/workspace/new"
    assert links == {}
    account = client.get("/account/")
    assert "Verify your email" not in account.get_data(as_text=True)
    setup = client.get(registration.location)
    assert setup.status_code == 200
    assert "Verify your email" not in setup.get_data(as_text=True)
    assert client.get("/auth/verify/old-token").status_code == 404
    assert client.post("/auth/resend").status_code == 404
    assert client.post("/auth/logout").status_code == 302
    assert client.get("/account/").status_code == 302
    assert client.post("/auth/forgot", data={"email": details["email"]}).status_code == 302
    token = links["auth.reset"]
    assert client.post("/auth/reset/" + token, data={"password": "Updated-password-2026"}).status_code == 302
    assert client.post("/auth/login", data=details).status_code == 200
    assert client.post("/auth/login", data={**details, "password": "Updated-password-2026"}).status_code == 302


def test_new_account_can_book_without_claiming_matching_customer(app, client, data, monkeypatch):
    def unexpected_email(*args):
        raise AssertionError("Registration must not send a verification email.")

    monkeypatch.setattr("app.auth.send_link", unexpected_email)
    email = "same-address@example.com"
    with app.app_context():
        manual = Customer(business_id=data["business"], name="Existing customer", email=email)
        db.session.add(manual)
        db.session.commit()
        manual_id = manual.id
        old_appointment = create_booking(
            data["business"], data["owner"], data["service"], data["staff_id"],
            data["start"], uuid.uuid4().hex, customer_id=manual_id,
        ).id

    details = {"name": "New account", "email": email, "password": "Initial-password-2026"}
    signup = client.post("/auth/register?booking=harbor", data=details)
    assert signup.location.startswith("/business/harbor/book")
    page = client.get(signup.location)
    assert 'data-confirm disabled' in page.get_data(as_text=True)
    assert "Verify your email" not in page.get_data(as_text=True)
    payload = {
        "business": data["business"], "service": data["service"], "employee": data["staff_id"],
        "time": (data["start"] + timedelta(hours=1)).replace(tzinfo=timezone.utc).isoformat(),
        "request_key": uuid.uuid4().hex,
    }
    booking = client.post("/api/appointments", json=payload)
    assert booking.status_code == 201, booking.json
    assert client.get(booking.json["data"]["url"]).status_code == 200
    assert client.get(f"/account/appointments/{old_appointment}").status_code == 404
    with app.app_context():
        assert db.session.get(Customer, manual_id).user_id is None
        rows = db.session.scalars(select(Customer).where(
            Customer.business_id == data["business"], Customer.email == email,
        )).all()
        assert len(rows) == 2
        assert sum(row.user_id is not None for row in rows) == 1


def test_staff_invitation_uses_invited_account_and_one_time_token(app, client, data, sign_in):
    raw = "a" * 43
    path = f"/auth/invite/{raw}"
    with app.app_context():
        db.session.add(Invitation(
            employee_id=data["other_staff"], email="customer@example.com",
            digest=digest(raw), expires_at=now() + timedelta(days=1),
        ))
        db.session.commit()

    sign_in("visitor")
    assert client.post(path).status_code == 404
    client.post("/auth/logout")
    sign_in("customer")
    assert client.get(path).status_code == 200
    assert client.post(path).status_code == 302
    assert client.post(path).status_code == 404
    with app.app_context():
        member = db.session.scalar(select(Member).where(
            Member.business_id == data["other"], Member.user_id == data["customer"],
        ))
        assert member.role == "employee"
        assert db.session.get(Employee, data["other_staff"]).user_id == data["customer"]


def test_tenant_permissions_and_customer_privacy(app, client, sign_in, data):
    with app.app_context():
        customer = Customer(business_id=data["business"], name="Private customer", email="customer@example.com")
        db.session.add(customer)
        db.session.flush()
        db.session.add(CustomerNote(customer_id=customer.id, body="Harbor-private-note"))
        db.session.commit()
        private_id = customer.id
    sign_in("visitor")
    assert client.get("/workspace/harbor").status_code == 403
    assert client.get(f"/workspace/other/customers/{private_id}").status_code == 404
    assert client.get("/api/calendar/events?workspace=" + str(data["business"])).status_code == 403
    client.post("/auth/logout")
    sign_in("staff")
    assert client.get("/workspace/harbor/calendar").status_code == 200
    for path in ("customers", "reports", "analytics", "booking-settings"):
        assert client.get("/workspace/harbor/" + path).status_code == 403
    client.post("/auth/logout")
    sign_in("customer")
    assert "Harbor-private-note" not in client.get("/account/").get_data(as_text=True)


def test_api_booking_and_public_pages(client, sign_in, data):
    for path in ("/", "/discover", "/business/harbor", "/business/harbor/book", "/health", "/auth/login"):
        assert client.get(path).status_code == 200
    params = {"business": data["business"], "service": data["service"], "day": data["day"].isoformat()}
    available = client.get("/api/availability", query_string=params).json["data"]
    assert available and available[0]["label"].startswith("10:00")
    assert client.get("/api/availability", query_string={**params, "service": data["other_service"]}).status_code == 404
    assert client.post("/api/appointments", json={}).status_code == 401
    sign_in("customer")
    payload = {**params, "time": available[0]["time"], "employee": data["staff_id"], "request_key": uuid.uuid4().hex}
    booked = client.post("/api/appointments", json=payload)
    assert booked.status_code == 201
    saved = booked.json["data"]
    assert client.get(saved["url"]).status_code == 200
    appointment_id = saved["id"]
    assert client.get(f"/account/appointments/{appointment_id}.ics").mimetype == "text/calendar"
    client.post("/auth/logout")
    sign_in("visitor")
    assert client.get(saved["url"]).status_code == 404
    assert client.patch(f"/api/appointments/{appointment_id}", json={"status": "cancelled", "workspace": data["other"]}).status_code == 403
    assert client.post("/api/appointments", json={**payload, "request_key": uuid.uuid4().hex}).status_code == 409


def test_workspace_routes_and_admin(client, sign_in, data):
    sign_in("owner")
    for suffix in ("", "/appointments", "/calendar", "/customers", "/services", "/services/new", "/team", "/team/new",
                   "/availability", "/profile", "/appearance", "/booking-settings", "/analytics", "/reviews", "/reports", "/help"):
        resp = client.get("/workspace/harbor" + suffix)
        assert resp.status_code == 200, suffix
    assert client.get("/admin/").status_code == 403
    assert client.get("/api/dashboard/statistics", query_string={"workspace": data["business"]}).json["data"]["today"] == 0
    client.post("/auth/logout")
    sign_in("admin")
    for suffix in ("/", "/businesses", "/categories", "/reviews", "/audit", "/settings"):
        assert client.get("/admin" + suffix).status_code == 200
    assert client.post("/admin/", data={"id": data["owner"]}).status_code == 302
    client.post("/auth/logout")
    assert client.post("/auth/login", data={"email": "owner@example.com", "password": "Test-account-password!"}).status_code == 200


def test_onboarding_persists_validates_and_publishes(app, client, sign_in, data):
    sign_in("owner")
    response = client.post("/workspace/new", data={
        "name": "New Studio", "category": "1", "address": "Austin", "timezone": "UTC", "currency": "USD",
    })
    assert response.location.endswith("/workspace/new-studio/setup/3")
    base = "/workspace/new-studio/setup/"
    assert client.post(base + "3", data={"slug": "new-studio", "accent": "#4F46E5"}).location.endswith("/setup/4")
    with app.app_context():
        employee_id = db.session.scalar(select(Employee.id).join(Business).where(Business.slug == "new-studio"))
    response = client.post(base + "4", data={
        "action": "add", "name": "Consultation", "duration": "45", "price": "45", "buffer_before": "0",
        "buffer_after": "5", "position": "0", "online": "on", "employees": str(employee_id),
    })
    assert response.location.endswith("/setup/4")
    assert client.post(base + "4", data={"action": "continue"}).location.endswith("/setup/5")
    assert client.post(base + "5", data={
        "day_0": "09:00-13:00, 14:00-18:00", "notice_minutes": "30", "horizon_days": "60", "interval_minutes": "15",
        "cancellation_minutes": "1440", "reminder_hours": "24,1",
    }).location.endswith("/setup/6")
    assert client.get("/business/new-studio").status_code == 404
    assert client.post(base + "6").location.endswith("/workspace/new-studio")
    assert client.get("/business/new-studio").status_code == 200


def test_owner_crm_workflow_and_scoped_search(client, sign_in, data):
    sign_in("owner")
    root = "/workspace/harbor"
    record = {"name": "Morgan Smith", "email": "morgan@example.com", "phone": "555-0112"}
    response = client.post(root + "/customers/new", data=record)
    assert response.status_code == 302
    customer_path = response.location
    expect = client.post(root + "/customers/new", data=record)
    assert "already exists" in expect.get_data(as_text=True)
    assert client.post(customer_path, data={"action": "note", "note": "Prefers morning appointments"}).status_code == 302
    assert client.post(customer_path, data={"action": "tag", "tag": "Morning"}).status_code == 302
    assert "Prefers morning appointments" in client.get(customer_path).get_data(as_text=True)
    assert "Morgan Smith" in client.get(root + "/search?q=Morgan").get_data(as_text=True)
    assert "Morgan Smith" in client.get(root + "/customers.csv?tag=Morning").get_data(as_text=True)
    assert client.get(root + "/reports/appointments.csv").mimetype == "text/csv"
    assert client.post(customer_path, data={"action": "archive"}).status_code == 302
    assert "Morgan Smith" not in client.get(root + "/customers").get_data(as_text=True)
    assert "Morgan Smith" in client.get(root + "/customers?archive=1").get_data(as_text=True)


def test_service_category_management(app, client, sign_in, data):
    sign_in("owner")
    path = "/workspace/harbor/service-categories"
    assert client.post(path, data={"name": "Consultations"}).status_code == 302
    with app.app_context():
        category = db.session.scalar(select(ServiceCategory))
        category_id = category.id
        db.session.get(Service, data["service"]).category_id = category_id
        db.session.commit()
    assert client.post(path, data={"action": "rename", "id": category_id, "name": "Coaching"}).status_code == 302
    assert "Coaching" in client.get("/workspace/harbor/services").get_data(as_text=True)
    assert client.post(path, data={"action": "remove", "id": category_id}).status_code == 302
    with app.app_context():
        assert db.session.get(ServiceCategory, category_id) is None
        assert db.session.get(Service, data["service"]).category_id is None


def test_time_off_permissions_notifications_and_holiday(app, client, sign_in, data):
    sign_in("staff")
    path = "/workspace/harbor/availability"
    day = data["day"].isoformat()
    assert client.post(path, data={"action": "holiday", "day": day}).status_code == 403
    assert client.post(path, data={"action": "time_off", "from_day": day, "to_day": day, "reason": "Vacation"}).status_code == 302
    with app.app_context():
        time_off = db.session.scalar(select(TimeOff))
        assert time_off.status == "pending"
        item_id = time_off.id
        assert db.session.scalar(select(Notification).where(Notification.user_id == data["owner"])) is not None
    client.post("/auth/logout")
    sign_in("owner")
    assert client.post(path, data={"action": "approve", "id": item_id}).status_code == 302
    params = {"business": data["business"], "service": data["service"], "day": day}
    assert client.get("/api/availability", query_string=params).json["data"] == []
    assert client.post(path, data={"action": "remove_time_off", "id": item_id}).status_code == 302
    assert client.get("/api/availability", query_string=params).json["data"]
    assert client.post(path, data={"action": "holiday", "day": day, "reason": "Closed"}).status_code == 302
    assert client.get("/api/availability", query_string=params).json["data"] == []


def test_csrf_and_errors(app, client):
    app.config["WTF_CSRF_ENABLED"] = True
    assert client.post("/auth/register", data={}).status_code == 400
    document = client.get("/auth/register").get_data(as_text=True)
    token = re.search(r'<meta name="csrf-token" content="([^"]+)"', document).group(1)
    response = client.post("/auth/register", data={"csrf_token": token, "name": "A User", "email": "a@example.com",
                                                  "password": "Secure-test-password2026"})
    assert response.status_code == 302
    assert client.get("/not-found").status_code == 404
    assert client.get("/api/nonexistent").json["error"]
