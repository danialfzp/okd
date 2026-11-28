import io
import uuid
from datetime import timedelta, timezone

import qrcode
from flask import Blueprint, abort, current_app, render_template, request, send_file, send_from_directory, url_for
from flask_login import current_user
from sqlalchemy import func, or_, select

from .booking import slots
from .extensions import db
from .helpers import InputError, iso_day, zone
from .models import Business, BusinessHour, Category, Employee, Favorite, Review, Service, now

bp = Blueprint("public", __name__)


def public_businesses():
    return select(Business).where(Business.published.is_(True), Business.suspended.is_(False))


def public_business(slug):
    return db.first_or_404(public_businesses().where(Business.slug == slug))


def public_services(business_id):
    return select(Service).where(Service.business_id == business_id, Service.active.is_(True), Service.online.is_(True)).order_by(Service.position, Service.name)


def directory_cards(businesses):
    if not businesses:
        return []
    ids = [business.id for business in businesses]
    ratings = dict(db.session.execute(select(Review.business_id, func.avg(Review.rating)).where(
        Review.business_id.in_(ids), Review.hidden.is_(False)
    ).group_by(Review.business_id)).all())
    prices = dict(db.session.execute(select(Service.business_id, func.min(Service.price)).where(
        Service.business_id.in_(ids), Service.active.is_(True), Service.online.is_(True)
    ).group_by(Service.business_id)).all())
    days = {business.id: now().replace(tzinfo=timezone.utc).astimezone(zone(business.timezone)).weekday() for business in businesses}
    open_today = {row.business_id for row in db.session.scalars(select(BusinessHour).where(
        BusinessHour.business_id.in_(ids)
    )) if days[row.business_id] == row.weekday}
    return [{"business": b, "rating": ratings.get(b.id), "price": prices.get(b.id), "opens": b.id in open_today} for b in businesses]


@bp.get("/")
def home():
    categories = db.session.scalars(select(Category).order_by(Category.name).limit(8)).all()
    businesses = db.session.scalars(public_businesses().order_by(Business.created_at.desc()).limit(3)).all()
    return render_template("home.html", categories=categories, cards=directory_cards(businesses))


@bp.get("/discover")
def discover():
    categories = db.session.scalars(select(Category).order_by(Category.name)).all()
    query = public_businesses()
    search = request.args.get("q", "").strip()[:100]
    location = request.args.get("location", "").strip()[:100]
    category = request.args.get("category", type=int)
    sort = request.args.get("sort", "name")
    if search:
        query = query.where(or_(Business.name.icontains(search, autoescape=True), Business.id.in_(
            select(Service.business_id).where(Service.name.icontains(search, autoescape=True),
                                              Service.active.is_(True), Service.online.is_(True))
        )))
    if location:
        query = query.where(Business.address.icontains(location, autoescape=True))
    if category:
        query = query.where(Business.category_id == category)
    currency = request.args.get("currency", "").upper()
    max_price = request.args.get("max_price", "")
    if max_price:
        if len(currency) != 3 or not (currency.isascii() and currency.isalpha()):
            abort(400, "Enter a three-letter currency code to filter by price.")
        from .helpers import minor_units
        try:
            price = minor_units(max_price[:20], currency)
        except InputError as exc:
            abort(400, str(exc))
        query = query.where(Business.currency == currency, Business.id.in_(
            select(Service.business_id).where(Service.price <= price, Service.active.is_(True), Service.online.is_(True))
        ))
    query = query.order_by(Business.created_at.desc(), Business.id) if sort == "recent" else query.order_by(Business.name, Business.id)
    raw_day = request.args.get("day")
    page = max(1, min(request.args.get("page", 1, type=int), 10000))
    if raw_day:
        try:
            day = iso_day(raw_day)
        except InputError:
            abort(400)
        businesses = []
        if (day - now().date()).days in range(-1, 367):
            for business in db.session.scalars(query.execution_options(yield_per=24)):
                if any(slots(business, service, day) for service in db.session.scalars(public_services(business.id))):
                    businesses.append(business)
                if len(businesses) > page * 12:
                    break
        results, has_next = businesses[(page - 1) * 12:page * 12], len(businesses) > page * 12
    else:
        pagination = db.paginate(query, page=page, per_page=12, error_out=False)
        results, has_next = pagination.items, pagination.has_next
    return render_template("discover.html", categories=categories, cards=directory_cards(results),
                           page=page, has_next=has_next)


@bp.get("/business/<slug>")
def profile(slug):
    business = public_business(slug)
    services = db.session.scalars(public_services(business.id)).all()
    staff = db.session.scalars(select(Employee).where(Employee.business_id == business.id, Employee.active.is_(True))).all()
    hours = db.session.scalars(select(BusinessHour).where(BusinessHour.business_id == business.id).order_by(
        BusinessHour.weekday, BusinessHour.start_minute
    )).all()
    reviews = db.session.scalars(select(Review).where(Review.business_id == business.id, Review.hidden.is_(False)).options(
        db.joinedload(Review.user)
    ).order_by(Review.created_at.desc()).limit(12)).all()
    favorite = current_user.is_authenticated and bool(db.session.scalar(select(Favorite.id).where(
        Favorite.business_id == business.id, Favorite.user_id == current_user.id
    )))
    public_link = current_app.config["PUBLIC_ORIGIN"] + url_for("public.profile", slug=slug)
    return render_template("profile.html", business=business, services=services, staff=staff, hours=hours,
                           reviews=reviews, favorite=favorite, public_link=public_link)


def booking_context(business, services, **extra):
    today = now().replace(tzinfo=timezone.utc).astimezone(zone(business.timezone)).date()
    return dict(business=business, services=services, start_day=today, end_day=today + timedelta(days=business.settings.horizon_days),
                request_key=uuid.uuid4().hex, **extra)


@bp.get("/business/<slug>/book")
def book(slug):
    business = public_business(slug)
    raw_day = request.args.get("day", "")
    try:
        prefill = iso_day(raw_day) if raw_day else None
    except InputError:
        prefill = None
    return render_template("book.html", **booking_context(
        business, db.session.scalars(public_services(business.id)).all(),
        selected=request.args.get("service", type=int), prefill=prefill,
        preferred_employee=request.args.get("employee", type=int),
    ))


@bp.get("/business/<slug>/qr")
def qr(slug):
    business = public_business(slug)
    stream = io.BytesIO()
    qrcode.make(current_app.config["PUBLIC_ORIGIN"] + url_for("public.profile", slug=business.slug)).save(stream, format="PNG")
    stream.seek(0)
    return send_file(stream, mimetype="image/png", max_age=3600)


@bp.get("/media/<key>")
def media(key):
    if len(key) != 36 or not key.endswith(".jpg") or any(ch not in "0123456789abcdef" for ch in key[:-4]):
        abort(404)
    # Profile avatars use the authenticated account endpoint.
    if not db.session.scalar(select(Business.id).where(
        Business.published.is_(True), Business.suspended.is_(False), or_(Business.cover == key, Business.logo == key)
    )) and not db.session.scalar(select(Service.id).join(Business).where(
        Business.published.is_(True), Business.suspended.is_(False), Service.active.is_(True),
        Service.online.is_(True), Service.image == key
    )):
        abort(404)
    return send_from_directory(current_app.instance_path + "/uploads", key, mimetype="image/jpeg", max_age=3600)
