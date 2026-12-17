import io
import json
import os
import secrets
import tempfile
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from functools import wraps

import qrcode
import qrcode.image.svg
from flask import (
    Flask,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import inspect, or_, text
from werkzeug.utils import secure_filename

from config import Config
from models import (
    Claim,
    ContactMessage,
    ContactRequest,
    EmailLog,
    Item,
    ItemQRCode,
    Match,
    Notification,
    QRScanLog,
    ReturnRequest,
    SecureMessage,
    User,
    db,
    utcnow,
)
from services.ai_matcher import (
    calculate_distance_km,
    classify_item_image,
    compute_match_scores,
    generate_matches_for_item,
)
from services.geocoder import (
    fetch_nearby_places,
    reverse_geocode as geocoder_reverse,
    search_locations as geocoder_search,
)
from services.i18n import get_translations
from services.notifier import (
    create_notification,
    notify_potential_match,
    notify_return_lifecycle_event,
    send_email_notification,
)
from services.seed import seed_demo_data


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in Config.ALLOWED_EXTENSIONS


def save_uploaded_image(file_storage, upload_dir: str):
    if not file_storage or not file_storage.filename:
        return None, None
    if not allowed_file(file_storage.filename):
        raise ValueError("Unsupported image format. Please upload PNG, JPG, JPEG, WEBP, or GIF.")
    os.makedirs(upload_dir, exist_ok=True)
    ext = file_storage.filename.rsplit(".", 1)[1].lower()
    safe_base = secure_filename(file_storage.filename.rsplit(".", 1)[0])[:40] or "item"
    unique_name = f"{safe_base}_{uuid.uuid4().hex[:10]}.{ext}"
    full_path = os.path.join(upload_dir, unique_name)
    file_storage.save(full_path)
    return unique_name, full_path


def create_app(test_config=None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    os.makedirs(os.path.join(app.root_path, "instance"), exist_ok=True)
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    db.init_app(app)

    with app.app_context():
        db.create_all()
        # Lightweight SQLite column check if upgrading an existing refind.db
        item_cols = [c["name"] for c in inspect(db.engine).get_columns("items")]
        for col_name, col_sql in [
            ("hidden_detail", "TEXT"),
            ("return_option", "VARCHAR(40) DEFAULT 'direct_collection'"),
            ("collection_location", "VARCHAR(220)"),
            ("collection_datetime", "VARCHAR(80)"),
            ("return_instructions", "TEXT"),
            ("finder_full_name", "VARCHAR(120)"),
            ("finder_email", "VARCHAR(150)"),
            ("finder_phone", "VARCHAR(30)"),
            ("share_phone_with_owner", "BOOLEAN NOT NULL DEFAULT 0"),
            ("is_deleted", "BOOLEAN NOT NULL DEFAULT 0"),
            ("resolved_at", "DATETIME"),
            ("deleted_at", "DATETIME"),
            ("exact_location", "VARCHAR(220)"),
            ("location_address", "VARCHAR(400)"),
            ("hide_exact_location", "BOOLEAN NOT NULL DEFAULT 1"),
        ]:
            if col_name not in item_cols:
                db.session.execute(text(f"ALTER TABLE items ADD COLUMN {col_name} {col_sql}"))
                db.session.commit()
        user_cols = [c["name"] for c in inspect(db.engine).get_columns("users")]
        for col_name, col_sql in [
            ("reward_points", "INTEGER NOT NULL DEFAULT 0"),
            ("hide_phone_by_default", "BOOLEAN NOT NULL DEFAULT 1"),
            ("hide_exact_location_by_default", "BOOLEAN NOT NULL DEFAULT 1"),
        ]:
            if col_name not in user_cols:
                db.session.execute(text(f"ALTER TABLE users ADD COLUMN {col_name} {col_sql}"))
                db.session.commit()
        if not app.config.get("TESTING"):
            seed_demo_data(app.config["UPLOAD_FOLDER"])
            # Backfill QR tokens for any existing items missing one
            for existing_item in Item.query.all():
                if not existing_item.qr_code:
                    tok = secrets.token_urlsafe(24)
                    db.session.add(ItemQRCode(item_id=existing_item.id, qr_token=tok, qr_url=f"/qr/{tok}"))
            db.session.commit()

    def ensure_item_qr_code(item_obj: Item) -> ItemQRCode:
        if item_obj.qr_code:
            return item_obj.qr_code
        tok = secrets.token_urlsafe(24)
        qr_rec = ItemQRCode(item_id=item_obj.id, qr_token=tok, qr_url=f"/qr/{tok}")
        db.session.add(qr_rec)
        db.session.commit()
        return qr_rec

    def _render_qr_bytes(target_url: str, fmt: str = "svg"):
        qr = qrcode.QRCode(version=1, box_size=9, border=2)
        qr.add_data(target_url)
        qr.make(fit=True)
        buf = io.BytesIO()
        if fmt == "png":
            img = qr.make_image(fill_color="#14213D", back_color="white")
            img.save(buf, format="PNG")
            return buf.getvalue(), "image/png"
        img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
        img.save(buf)
        return buf.getvalue(), "image/svg+xml"

    def get_current_user():
        uid = session.get("user_id")
        if not uid:
            return None
        user = db.session.get(User, uid)
        if not user or not user.is_active:
            session.pop("user_id", None)
            return None
        return user

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not get_current_user():
                flash("Please log in to continue.", "warning")
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)

        return wrapped

    def get_authorized_finder_contact(viewer, item_obj):
        """Return Finder's private contact & exact location ONLY if viewer is Admin, the Finder, or an approved/accepted Owner."""
        if not viewer or not item_obj or item_obj.report_type != "found":
            return None

        is_admin = bool(viewer.is_admin)
        is_finder = viewer.id == item_obj.user_id
        is_verified_owner = False
        accepted_contact = None

        if not is_admin and not is_finder:
            accepted_contact = ContactRequest.query.filter_by(
                found_item_id=item_obj.id, requester_id=viewer.id, status="Accepted"
            ).first()
            verified_rr = ReturnRequest.query.filter_by(
                found_item_id=item_obj.id, owner_id=viewer.id, ownership_verified=True
            ).first()
            approved_claim = Claim.query.filter_by(
                item_id=item_obj.id, claimant_id=viewer.id, status="approved"
            ).first()
            confirmed_match = (
                Match.query.join(Item, Match.lost_item_id == Item.id)
                .filter(
                    Match.found_item_id == item_obj.id,
                    Match.status == "confirmed",
                    Item.user_id == viewer.id,
                )
                .first()
            )
            is_verified_owner = bool(verified_rr or approved_claim or confirmed_match)

        if not (is_admin or is_finder or is_verified_owner or accepted_contact):
            return None

        can_view_phone = (
            is_admin
            or is_finder
            or bool(accepted_contact)
            or (is_verified_owner and bool(item_obj.share_phone_with_owner))
        )
        can_view_exact_loc = (
            is_admin
            or is_finder
            or bool(accepted_contact)
            or is_verified_owner
            or (not item_obj.hide_exact_location)
        )
        f_name = item_obj.finder_full_name or (item_obj.owner.full_name if item_obj.owner else "")
        f_email = item_obj.finder_email or (item_obj.owner.email if item_obj.owner else "")
        f_phone = item_obj.finder_phone or (item_obj.owner.phone if item_obj.owner else "")

        return {
            "full_name": f_name,
            "email": f_email,
            "phone": f_phone if can_view_phone else None,
            "phone_shared": bool(can_view_phone),
            "exact_location": (item_obj.exact_location or item_obj.location_name) if can_view_exact_loc else None,
            "latitude": item_obj.latitude if can_view_exact_loc else None,
            "longitude": item_obj.longitude if can_view_exact_loc else None,
        }

    def get_authorized_owner_contact_via_qr(viewer, item_obj):
        """Return Lost Item Owner's contact ONLY if viewer is Admin, Owner, or has Accepted ContactRequest."""
        if not viewer or not item_obj:
            return None
        if viewer.is_admin or viewer.id == item_obj.user_id:
            return {
                "full_name": item_obj.owner.full_name,
                "email": item_obj.owner.email,
                "phone": item_obj.owner.phone,
            }
        accepted = ContactRequest.query.filter_by(
            found_item_id=item_obj.id, requester_id=viewer.id, status="Accepted"
        ).first()
        if not accepted:
            return None
        return {
            "full_name": item_obj.owner.full_name,
            "email": item_obj.owner.email,
            "phone": item_obj.owner.phone,
        }

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = get_current_user()
            if not user:
                flash("Please log in as an administrator.", "warning")
                return redirect(url_for("login", next=request.path))
            if not user.is_admin:
                flash("Administrator access is required for that page.", "danger")
                return redirect(url_for("dashboard"))
            return view(*args, **kwargs)

        return wrapped

    @app.context_processor
    def inject_globals():
        user = get_current_user()
        unread_count = 0
        if user:
            unread_count = Notification.query.filter_by(user_id=user.id, is_read=False).count()
        lang = session.get("lang", "en")
        if lang not in ("en", "te"):
            lang = "en"
        return {
            "current_user": user,
            "unread_notifications_count": unread_count,
            "categories": app.config["CATEGORIES"],
            "item_statuses": app.config["ITEM_STATUSES"],
            "return_options": app.config["RETURN_OPTIONS"],
            "google_maps_api_key": app.config.get("GOOGLE_MAPS_API_KEY", ""),
            "nearby_match_radius_meters": app.config.get("NEARBY_MATCH_RADIUS_METERS", 500),
            "current_lang": lang,
            "t": get_translations(lang),
        }

    def _validate_lat_lng(lat_raw, lng_raw):
        """Parse and validate optional latitude/longitude coordinates."""
        lat_s = "" if lat_raw is None else str(lat_raw).strip()
        lng_s = "" if lng_raw is None else str(lng_raw).strip()
        if not lat_s and not lng_s:
            return None, None, None
        if not lat_s or not lng_s:
            return None, None, "Please provide both latitude and longitude coordinates."
        try:
            lat = float(lat_s)
            lng = float(lng_s)
        except ValueError:
            return None, None, "Latitude and longitude must be valid numbers."
        if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lng <= 180.0):
            return None, None, "Latitude must be between -90 and 90, and Longitude between -180 and 180."
        return round(lat, 6), round(lng, 6), None

    def get_platform_stats():
        total_users = User.query.count()
        total_lost = Item.query.filter(
            Item.report_type == "lost",
            Item.is_deleted == False,  # noqa: E712
        ).count()
        total_found = Item.query.filter(
            Item.report_type == "found",
            Item.is_deleted == False,  # noqa: E712
        ).count()
        successful_matches = (
            Match.query.filter(Match.overall_score >= app.config["MATCH_ALERT_THRESHOLD"]).count()
        )
        resolved_items = Item.query.filter(
            Item.is_deleted == False,  # noqa: E712
            Item.status.in_(["Found by Owner", "Successfully Returned", "Delivered", "claimed", "resolved"]),
        ).count()
        pending_claims = Claim.query.filter_by(status="pending").count()
        return {
            "total_users": total_users,
            "total_lost": total_lost,
            "total_found": total_found,
            "successful_matches": successful_matches,
            "resolved_items": resolved_items,
            "pending_claims": pending_claims,
        }

    # -------------------- PUBLIC PAGES --------------------

    @app.route("/")
    def index():
        recent_lost = (
            Item.query.filter(
                Item.report_type == "lost",
                Item.is_deleted == False,  # noqa: E712
                Item.status.notin_(app.config["RESOLVED_STATUSES"]),
            )
            .order_by(Item.created_at.desc())
            .limit(4)
            .all()
        )
        recent_found = (
            Item.query.filter(
                Item.report_type == "found",
                Item.is_deleted == False,  # noqa: E712
                Item.status.notin_(app.config["RESOLVED_STATUSES"]),
            )
            .order_by(Item.created_at.desc())
            .limit(4)
            .all()
        )
        top_matches = [
            m
            for m in Match.query.filter(Match.status != "cancelled")
            .order_by(Match.overall_score.desc())
            .limit(10)
            .all()
            if m.lost_item
            and m.found_item
            and not m.lost_item.is_deleted
            and not m.found_item.is_deleted
            and m.lost_item.status not in app.config["RESOLVED_STATUSES"]
            and m.found_item.status not in app.config["RESOLVED_STATUSES"]
        ][:3]
        stats = get_platform_stats()
        return render_template(
            "index.html",
            recent_lost=recent_lost,
            recent_found=recent_found,
            top_matches=top_matches,
            stats=stats,
        )

    @app.route("/set-language/<lang>")
    def set_language(lang):
        session["lang"] = lang if lang in ("en", "te") else "en"
        next_url = request.referrer
        if next_url and next_url.startswith(request.host_url):
            return redirect(next_url)
        return redirect(url_for("index"))

    @app.route("/leaderboard")
    def leaderboard():
        users = (
            User.query.filter_by(is_active=True)
            .order_by(User.reward_points.desc(), User.created_at.asc())
            .all()
        )
        rows = []
        for idx, u in enumerate(users, start=1):
            found_count = Item.query.filter(
                Item.user_id == u.id, Item.report_type == "found", Item.is_deleted == False  # noqa: E712
            ).count()
            lost_count = Item.query.filter(
                Item.user_id == u.id, Item.report_type == "lost", Item.is_deleted == False  # noqa: E712
            ).count()
            reunited_count = Item.query.filter(
                Item.user_id == u.id,
                Item.is_deleted == False,  # noqa: E712
                Item.status.in_(["Found by Owner", "Successfully Returned", "Delivered", "claimed", "resolved"]),
            ).count()
            rows.append(
                {
                    "rank": idx,
                    "user": u,
                    "found_count": found_count,
                    "lost_count": lost_count,
                    "reunited_count": reunited_count,
                }
            )
        return render_template("leaderboard.html", rows=rows)

    @app.route("/heatmap")
    def heatmap():
        lost_items = (
            Item.query.filter(
                Item.report_type == "lost",
                Item.is_deleted == False,  # noqa: E712
            )
            .order_by(Item.created_at.desc())
            .all()
        )
        found_items = (
            Item.query.filter(
                Item.report_type == "found",
                Item.is_deleted == False,  # noqa: E712
            )
            .order_by(Item.created_at.desc())
            .all()
        )
        heat_points = [
            {
                "id": i.id,
                "title": i.title,
                "category": i.category,
                "location_name": i.location_name,
                "lat": round(i.latitude, 2),
                "lng": round(i.longitude, 2),
                "type": i.report_type,
                "url": url_for("item_detail", item_id=i.id),
            }
            for i in lost_items + found_items
            if i.latitude is not None and i.longitude is not None
        ]
        hotspot_counts = Counter(i.location_name for i in lost_items)
        hotspots = [
            {"location": loc, "count": cnt}
            for loc, cnt in hotspot_counts.most_common(6)
        ]
        return render_template(
            "heatmap.html",
            heat_points=heat_points,
            hotspots=hotspots,
            lost_count=len(lost_items),
            found_count=len(found_items),
        )

    @app.route("/item/<int:item_id>/qr.svg")
    def item_qr(item_id):
        item = db.session.get(Item, item_id)
        if not item:
            abort(404)
        qr_rec = ensure_item_qr_code(item)
        if not qr_rec.is_active:
            abort(403)
        target_url = url_for("qr_scan_page", qr_token=qr_rec.qr_token, _external=True)
        data, mime = _render_qr_bytes(target_url, "svg")
        return Response(data, mimetype=mime)

    @app.route("/qr/<qr_token>/image.<fmt>")
    def qr_image(qr_token, fmt):
        if fmt not in ("svg", "png"):
            abort(404)
        qr_rec = ItemQRCode.query.filter_by(qr_token=qr_token).first()
        if not qr_rec or qr_rec.item.is_deleted:
            abort(404)
        if not qr_rec.is_active:
            abort(403)
        target_url = url_for("qr_scan_page", qr_token=qr_rec.qr_token, _external=True)
        data, mime = _render_qr_bytes(target_url, fmt)
        resp = Response(data, mimetype=mime)
        if request.args.get("download") == "1":
            resp.headers["Content-Disposition"] = f'attachment; filename="refind_qr_{qr_rec.qr_token[:10]}.{fmt}"'
        return resp

    @app.route("/qr/<qr_token>")
    def qr_scan_page(qr_token):
        qr_rec = ItemQRCode.query.filter_by(qr_token=qr_token).first()
        if not qr_rec or not qr_rec.item or qr_rec.item.is_deleted:
            return render_template("qr_scan.html", qr_rec=None, item=None, disabled_reason="Invalid or unknown QR code."), 404

        if not qr_rec.is_active:
            return (
                render_template(
                    "qr_scan.html",
                    qr_rec=qr_rec,
                    item=None,
                    disabled_reason=qr_rec.disabled_reason or "This QR code has been disabled by an administrator.",
                ),
                403,
            )

        user = get_current_user()
        # Audit scan & flag suspicious high-frequency scanning
        recent_cutoff = utcnow() - timedelta(minutes=15)
        recent_scans = QRScanLog.query.filter(
            QRScanLog.qr_id == qr_rec.id, QRScanLog.scanned_at >= recent_cutoff
        ).count()
        is_suspicious_now = recent_scans >= 10
        if is_suspicious_now:
            qr_rec.is_suspicious = True

        scan_log = QRScanLog(
            qr_id=qr_rec.id,
            scanner_user_id=user.id if user else None,
            ip_address=(request.remote_addr or "")[:64],
            user_agent=(request.headers.get("User-Agent") or "")[:200],
            is_flagged=is_suspicious_now,
        )
        qr_rec.scan_count = (qr_rec.scan_count or 0) + 1
        qr_rec.last_scanned_at = utcnow()
        db.session.add(scan_log)
        db.session.commit()

        item = qr_rec.item
        user_contact_request = None
        secure_messages = []
        authorized_contact = None
        if user:
            if user.id != item.user_id:
                user_contact_request = ContactRequest.query.filter_by(
                    found_item_id=item.id, requester_id=user.id
                ).first()
            secure_messages = (
                SecureMessage.query.filter(
                    SecureMessage.item_id == item.id,
                    or_(
                        SecureMessage.sender_id == user.id,
                        SecureMessage.recipient_id == user.id,
                    ),
                )
                .order_by(SecureMessage.created_at.asc())
                .all()
            )
            authorized_contact = (
                get_authorized_finder_contact(user, item)
                if item.report_type == "found"
                else get_authorized_owner_contact_via_qr(user, item)
            )

        return render_template(
            "qr_scan.html",
            qr_rec=qr_rec,
            item=item,
            user_contact_request=user_contact_request,
            secure_messages=secure_messages,
            authorized_contact=authorized_contact,
            disabled_reason=None,
        )

    @app.route("/qr/<qr_token>/found-alert", methods=["POST"])
    @login_required
    def qr_found_alert(qr_token):
        user = get_current_user()
        qr_rec = ItemQRCode.query.filter_by(qr_token=qr_token).first()
        if not qr_rec or not qr_rec.item or qr_rec.item.is_deleted or not qr_rec.is_active:
            abort(404)
        item = qr_rec.item
        if item.user_id == user.id:
            flash("This is your own item report.", "info")
            return redirect(url_for("qr_scan_page", qr_token=qr_token))

        note = request.form.get("note", "").strip() or (
            f"I scanned the ReFind QR code for '{item.title}' and have found this item!"
        )
        msg = SecureMessage(
            item_id=item.id,
            sender_id=user.id,
            recipient_id=item.user_id,
            body=note,
        )
        db.session.add(msg)
        create_notification(
            user_id=item.user_id,
            title=f"QR Scan Alert: Someone Found '{item.title}'!",
            message=f"{user.full_name} scanned your QR tag and clicked 'I Found This Item'. Open Secure Messages to reply privately.",
            link=f"/item/{item.id}#secure-messaging",
            category="match",
        )
        if item.owner and item.owner.email:
            send_email_notification(
                recipient_email=item.owner.email,
                subject=f"[ReFind QR Alert] Someone Found Your Item '{item.title}'!",
                body=(
                    f"Hello {item.owner.full_name},\n\n"
                    f"Great news! {user.full_name} scanned the QR tag for '{item.title}' and clicked 'I Found This Item'.\n"
                    f"Message: {note}\n\n"
                    f"Log in to your ReFind Dashboard to reply securely without exposing your personal phone number.\n— Team ReFind"
                ),
            )
        db.session.commit()
        flash("Owner notified! Your private message has been sent via ReFind Relay.", "success")
        return redirect(url_for("qr_scan_page", qr_token=qr_token))

    @app.route("/about")
    def about():
        return render_template("about.html", stats=get_platform_stats(), weights=app.config["AI_WEIGHTS"])

    @app.route("/contact", methods=["GET", "POST"])
    def contact():
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip()
            subject = request.form.get("subject", "").strip()
            message = request.form.get("message", "").strip()
            if not all([name, email, subject, message]):
                flash("Please fill in all fields before submitting.", "danger")
                return render_template("contact.html")

            msg = ContactMessage(name=name, email=email, subject=subject, message=message)
            db.session.add(msg)
            send_email_notification(
                recipient_email="support@refind.edu",
                subject=f"[ReFind Contact] {subject}",
                body=f"From: {name} <{email}>\n\n{message}",
            )
            db.session.commit()
            flash("Thank you! Your message has been sent to the ReFind team.", "success")
            return redirect(url_for("contact"))
        return render_template("contact.html")

    # -------------------- AUTHENTICATION --------------------

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if get_current_user():
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip().lower()
            phone = request.form.get("phone", "").strip()
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")

            if not all([full_name, email, phone, password, confirm_password]):
                flash("All fields are required.", "danger")
                return render_template("register.html")
            if password != confirm_password:
                flash("Passwords do not match.", "danger")
                return render_template("register.html")
            if len(password) < 6:
                flash("Password must be at least 6 characters long.", "danger")
                return render_template("register.html")
            if User.query.filter_by(email=email).first():
                flash("An account with this email already exists.", "danger")
                return render_template("register.html")

            user = User(full_name=full_name, email=email, phone=phone)
            user.set_password(password)
            db.session.add(user)
            db.session.flush()
            create_notification(
                user_id=user.id,
                title="Welcome to ReFind!",
                message="Your account is active. Report lost or found items and let ReFind AI help reconnect them.",
                link="/report/lost",
                category="system",
            )
            db.session.commit()
            session["user_id"] = user.id
            flash(f"Welcome to ReFind, {user.full_name}!", "success")
            return redirect(url_for("dashboard"))

        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if get_current_user():
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = User.query.filter_by(email=email).first()
            if not user or not user.check_password(password):
                flash("Invalid email or password.", "danger")
                return render_template("login.html")
            if not user.is_active:
                flash("Your account has been suspended. Contact an administrator.", "danger")
                return render_template("login.html")

            session["user_id"] = user.id
            flash(f"Signed in as {user.full_name}.", "success")
            next_url = request.args.get("next") or request.form.get("next")
            if next_url and next_url.startswith("/"):
                return redirect(next_url)
            return redirect(url_for("admin_dashboard" if user.is_admin else "dashboard"))

        return render_template("login.html")

    @app.route("/demo-login/<role>", methods=["POST"])
    def demo_login(role):
        email = "admin@refind.edu" if role == "admin" else "aarav@student.edu"
        user = User.query.filter_by(email=email).first()
        if not user:
            flash("Demo account is unavailable.", "warning")
            return redirect(url_for("login"))
        session["user_id"] = user.id
        flash(f"Signed in with demo account: {user.full_name}", "success")
        return redirect(url_for("admin_dashboard" if user.is_admin else "dashboard"))

    @app.route("/forgot-password", methods=["GET", "POST"])
    def forgot_password():
        demo_token = None
        if request.method == "POST":
            action = request.form.get("action", "request")
            if action == "request":
                email = request.form.get("email", "").strip().lower()
                user = User.query.filter_by(email=email).first()
                if user:
                    token = secrets.token_urlsafe(16)
                    user.reset_token = token
                    send_email_notification(
                        recipient_email=user.email,
                        subject="[ReFind] Password Reset Request",
                        body=f"Use this reset token to update your password: {token}",
                    )
                    db.session.commit()
                    demo_token = token
                flash(
                    "If an account matches that email, a password reset token has been generated (shown below in demo mode).",
                    "info",
                )
            elif action == "reset":
                token = request.form.get("token", "").strip()
                new_pw = request.form.get("new_password", "")
                confirm_pw = request.form.get("confirm_password", "")
                user = User.query.filter_by(reset_token=token).first() if token else None
                if not user:
                    flash("Invalid or expired reset token.", "danger")
                elif len(new_pw) < 6 or new_pw != confirm_pw:
                    flash("Passwords must match and be at least 6 characters.", "danger")
                    demo_token = token
                else:
                    user.set_password(new_pw)
                    user.reset_token = None
                    db.session.commit()
                    flash("Password updated! You can now log in.", "success")
                    return redirect(url_for("login"))

        return render_template("forgot_password.html", demo_token=demo_token)

    @app.route("/logout")
    def logout():
        session.pop("user_id", None)
        flash("You have been logged out.", "info")
        return redirect(url_for("index"))

    # -------------------- REPORTING LOST / FOUND ITEMS --------------------

    def _handle_report_submission(report_type: str):
        user = get_current_user()
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            category = request.form.get("category", "").strip()
            description = request.form.get("description", "").strip()
            event_date_str = request.form.get("event_date", "").strip()
            location_name = request.form.get("location_name", "").strip()
            location_address = request.form.get("location_address", "").strip() or None
            lat_str = request.form.get("latitude", "").strip()
            lng_str = request.form.get("longitude", "").strip()
            contact_info = request.form.get("contact_info", "").strip()
            safe_contact_method = request.form.get("safe_contact_method", "In-App Relay").strip()
            return_option = request.form.get("return_option", "direct_collection").strip()
            collection_location = request.form.get("collection_location", "").strip() or None
            collection_datetime = request.form.get("collection_datetime", "").strip() or None
            return_instructions = request.form.get("return_instructions", "").strip() or None
            hidden_detail = request.form.get("hidden_detail", "").strip() or None
            finder_full_name = request.form.get("finder_full_name", "").strip() or user.full_name
            finder_email = request.form.get("finder_email", "").strip() or user.email
            finder_phone = request.form.get("finder_phone", "").strip() or user.phone
            share_phone_with_owner = request.form.get("share_phone_with_owner") in ("on", "true", "1", "yes")
            exact_location = request.form.get("exact_location", "").strip() or None
            hide_exact_location = request.form.get("hide_exact_location", "on") in ("on", "true", "1", "yes")

            if not all([title, category, description, event_date_str, location_name]):
                flash("Please fill out all required fields.", "danger")
                return render_template("report_item.html", report_type=report_type, today=date.today().isoformat())

            try:
                event_date = datetime.strptime(event_date_str, "%Y-%m-%d").date()
            except ValueError:
                flash("Please select a valid date.", "danger")
                return render_template("report_item.html", report_type=report_type, today=date.today().isoformat())

            latitude, longitude, loc_err = _validate_lat_lng(lat_str, lng_str)
            if loc_err:
                flash(loc_err, "danger")
                return render_template("report_item.html", report_type=report_type, today=date.today().isoformat())

            try:
                img_filename, img_path = save_uploaded_image(
                    request.files.get("image"), app.config["UPLOAD_FOLDER"]
                )
            except ValueError as err:
                flash(str(err), "danger")
                return render_template("report_item.html", report_type=report_type, today=date.today().isoformat())

            cls_result = classify_item_image(img_path, title, description)

            initial_status = (
                "Found Report Submitted" if report_type == "found" else "Lost Report Submitted"
            )
            if report_type == "found" and return_option == "college_office" and collection_location:
                initial_status = "Submitted to Lost and Found Office"

            item = Item(
                user_id=user.id,
                report_type=report_type,
                title=title,
                category=category,
                description=description,
                image_filename=img_filename,
                ai_tags=", ".join(cls_result["tags"]),
                ai_dominant_color=cls_result["dominant_color"],
                ai_features=json.dumps(cls_result["features"]) if cls_result["features"] else None,
                event_date=event_date,
                location_name=location_name,
                location_address=location_address or location_name,
                exact_location=exact_location,
                hide_exact_location=hide_exact_location,
                latitude=latitude,
                longitude=longitude,
                contact_info=contact_info or user.email,
                safe_contact_method=safe_contact_method,
                finder_full_name=finder_full_name if report_type == "found" else None,
                finder_email=finder_email if report_type == "found" else None,
                finder_phone=finder_phone if report_type == "found" else None,
                share_phone_with_owner=share_phone_with_owner if report_type == "found" else False,
                return_option=return_option if return_option in app.config["RETURN_OPTIONS"] else "direct_collection",
                collection_location=collection_location,
                collection_datetime=collection_datetime,
                return_instructions=return_instructions,
                hidden_detail=hidden_detail,
                status=initial_status,
            )
            db.session.add(item)
            points_earned = 25 if report_type == "found" else 10
            user.reward_points = (user.reward_points or 0) + points_earned
            db.session.commit()
            ensure_item_qr_code(item)

            matches = generate_matches_for_item(item, notify_callback=notify_potential_match)
            radius_km = app.config.get("NEARBY_MATCH_RADIUS_METERS", 500) / 1000.0
            high_matches = []
            for m in matches:
                other_id = m.found_item_id if item.report_type == "lost" else m.lost_item_id
                other_item = db.session.get(Item, other_id)
                dist_km = calculate_distance_km(item, other_item) if other_item else None
                if m.overall_score >= app.config["MATCH_ALERT_THRESHOLD"] or (
                    dist_km is not None and dist_km <= radius_km and m.category_score >= 50.0
                ):
                    high_matches.append(m)
            if high_matches:
                if item.status in ("Lost Report Submitted", "Found Report Submitted"):
                    item.status = "Possible Match Found"
                db.session.commit()
                flash(
                    f"Report submitted (+{points_earned} reward pts)! ReFind AI found {len(high_matches)} potential match(es) and emailed alerts.",
                    "success",
                )
            else:
                flash(
                    f"Report submitted (+{points_earned} reward pts)! ReFind AI will notify you as soon as a match appears.",
                    "success",
                )

            return redirect(url_for("item_detail", item_id=item.id))

        return render_template("report_item.html", report_type=report_type, today=date.today().isoformat())

    @app.route("/report/lost", methods=["GET", "POST"])
    @login_required
    def report_lost():
        return _handle_report_submission("lost")

    @app.route("/report/found", methods=["GET", "POST"])
    @login_required
    def report_found():
        return _handle_report_submission("found")

    # -------------------- SEARCH & ITEM DETAILS --------------------

    def _query_filtered_items(args):
        q = args.get("q", "").strip()
        report_type = args.get("type", "all").strip().lower()
        category = args.get("category", "").strip()
        location = args.get("location", "").strip()
        date_from = args.get("date_from", "").strip()
        date_to = args.get("date_to", "").strip()
        sort_by = args.get("sort", "newest").strip()

        query = Item.query.filter(
            Item.is_deleted == False,  # noqa: E712
            Item.status.notin_(app.config["RESOLVED_STATUSES"]),
        )
        if report_type in ("lost", "found"):
            query = query.filter(Item.report_type == report_type)
        if category and category != "All":
            query = query.filter(Item.category == category)
        if location:
            query = query.filter(Item.location_name.ilike(f"%{location}%"))
        if q:
            like = f"%{q}%"
            query = query.filter(
                or_(
                    Item.title.ilike(like),
                    Item.description.ilike(like),
                    Item.ai_tags.ilike(like),
                    Item.location_name.ilike(like),
                )
            )
        if date_from:
            try:
                query = query.filter(Item.event_date >= datetime.strptime(date_from, "%Y-%m-%d").date())
            except ValueError:
                pass
        if date_to:
            try:
                query = query.filter(Item.event_date <= datetime.strptime(date_to, "%Y-%m-%d").date())
            except ValueError:
                pass

        if sort_by == "oldest":
            query = query.order_by(Item.event_date.asc(), Item.created_at.asc())
        else:
            query = query.order_by(Item.created_at.desc())

        return query.all()

    @app.route("/search")
    def search():
        items = _query_filtered_items(request.args)
        map_items = [
            {
                "id": i.id,
                "title": i.title,
                "report_type": i.report_type,
                "category": i.category,
                "location_name": i.location_name,
                "lat": i.latitude if (i.report_type == "lost" or not i.hide_exact_location) else round(i.latitude, 2),
                "lng": i.longitude if (i.report_type == "lost" or not i.hide_exact_location) else round(i.longitude, 2),
                "image_url": url_for("static", filename=f"uploads/{i.image_filename}") if i.image_filename else None,
                "url": url_for("item_detail", item_id=i.id),
            }
            for i in items
            if i.latitude is not None and i.longitude is not None
        ]
        return render_template("search.html", items=items, map_items=map_items, filters=request.args)

    @app.route("/item/<int:item_id>")
    def item_detail(item_id):
        item = db.session.get(Item, item_id)
        if not item:
            abort(404)
        user = get_current_user()
        if item.is_deleted and (not user or (user.id != item.user_id and not user.is_admin)):
            abort(404)

        opposite_type = "found" if item.report_type == "lost" else "lost"
        is_closed = item.is_deleted or item.status in app.config["RESOLVED_STATUSES"]

        match_rows = []
        if not is_closed:
            candidates = Item.query.filter(
                Item.report_type == opposite_type,
                Item.is_deleted == False,  # noqa: E712
                Item.status.notin_(app.config["RESOLVED_STATUSES"]),
                Item.id != item.id,
            ).all()

            for cand in candidates:
                lost_i = item if item.report_type == "lost" else cand
                found_i = cand if item.report_type == "lost" else item
                existing = Match.query.filter_by(
                    lost_item_id=lost_i.id, found_item_id=found_i.id
                ).first()
                if not existing:
                    scores = compute_match_scores(lost_i, found_i)
                    existing = Match(lost_item_id=lost_i.id, found_item_id=found_i.id, **scores)
                    db.session.add(existing)
                dist_km = calculate_distance_km(item, cand)
                match_rows.append((existing, cand, dist_km))
            db.session.commit()

            match_rows.sort(key=lambda triple: triple[0].overall_score, reverse=True)
        top_matches = match_rows[:6]
        nearby_map_items = [
            {
                "id": cand.id,
                "title": cand.title,
                "report_type": cand.report_type,
                "location_name": cand.location_name,
                "lat": round(cand.latitude, 2),
                "lng": round(cand.longitude, 2),
                "distance_km": dist_km,
                "overall_score": m.overall_score,
                "url": url_for("item_detail", item_id=cand.id),
            }
            for m, cand, dist_km in top_matches
            if cand.latitude is not None and cand.longitude is not None
        ]

        user = get_current_user()
        user_opposite_items = []
        user_existing_claim = None
        secure_messages = []
        conversation_partners = []
        if user:
            user_opposite_items = Item.query.filter_by(
                user_id=user.id, report_type=opposite_type
            ).all()
            user_existing_claim = Claim.query.filter_by(
                item_id=item.id, claimant_id=user.id
            ).first()
            secure_messages = (
                SecureMessage.query.filter(
                    SecureMessage.item_id == item.id,
                    or_(
                        SecureMessage.sender_id == user.id,
                        SecureMessage.recipient_id == user.id,
                    ),
                )
                .order_by(SecureMessage.created_at.asc())
                .all()
            )
        return_requests = []
        if user:
            if user.is_admin or user.id == item.user_id:
                return_requests = (
                    ReturnRequest.query.filter_by(found_item_id=item.id)
                    .order_by(ReturnRequest.created_at.desc())
                    .all()
                )
            else:
                return_requests = (
                    ReturnRequest.query.filter_by(found_item_id=item.id, owner_id=user.id)
                    .order_by(ReturnRequest.created_at.desc())
                    .all()
                )

            if user.id == item.user_id:
                partner_ids = {
                    msg.sender_id if msg.recipient_id == user.id else msg.recipient_id
                    for msg in secure_messages
                }
                for c in item.claims:
                    partner_ids.add(c.claimant_id)
                for rr in return_requests:
                    partner_ids.add(rr.owner_id)
                for _, cand, _ in top_matches:
                    partner_ids.add(cand.user_id)
                partner_ids.discard(user.id)
                if partner_ids:
                    conversation_partners = User.query.filter(User.id.in_(partner_ids)).all()

        finder_contact = get_authorized_finder_contact(user, item)

        user_contact_request = None
        incoming_contact_requests = []
        if user:
            if user.id == item.user_id:
                incoming_contact_requests = (
                    ContactRequest.query.filter_by(found_item_id=item.id)
                    .order_by(ContactRequest.created_at.desc())
                    .all()
                )
            else:
                user_contact_request = ContactRequest.query.filter_by(
                    found_item_id=item.id, requester_id=user.id
                ).first()

        # Public map uses approximate rounded coordinates unless authorized to see exact GPS
        show_exact_map = (
            item.report_type == "lost"
            or (finder_contact and finder_contact.get("latitude") is not None)
            or not item.hide_exact_location
        )
        map_lat = item.latitude if (item.latitude is not None and show_exact_map) else (
            round(item.latitude, 2) if item.latitude is not None else None
        )
        map_lng = item.longitude if (item.longitude is not None and show_exact_map) else (
            round(item.longitude, 2) if item.longitude is not None else None
        )

        qr_rec = ensure_item_qr_code(item)
        owner_qr_contact = (
            get_authorized_owner_contact_via_qr(user, item)
            if (user and item.report_type == "lost")
            else None
        )

        return render_template(
            "item_detail.html",
            item=item,
            match_rows=top_matches,
            nearby_map_items=nearby_map_items,
            user_opposite_items=user_opposite_items,
            user_existing_claim=user_existing_claim,
            secure_messages=secure_messages,
            conversation_partners=conversation_partners,
            return_requests=return_requests,
            finder_contact=finder_contact,
            owner_qr_contact=owner_qr_contact,
            qr_rec=qr_rec,
            user_contact_request=user_contact_request,
            incoming_contact_requests=incoming_contact_requests,
            map_lat=map_lat,
            map_lng=map_lng,
            show_exact_map=show_exact_map,
            nearby_radius_km=app.config.get("NEARBY_MATCH_RADIUS_METERS", 500) / 1000.0,
        )

    # -------------------- CONTACT PERMISSION REQUESTS --------------------

    @app.route("/item/<int:item_id>/contact-request", methods=["POST"])
    @login_required
    def request_contact_permission(item_id):
        user = get_current_user()
        item = db.session.get(Item, item_id)
        if not item or item.is_deleted:
            abort(404)
        if item.user_id == user.id:
            flash("You cannot request contact permission on your own report.", "warning")
            return redirect(request.referrer or url_for("item_detail", item_id=item.id))

        existing = ContactRequest.query.filter_by(
            found_item_id=item.id, requester_id=user.id
        ).first()
        if existing:
            flash(f"You already submitted a contact request (Status: {existing.status}).", "info")
            return redirect(request.referrer or (url_for("item_detail", item_id=item.id) + "#contact-permission"))

        lost_item_id_raw = request.form.get("lost_item_id", "").strip()
        lost_item_id = int(lost_item_id_raw) if lost_item_id_raw.isdigit() else None
        note = request.form.get("message", "").strip() or "Please share your contact permission so we can coordinate return."

        cr = ContactRequest(
            requester_id=user.id,
            finder_id=item.user_id,
            found_item_id=item.id,
            lost_item_id=lost_item_id,
            message=note,
            status="Pending",
        )
        db.session.add(cr)
        create_notification(
            user_id=item.user_id,
            title=f"Contact Permission Request: {item.title}",
            message=f"{user.full_name} wants to contact you regarding '{item.title}'. Accept or Reject in your Dashboard.",
            link=f"/item/{item.id}#contact-permission",
            category="claim",
        )
        target_email = (item.finder_email if item.report_type == "found" else None) or (
            item.owner.email if item.owner else None
        )
        if target_email:
            send_email_notification(
                recipient_email=target_email,
                subject=f"[ReFind] Contact Permission Requested for '{item.title}'",
                body=(
                    f"Hello,\n\n{user.full_name} requested permission to view your phone number "
                    f"for '{item.title}'.\n"
                    f"Message: {note}\n\n"
                    f"Log in to your ReFind Dashboard to Accept or Reject this request.\n— Team ReFind"
                ),
            )
        db.session.commit()
        flash("Contact permission request sent! The item reporter has been notified.", "success")
        return redirect(request.referrer or (url_for("item_detail", item_id=item.id) + "#contact-permission"))

    @app.route("/contact-request/<int:req_id>/respond", methods=["POST"])
    @login_required
    def respond_contact_request(req_id):
        user = get_current_user()
        cr = db.session.get(ContactRequest, req_id)
        if not cr:
            abort(404)
        # Strict authorization: ONLY the person who reported the found item can accept or reject
        if cr.finder_id != user.id:
            abort(403)

        decision = request.form.get("decision", "").strip()
        if decision not in ("Accepted", "Rejected"):
            flash("Invalid decision.", "danger")
            return redirect(request.referrer or url_for("dashboard"))

        cr.status = decision
        cr.responded_at = utcnow()

        if decision == "Accepted":
            notif_title = f"Contact Request Accepted: {cr.found_item.title}"
            notif_msg = (
                f"The finder accepted your contact request for '{cr.found_item.title}'. "
                f"You can now view their phone number and exact location securely in your Dashboard."
            )
            email_body = (
                f"Hello {cr.requester.full_name},\n\n"
                f"Your contact permission request for '{cr.found_item.title}' was ACCEPTED.\n"
                f"Log in to ReFind to securely view the finder's phone number and collection details.\n— Team ReFind"
            )
        else:
            notif_title = f"Contact Request Rejected: {cr.found_item.title}"
            notif_msg = (
                f"Your contact permission request for '{cr.found_item.title}' was declined. "
                f"The finder's phone number remains private."
            )
            email_body = (
                f"Hello {cr.requester.full_name},\n\n"
                f"Your contact permission request for '{cr.found_item.title}' was rejected. "
                f"The finder's personal contact details remain private.\n— Team ReFind"
            )

        create_notification(
            user_id=cr.requester_id,
            title=notif_title,
            message=notif_msg,
            link=f"/item/{cr.found_item_id}#contact-permission",
            category="claim",
        )
        if cr.requester and cr.requester.email:
            send_email_notification(
                recipient_email=cr.requester.email,
                subject=f"[ReFind] {notif_title}",
                body=email_body,
            )

        db.session.commit()
        flash(f"Contact request marked as {decision}.", "success")
        return redirect(request.referrer or url_for("dashboard"))

    @app.route("/privacy-settings", methods=["POST"])
    @login_required
    def update_privacy_settings():
        user = get_current_user()
        user.hide_phone_by_default = request.form.get("hide_phone_by_default") in ("on", "true", "1", "yes")
        user.hide_exact_location_by_default = request.form.get("hide_exact_location_by_default") in ("on", "true", "1", "yes")
        db.session.commit()
        flash("Privacy settings updated.", "success")
        return redirect(url_for("dashboard"))

    # -------------------- ITEM COLLECTION & RETURN WORKFLOW --------------------

    @app.route("/item/<int:item_id>/return-request", methods=["POST"])
    @login_required
    def create_return_request(item_id):
        user = get_current_user()
        item = db.session.get(Item, item_id)
        if not item:
            abort(404)
        if item.report_type != "found":
            flash("Return requests can be submitted on Found item reports.", "warning")
            return redirect(url_for("item_detail", item_id=item.id))
        if item.user_id == user.id:
            flash("You cannot request a return for an item you reported as found.", "warning")
            return redirect(url_for("item_detail", item_id=item.id))

        hidden_identifying_details = request.form.get("hidden_identifying_details", "").strip()
        if not hidden_identifying_details:
            flash("Please provide hidden identifying details so the finder or admin can verify ownership.", "danger")
            return redirect(url_for("item_detail", item_id=item.id))

        return_option = request.form.get("return_option") or item.return_option or "direct_collection"
        if return_option not in app.config["RETURN_OPTIONS"]:
            return_option = "direct_collection"
        lost_item_id_raw = request.form.get("lost_item_id", "").strip()
        lost_item_id = int(lost_item_id_raw) if lost_item_id_raw.isdigit() else None
        delivery_address = request.form.get("delivery_address", "").strip() or None

        req = ReturnRequest(
            found_item_id=item.id,
            lost_item_id=lost_item_id,
            owner_id=user.id,
            finder_id=item.user_id,
            return_option=return_option,
            hidden_identifying_details=hidden_identifying_details,
            collection_location=item.collection_location or item.location_name,
            collection_datetime=item.collection_datetime,
            collection_instructions=item.return_instructions,
            delivery_address=delivery_address,
            status="Return Requested",
        )
        db.session.add(req)
        item.status = "Return Requested"
        if lost_item_id:
            linked_lost = db.session.get(Item, lost_item_id)
            if linked_lost and linked_lost.user_id == user.id:
                linked_lost.status = "Return Requested"
        db.session.flush()
        notify_return_lifecycle_event(req, "return_requested")
        db.session.commit()
        flash("Return request submitted! The finder and admin have been notified to verify your hidden details.", "success")
        return redirect(url_for("item_detail", item_id=item.id) + "#return-workflow")

    @app.route("/return-request/<int:req_id>/accept", methods=["POST"])
    @login_required
    def accept_return_request(req_id):
        user = get_current_user()
        req = db.session.get(ReturnRequest, req_id)
        if not req:
            abort(404)
        if user.id != req.finder_id and not user.is_admin:
            abort(403)

        req.ownership_verified = True
        req.verified_by = "admin" if user.is_admin else "finder"
        req.verified_at = utcnow()

        option = request.form.get("return_option") or req.return_option
        if option in app.config["RETURN_OPTIONS"]:
            req.return_option = option

        loc = request.form.get("collection_location", "").strip()
        dt = request.form.get("collection_datetime", "").strip()
        instr = request.form.get("collection_instructions", "").strip()
        courier_name = request.form.get("courier_name", "").strip()
        tracking_ref = request.form.get("tracking_reference", "").strip()

        if loc:
            req.collection_location = loc
            req.found_item.collection_location = loc
        if dt:
            req.collection_datetime = dt
            req.found_item.collection_datetime = dt
        if instr:
            req.collection_instructions = instr
            req.found_item.return_instructions = instr
        if courier_name:
            req.courier_name = courier_name
        if tracking_ref:
            req.tracking_reference = tracking_ref

        req.found_item.return_option = req.return_option

        if req.return_option == "college_office":
            req.status = "Submitted to Lost and Found Office"
            event = "office"
        elif req.return_option == "delivery_courier" and (courier_name or tracking_ref):
            req.status = "Dispatched"
            event = "dispatched"
        elif dt or loc:
            req.status = "Collection Scheduled"
            event = "scheduled"
        else:
            req.status = "Return Requested"
            event = "accepted"

        req.found_item.status = req.status
        if req.lost_item:
            req.lost_item.status = req.status

        notify_return_lifecycle_event(req, "accepted")
        if event != "accepted":
            notify_return_lifecycle_event(req, event)

        db.session.commit()
        flash(f"Ownership verified and return status updated to '{req.status}'. Automatic email sent to owner!", "success")
        return redirect(request.referrer or url_for("item_detail", item_id=req.found_item_id))

    @app.route("/return-request/<int:req_id>/status", methods=["POST"])
    @login_required
    def update_return_status(req_id):
        user = get_current_user()
        req = db.session.get(ReturnRequest, req_id)
        if not req:
            abort(404)
        is_party = user.id in (req.finder_id, req.owner_id) or user.is_admin
        if not is_party:
            abort(403)

        new_status = request.form.get("status", "").strip()
        note = request.form.get("note", "").strip()
        courier_name = request.form.get("courier_name", "").strip()
        tracking_ref = request.form.get("tracking_reference", "").strip()
        loc = request.form.get("collection_location", "").strip()
        dt = request.form.get("collection_datetime", "").strip()

        if new_status not in app.config["ITEM_STATUSES"]:
            flash("Invalid item return status.", "danger")
            return redirect(request.referrer or url_for("dashboard"))

        if new_status == "Successfully Returned" and not req.ownership_verified:
            flash("Ownership must be verified using hidden identifying details before marking as Successfully Returned.", "warning")
            return redirect(request.referrer or url_for("item_detail", item_id=req.found_item_id))

        # Only finder or admin can mark office dropoff / scheduled / dispatched; owner/finder/admin can confirm delivered/returned
        if new_status in ("Collection Scheduled", "Submitted to Lost and Found Office", "Dispatched") and user.id not in (req.finder_id,) and not user.is_admin:
            abort(403)

        if loc:
            req.collection_location = loc
        if dt:
            req.collection_datetime = dt
        if courier_name:
            req.courier_name = courier_name
        if tracking_ref:
            req.tracking_reference = tracking_ref

        already_returned = req.status == "Successfully Returned"
        req.status = new_status
        req.found_item.status = new_status
        if req.lost_item:
            req.lost_item.status = new_status

        event_map = {
            "Collection Scheduled": "scheduled",
            "Submitted to Lost and Found Office": "office",
            "Dispatched": "dispatched",
            "Delivered": "delivered",
            "Successfully Returned": "returned",
        }
        event = event_map.get(new_status, "accepted")

        if new_status == "Successfully Returned" and not already_returned and req.finder:
            req.finder.reward_points = (req.finder.reward_points or 0) + 50
        if new_status in app.config["RESOLVED_STATUSES"]:
            now_ts = utcnow()
            if not req.found_item.resolved_at:
                req.found_item.resolved_at = now_ts
            if req.lost_item and not req.lost_item.resolved_at:
                req.lost_item.resolved_at = now_ts

        notify_return_lifecycle_event(req, event, extra_note=note)
        db.session.commit()
        flash(f"Return status updated to '{new_status}' and notification email sent.", "success")
        return redirect(request.referrer or url_for("item_detail", item_id=req.found_item_id))

    @app.route("/item/<int:item_id>/message", methods=["POST"])
    @login_required
    def send_secure_message(item_id):
        user = get_current_user()
        item = db.session.get(Item, item_id)
        if not item:
            abort(404)
        body = request.form.get("body", "").strip()
        if not body:
            flash("Please enter a message before sending.", "warning")
            return redirect(url_for("item_detail", item_id=item.id))

        if user.id == item.user_id:
            recipient_id_raw = request.form.get("recipient_id", "").strip()
            recipient = db.session.get(User, int(recipient_id_raw)) if recipient_id_raw.isdigit() else None
            if not recipient or recipient.id == user.id:
                flash("Please select a valid recipient to message.", "warning")
                return redirect(url_for("item_detail", item_id=item.id))
        else:
            recipient = item.owner

        msg = SecureMessage(
            item_id=item.id,
            sender_id=user.id,
            recipient_id=recipient.id,
            body=body,
        )
        db.session.add(msg)
        create_notification(
            user_id=recipient.id,
            title=f"New Secure Message on '{item.title}'",
            message=f"{user.full_name} sent you a private in-app message.",
            link=f"/item/{item.id}#secure-messaging",
            category="system",
        )
        db.session.commit()
        flash("Secure message sent privately via ReFind Relay.", "success")
        return redirect(url_for("item_detail", item_id=item.id) + "#secure-messaging")

    @app.route("/item/<int:item_id>/claim", methods=["POST"])
    @login_required
    def submit_claim(item_id):
        user = get_current_user()
        item = db.session.get(Item, item_id)
        if not item:
            abort(404)
        if item.user_id == user.id:
            flash("You cannot submit a claim on your own report.", "warning")
            return redirect(url_for("item_detail", item_id=item.id))

        proof_description = request.form.get("proof_description", "").strip()
        identifying_marks = request.form.get("identifying_marks", "").strip()
        matched_item_id = request.form.get("matched_item_id") or None
        if matched_item_id:
            matched_item_id = int(matched_item_id)

        if not proof_description:
            flash("Please provide proof or verification details to submit a claim.", "danger")
            return redirect(url_for("item_detail", item_id=item.id))

        existing = Claim.query.filter_by(
            item_id=item.id, claimant_id=user.id, status="pending"
        ).first()
        if existing:
            flash("You already have a pending claim for this item.", "info")
            return redirect(url_for("item_detail", item_id=item.id))

        claim = Claim(
            item_id=item.id,
            matched_item_id=matched_item_id,
            claimant_id=user.id,
            proof_description=proof_description,
            identifying_marks=identifying_marks,
        )
        db.session.add(claim)

        create_notification(
            user_id=item.user_id,
            title=f"New Verification Claim on '{item.title}'",
            message=f"{user.full_name} submitted an ownership verification claim. Review is pending with Admin.",
            link=f"/item/{item.id}",
            category="claim",
        )
        send_email_notification(
            recipient_email=item.owner.email,
            subject=f"[ReFind] New Claim Submitted for '{item.title}'",
            body=(
                f"Hello {item.owner.full_name},\n\n"
                f"{user.full_name} has submitted a claim for '{item.title}'.\n"
                f"Proof summary: {proof_description}\n\n"
                f"An administrator will verify the details shortly."
            ),
        )
        db.session.commit()
        flash("Claim submitted! Our admin & item reporter will verify your ownership details.", "success")
        return redirect(url_for("dashboard"))

    def _close_related_records_on_resolution(item: Item, new_status: str, actor_user: User):
        """Cancel/close open matches, return requests, claims, and notify affected finders/counterparties."""
        notified_user_ids = set()

        # 1. Close open ReturnRequests involving this item
        open_reqs = ReturnRequest.query.filter(
            or_(
                ReturnRequest.found_item_id == item.id,
                ReturnRequest.lost_item_id == item.id,
            ),
            ReturnRequest.status.notin_(["Successfully Returned", "Cancelled", "Rejected"]),
        ).all()
        for rr in open_reqs:
            rr.status = "Cancelled"
            other_id = rr.finder_id if rr.owner_id == item.user_id else rr.owner_id
            if other_id and other_id != actor_user.id:
                notified_user_ids.add(other_id)

        # 2. Close active Matches & collect matched finders/owners
        related_matches = Match.query.filter(
            or_(Match.lost_item_id == item.id, Match.found_item_id == item.id)
        ).all()
        for m in related_matches:
            if m.status != "confirmed":
                m.status = "cancelled"
            if m.overall_score >= app.config["MATCH_ALERT_THRESHOLD"]:
                other_item = m.found_item if m.lost_item_id == item.id else m.lost_item
                if other_item and other_item.user_id != actor_user.id:
                    notified_user_ids.add(other_item.user_id)

        # 3. Close pending Claims involving this item
        pending_claims = Claim.query.filter(
            or_(Claim.item_id == item.id, Claim.matched_item_id == item.id),
            Claim.status == "pending",
        ).all()
        for c in pending_claims:
            c.status = "rejected"
            c.admin_notes = f"Closed automatically: item marked '{new_status}'."
            c.reviewed_at = utcnow()
            if c.claimant_id != actor_user.id:
                notified_user_ids.add(c.claimant_id)

        # 4. Mark item owner's old unread match notifications as read
        Notification.query.filter(
            Notification.user_id == item.user_id,
            Notification.category == "match",
            Notification.link == f"/item/{item.id}",
            Notification.is_read == False,  # noqa: E712
        ).update({"is_read": True})

        # 5. Notify any finder or matched counterparty whose match/return was in progress
        for uid in notified_user_ids:
            counterparty = db.session.get(User, uid)
            if not counterparty:
                continue
            create_notification(
                user_id=uid,
                title=f"Report Closed ({new_status}): {item.title}",
                message=(
                    f"'{item.title}' has been marked '{new_status}'. "
                    f"Any active match or return request for this report has been closed."
                ),
                link="/dashboard",
                category="system",
            )
            send_email_notification(
                recipient_email=counterparty.email,
                subject=f"[ReFind] Report Update: '{item.title}' ({new_status})",
                body=(
                    f"Hello {counterparty.full_name},\n\n"
                    f"The report '{item.title}' has been updated to '{new_status}'.\n"
                    f"Any open match or return coordination for this item has been closed automatically.\n\n"
                    f"Thank you for using ReFind!"
                ),
            )

    @app.route("/item/<int:item_id>/mark-found", methods=["POST"])
    @login_required
    def mark_item_found(item_id):
        user = get_current_user()
        item = db.session.get(Item, item_id)
        if not item:
            abort(404)
        if item.user_id != user.id and not user.is_admin:
            abort(403)
        if item.is_deleted:
            flash("Deleted reports cannot be marked as found.", "warning")
            return redirect(url_for("dashboard"))

        item.status = "Found by Owner"
        item.resolved_at = utcnow()
        _close_related_records_on_resolution(item, "Found by Owner", user)
        db.session.commit()
        flash(
            f"'{item.title}' marked as 'Found by Owner', moved to Resolved Reports, and removed from active search & AI matching.",
            "success",
        )
        return redirect(request.referrer or url_for("dashboard"))

    @app.route("/item/<int:item_id>/status", methods=["POST"])
    @login_required
    def update_item_status(item_id):
        user = get_current_user()
        item = db.session.get(Item, item_id)
        if not item:
            abort(404)
        if item.user_id != user.id and not user.is_admin:
            abort(403)
        new_status = request.form.get("status", "Successfully Returned")
        if new_status in app.config["ITEM_STATUSES"] or new_status in ("active", "matched", "claimed", "resolved"):
            item.status = new_status
            if new_status in app.config["RESOLVED_STATUSES"]:
                item.resolved_at = item.resolved_at or utcnow()
                _close_related_records_on_resolution(item, new_status, user)
            db.session.commit()
            flash(f"Item status updated to '{new_status}'.", "success")
        return redirect(request.referrer or url_for("dashboard"))

    @app.route("/item/<int:item_id>/delete", methods=["POST"])
    @login_required
    def delete_item(item_id):
        user = get_current_user()
        item = db.session.get(Item, item_id)
        if not item:
            abort(404)
        if item.user_id != user.id and not user.is_admin:
            abort(403)

        new_status = "Deleted by Admin" if (user.is_admin and item.user_id != user.id) else "Deleted by Owner"
        item.is_deleted = True
        item.deleted_at = utcnow()
        item.status = new_status
        _close_related_records_on_resolution(item, new_status, user)
        db.session.commit()
        flash("Report removed from active listings and archived for audit history.", "info")
        return redirect(url_for("admin_dashboard" if (user.is_admin and item.user_id != user.id) else "dashboard"))

    # -------------------- USER DASHBOARD --------------------

    @app.route("/dashboard")
    @login_required
    def dashboard():
        user = get_current_user()
        my_lost = (
            Item.query.filter(
                Item.user_id == user.id,
                Item.report_type == "lost",
                Item.is_deleted == False,  # noqa: E712
                Item.status.notin_(app.config["RESOLVED_STATUSES"]),
            )
            .order_by(Item.created_at.desc())
            .all()
        )
        my_found = (
            Item.query.filter(
                Item.user_id == user.id,
                Item.report_type == "found",
                Item.is_deleted == False,  # noqa: E712
                Item.status.notin_(app.config["RESOLVED_STATUSES"]),
            )
            .order_by(Item.created_at.desc())
            .all()
        )
        resolved_reports = (
            Item.query.filter(
                Item.user_id == user.id,
                Item.is_deleted == False,  # noqa: E712
                Item.status.in_(app.config["RESOLVED_STATUSES"]),
            )
            .order_by(Item.resolved_at.desc(), Item.created_at.desc())
            .all()
        )
        all_my_items = my_lost + my_found + resolved_reports
        active_item_ids = [i.id for i in my_lost + my_found]
        all_my_item_ids = [i.id for i in all_my_items]

        possible_matches = []
        if active_item_ids:
            raw_matches = (
                Match.query.filter(
                    Match.status != "cancelled",
                    or_(
                        Match.lost_item_id.in_(active_item_ids),
                        Match.found_item_id.in_(active_item_ids),
                    ),
                )
                .order_by(Match.overall_score.desc())
                .limit(20)
                .all()
            )
            possible_matches = [
                m
                for m in raw_matches
                if m.lost_item
                and m.found_item
                and not m.lost_item.is_deleted
                and not m.found_item.is_deleted
                and m.lost_item.status not in app.config["RESOLVED_STATUSES"]
                and m.found_item.status not in app.config["RESOLVED_STATUSES"]
            ][:12]

        notifications = (
            Notification.query.filter_by(user_id=user.id)
            .order_by(Notification.created_at.desc())
            .limit(20)
            .all()
        )
        my_claims = (
            Claim.query.filter_by(claimant_id=user.id)
            .order_by(Claim.created_at.desc())
            .all()
        )
        claims_on_my_items = []
        if all_my_item_ids:
            claims_on_my_items = (
                Claim.query.filter(Claim.item_id.in_(all_my_item_ids))
                .order_by(Claim.created_at.desc())
                .all()
            )
        raw_messages = (
            SecureMessage.query.filter(
                or_(
                    SecureMessage.sender_id == user.id,
                    SecureMessage.recipient_id == user.id,
                )
            )
            .order_by(SecureMessage.created_at.desc())
            .limit(20)
            .all()
        )
        secure_messages = []
        for m in raw_messages:
            is_sent = m.sender_id == user.id
            other_user = m.recipient if is_sent else m.sender
            other_label = other_user.full_name if other_user else "ReFind User"
            if (
                m.item
                and m.item.report_type == "found"
                and other_user
                and other_user.id == m.item.user_id
                and not get_authorized_finder_contact(user, m.item)
            ):
                other_label = "Finder (ReFind Relay)"
            secure_messages.append(
                {
                    "id": m.id,
                    "item": m.item,
                    "body": m.body,
                    "created_at": m.created_at,
                    "is_sent": is_sent,
                    "other_label": other_label,
                }
            )

        my_return_requests = (
            ReturnRequest.query.filter(
                or_(
                    ReturnRequest.owner_id == user.id,
                    ReturnRequest.finder_id == user.id,
                )
            )
            .order_by(ReturnRequest.updated_at.desc())
            .all()
        )

        # Confirmed matches for Owner Dashboard (with backend-filtered finder contact)
        confirmed_matches = []
        seen_found_ids = set()
        for rr in my_return_requests:
            if rr.owner_id == user.id and rr.ownership_verified:
                fc = get_authorized_finder_contact(user, rr.found_item)
                if fc and rr.found_item_id not in seen_found_ids:
                    seen_found_ids.add(rr.found_item_id)
                    confirmed_matches.append(
                        {
                            "found_item": rr.found_item,
                            "finder_contact": fc,
                            "return_option": rr.option_label(),
                            "collection_location": rr.collection_location or rr.found_item.collection_location or rr.found_item.location_name,
                            "collection_datetime": rr.collection_datetime or rr.found_item.collection_datetime or "To be scheduled",
                            "status": rr.status,
                        }
                    )
        for c in my_claims:
            if c.status == "approved" and c.item and c.item.report_type == "found" and c.item_id not in seen_found_ids:
                fc = get_authorized_finder_contact(user, c.item)
                if fc:
                    seen_found_ids.add(c.item_id)
                    confirmed_matches.append(
                        {
                            "found_item": c.item,
                            "finder_contact": fc,
                            "return_option": c.item.return_option_label(),
                            "collection_location": c.item.collection_location or c.item.location_name,
                            "collection_datetime": c.item.collection_datetime or "To be scheduled",
                            "status": c.item.status,
                        }
                    )

        incoming_contact_requests = (
            ContactRequest.query.filter_by(finder_id=user.id)
            .order_by(ContactRequest.created_at.desc())
            .all()
        )
        raw_outgoing_contacts = (
            ContactRequest.query.filter_by(requester_id=user.id)
            .order_by(ContactRequest.created_at.desc())
            .all()
        )
        outgoing_contact_requests = []
        for cr in raw_outgoing_contacts:
            if cr.status == "Accepted" and cr.found_item:
                fc = (
                    get_authorized_finder_contact(user, cr.found_item)
                    if cr.found_item.report_type == "found"
                    else get_authorized_owner_contact_via_qr(user, cr.found_item)
                )
            else:
                fc = None
            outgoing_contact_requests.append({"request": cr, "finder_contact": fc})

        return render_template(
            "dashboard.html",
            my_lost=my_lost,
            my_found=my_found,
            resolved_reports=resolved_reports,
            possible_matches=possible_matches,
            notifications=notifications,
            my_claims=my_claims,
            claims_on_my_items=claims_on_my_items,
            secure_messages=secure_messages,
            my_return_requests=my_return_requests,
            confirmed_matches=confirmed_matches,
            incoming_contact_requests=incoming_contact_requests,
            outgoing_contact_requests=outgoing_contact_requests,
        )

    @app.route("/notifications/read-all", methods=["POST"])
    @login_required
    def read_all_notifications():
        user = get_current_user()
        Notification.query.filter_by(user_id=user.id, is_read=False).update({"is_read": True})
        db.session.commit()
        return redirect(url_for("dashboard"))

    # -------------------- ADMIN DASHBOARD --------------------

    @app.route("/admin")
    @admin_required
    def admin_dashboard():
        stats = get_platform_stats()
        claims = Claim.query.order_by(Claim.created_at.desc()).all()
        items = Item.query.order_by(Item.created_at.desc()).all()
        users = User.query.order_by(User.created_at.desc()).all()
        email_logs = EmailLog.query.order_by(EmailLog.created_at.desc()).limit(30).all()
        contact_messages = ContactMessage.query.order_by(ContactMessage.created_at.desc()).limit(15).all()
        return_requests = ReturnRequest.query.order_by(ReturnRequest.updated_at.desc()).all()
        matches = Match.query.order_by(Match.overall_score.desc()).limit(30).all()
        qr_codes = ItemQRCode.query.order_by(ItemQRCode.created_at.desc()).all()
        qr_scan_logs = QRScanLog.query.order_by(QRScanLog.scanned_at.desc()).limit(30).all()
        return render_template(
            "admin.html",
            stats=stats,
            claims=claims,
            items=items,
            users=users,
            email_logs=email_logs,
            contact_messages=contact_messages,
            return_requests=return_requests,
            matches=matches,
            qr_codes=qr_codes,
            qr_scan_logs=qr_scan_logs,
        )

    @app.route("/admin/qr/<int:qr_id>/toggle", methods=["POST"])
    @admin_required
    def admin_toggle_qr(qr_id):
        qr_rec = db.session.get(ItemQRCode, qr_id)
        if not qr_rec:
            abort(404)
        qr_rec.is_active = not qr_rec.is_active
        if not qr_rec.is_active:
            qr_rec.disabled_reason = (
                request.form.get("disabled_reason", "").strip()
                or "Disabled by Admin due to invalid or misused QR activity."
            )
        else:
            qr_rec.disabled_reason = None
        db.session.commit()
        flash(
            f"QR code for '{qr_rec.item.title}' is now {'Active' if qr_rec.is_active else 'Disabled'}.",
            "info",
        )
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/qr/<int:qr_id>/toggle-suspicious", methods=["POST"])
    @admin_required
    def admin_toggle_qr_suspicious(qr_id):
        qr_rec = db.session.get(ItemQRCode, qr_id)
        if not qr_rec:
            abort(404)
        qr_rec.is_suspicious = not qr_rec.is_suspicious
        db.session.commit()
        flash(
            f"QR code suspicious flag {'set' if qr_rec.is_suspicious else 'cleared'} for '{qr_rec.item.title}'.",
            "info",
        )
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/claim/<int:claim_id>/decision", methods=["POST"])
    @admin_required
    def admin_claim_decision(claim_id):
        claim = db.session.get(Claim, claim_id)
        if not claim:
            abort(404)
        decision = request.form.get("decision", "")
        notes = request.form.get("admin_notes", "").strip()
        if decision not in ("approved", "rejected"):
            flash("Invalid decision.", "danger")
            return redirect(url_for("admin_dashboard"))

        claim.status = decision
        claim.admin_notes = notes
        claim.reviewed_at = utcnow()

        if decision == "approved":
            now_ts = utcnow()
            claim.item.status = "Successfully Returned"
            claim.item.resolved_at = claim.item.resolved_at or now_ts
            if claim.item.owner:
                claim.item.owner.reward_points = (claim.item.owner.reward_points or 0) + 50
                create_notification(
                    user_id=claim.item.user_id,
                    title="Reunion Verified! +50 Reward Points",
                    message=f"Your report '{claim.item.title}' was verified and approved. You earned +50 community reward points!",
                    link="/leaderboard",
                    category="system",
                )
            if claim.matched_item:
                claim.matched_item.status = "Successfully Returned"
                claim.matched_item.resolved_at = claim.matched_item.resolved_at or now_ts
                m = Match.query.filter(
                    or_(
                        (Match.lost_item_id == claim.matched_item.id) & (Match.found_item_id == claim.item.id),
                        (Match.found_item_id == claim.matched_item.id) & (Match.lost_item_id == claim.item.id),
                    )
                ).first()
                if m:
                    m.status = "confirmed"

        create_notification(
            user_id=claim.claimant_id,
            title=f"Claim {decision.capitalize()}: {claim.item.title}",
            message=(
                f"Your claim on '{claim.item.title}' was {decision}."
                + (f" Note: {notes}" if notes else "")
            ),
            link=f"/item/{claim.item_id}",
            category="claim",
        )
        send_email_notification(
            recipient_email=claim.claimant.email,
            subject=f"[ReFind] Claim {decision.capitalize()} for '{claim.item.title}'",
            body=(
                f"Hello {claim.claimant.full_name},\n\n"
                f"Your ownership claim for '{claim.item.title}' has been {decision}.\n"
                f"Admin Notes: {notes or 'Verified via ReFind Admin Desk.'}\n\n"
                f"Contact Details for Handover: {claim.item.contact_info or claim.item.owner.email}\n"
                f"— ReFind Admin Team"
            ),
        )
        db.session.commit()
        flash(f"Claim #{claim.id} marked as {decision}.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/user/<int:user_id>/toggle-active", methods=["POST"])
    @admin_required
    def admin_toggle_user(user_id):
        current = get_current_user()
        target = db.session.get(User, user_id)
        if not target:
            abort(404)
        if target.id == current.id:
            flash("You cannot deactivate your own admin account.", "warning")
            return redirect(url_for("admin_dashboard"))
        target.is_active = not target.is_active
        db.session.commit()
        flash(f"User {target.full_name} is now {'active' if target.is_active else 'inactive'}.", "info")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/user/<int:user_id>/toggle-admin", methods=["POST"])
    @admin_required
    def admin_toggle_role(user_id):
        current = get_current_user()
        target = db.session.get(User, user_id)
        if not target:
            abort(404)
        if target.id == current.id:
            flash("You cannot change your own admin role.", "warning")
            return redirect(url_for("admin_dashboard"))
        target.is_admin = not target.is_admin
        db.session.commit()
        flash(
            f"{target.full_name} is now {'an Admin' if target.is_admin else 'a Standard User'}.",
            "info",
        )
        return redirect(url_for("admin_dashboard"))

    # -------------------- REST APIs --------------------

    @app.route("/api/health")
    def api_health():
        return jsonify({"status": "ok", "service": "ReFind AI Lost & Found"})

    @app.route("/api/stats")
    def api_stats():
        return jsonify(get_platform_stats())

    @app.route("/api/items")
    def api_items():
        items = _query_filtered_items(request.args)
        return jsonify({"count": len(items), "items": [i.to_dict() for i in items]})

    @app.route("/api/items/<int:item_id>/finder-contact")
    @login_required
    def api_finder_contact(item_id):
        user = get_current_user()
        item = db.session.get(Item, item_id)
        if not item:
            return jsonify({"error": "Item not found"}), 404
        fc = (
            get_authorized_finder_contact(user, item)
            if item.report_type == "found"
            else get_authorized_owner_contact_via_qr(user, item)
        )
        if not fc:
            return jsonify(
                {"error": "Forbidden: contact details are private until permission or verification is approved."}
            ), 403
        return jsonify({"item_id": item.id, "finder_contact": fc})

    @app.route("/api/qr/generate/<int:item_id>", methods=["POST"])
    @login_required
    def api_generate_qr(item_id):
        user = get_current_user()
        item = db.session.get(Item, item_id)
        if not item or item.is_deleted:
            return jsonify({"error": "Item not found"}), 404
        if item.user_id != user.id and not user.is_admin:
            return jsonify({"error": "Forbidden"}), 403
        qr_rec = ensure_item_qr_code(item)
        return jsonify(
            {
                "item_id": item.id,
                "qr_token": qr_rec.qr_token,
                "is_active": qr_rec.is_active,
                "scan_url": url_for("qr_scan_page", qr_token=qr_rec.qr_token, _external=True),
                "svg_url": url_for("qr_image", qr_token=qr_rec.qr_token, fmt="svg"),
                "png_url": url_for("qr_image", qr_token=qr_rec.qr_token, fmt="png"),
            }
        )

    @app.route("/api/qr/<qr_token>")
    def api_qr_details(qr_token):
        qr_rec = ItemQRCode.query.filter_by(qr_token=qr_token).first()
        if not qr_rec or not qr_rec.item or qr_rec.item.is_deleted:
            return jsonify({"error": "QR code not found"}), 404
        if not qr_rec.is_active:
            return jsonify({"error": "QR code disabled", "reason": qr_rec.disabled_reason}), 403
        return jsonify(
            {
                "qr_token": qr_rec.qr_token,
                "is_active": qr_rec.is_active,
                "scan_count": qr_rec.scan_count,
                "item": qr_rec.item.to_dict(),
            }
        )

    @app.route("/api/items/<int:item_id>/matches")
    def api_item_matches(item_id):
        item = db.session.get(Item, item_id)
        if not item or item.is_deleted:
            return jsonify({"error": "Item not found"}), 404
        if item.status in app.config["RESOLVED_STATUSES"]:
            return jsonify({"item": item.to_dict(), "matches": []})
        opposite = "found" if item.report_type == "lost" else "lost"
        candidates = Item.query.filter(
            Item.report_type == opposite,
            Item.is_deleted == False,  # noqa: E712
            Item.status.notin_(app.config["RESOLVED_STATUSES"]),
            Item.id != item.id,
        ).all()
        results = []
        for cand in candidates:
            lost_i = item if item.report_type == "lost" else cand
            found_i = cand if item.report_type == "lost" else item
            scores = compute_match_scores(lost_i, found_i)
            results.append(
                {
                    "candidate": cand.to_dict(),
                    "scores": scores,
                    "distance_km": calculate_distance_km(item, cand),
                }
            )
        results.sort(key=lambda x: x["scores"]["overall_score"], reverse=True)
        return jsonify({"item": item.to_dict(), "matches": results})

    @app.route("/api/ai/classify", methods=["POST"])
    def api_ai_classify():
        title = request.form.get("title", "")
        description = request.form.get("description", "")
        file = request.files.get("image")

        temp_path = None
        try:
            if file and file.filename and allowed_file(file.filename):
                suffix = "." + file.filename.rsplit(".", 1)[1].lower()
                fd, temp_path = tempfile.mkstemp(suffix=suffix)
                os.close(fd)
                file.save(temp_path)
            result = classify_item_image(temp_path, title, description)
            result.pop("features", None)
            return jsonify(result)
        finally:
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)

    @app.route("/api/notifications/read", methods=["POST"])
    @login_required
    def api_notifications_read():
        user = get_current_user()
        Notification.query.filter_by(user_id=user.id, is_read=False).update({"is_read": True})
        db.session.commit()
        return jsonify({"status": "ok"})

    @app.route("/api/locations/search")
    @login_required
    def api_location_search():
        query = request.args.get("q", "").strip()
        if not query or len(query) < 2:
            return jsonify({"results": [], "error": "Enter at least 2 characters to search any location worldwide."})
        payload = geocoder_search(query)
        payload["provider"] = "google" if app.config.get("GOOGLE_MAPS_API_KEY") else "osm"
        return jsonify(payload)

    @app.route("/api/locations/reverse")
    @login_required
    def api_location_reverse():
        lat, lng, err = _validate_lat_lng(request.args.get("lat"), request.args.get("lng"))
        if err or lat is None or lng is None:
            return jsonify({"error": err or "Latitude and longitude are required."}), 400
        return jsonify(geocoder_reverse(lat, lng))

    @app.route("/api/locations/nearby")
    @login_required
    def api_locations_nearby():
        lat, lng, err = _validate_lat_lng(request.args.get("lat"), request.args.get("lng"))
        if err or lat is None or lng is None:
            return jsonify({"error": err or "Valid latitude and longitude are required."}), 400
        try:
            radius = int(request.args.get("radius", 1500))
        except ValueError:
            radius = 1500
        return jsonify(fetch_nearby_places(lat, lng, radius_m=radius))

    @app.route("/api/locations/lost")
    def api_lost_locations():
        items = Item.query.filter(
            Item.report_type == "lost",
            Item.is_deleted == False,  # noqa: E712
            Item.status.notin_(app.config["RESOLVED_STATUSES"]),
            Item.latitude.isnot(None),
            Item.longitude.isnot(None),
        ).order_by(Item.created_at.desc()).all()
        return jsonify(
            {
                "items": [
                    {
                        "id": it.id,
                        "title": it.title,
                        "category": it.category,
                        "location_name": it.location_name,
                        "location_address": it.location_address or it.location_name,
                        "latitude": it.latitude,
                        "longitude": it.longitude,
                        "event_date": it.event_date.isoformat() if it.event_date else None,
                        "url": url_for("item_detail", item_id=it.id),
                    }
                    for it in items
                ]
            }
        )

    @app.route("/api/locations/found")
    def api_found_locations():
        items = Item.query.filter(
            Item.report_type == "found",
            Item.is_deleted == False,  # noqa: E712
            Item.status.notin_(app.config["RESOLVED_STATUSES"]),
            Item.latitude.isnot(None),
            Item.longitude.isnot(None),
        ).order_by(Item.created_at.desc()).all()
        return jsonify(
            {
                "items": [
                    {
                        "id": it.id,
                        "title": it.title,
                        "category": it.category,
                        "location_name": it.location_name,
                        "location_address": None if it.hide_exact_location else (it.location_address or it.location_name),
                        "latitude": round(it.latitude, 2) if it.hide_exact_location else it.latitude,
                        "longitude": round(it.longitude, 2) if it.hide_exact_location else it.longitude,
                        "approximate": bool(it.hide_exact_location),
                        "event_date": it.event_date.isoformat() if it.event_date else None,
                        "url": url_for("item_detail", item_id=it.id),
                    }
                    for it in items
                ]
            }
        )

    @app.route("/api/locations/compare")
    def api_compare_locations():
        lost_id = request.args.get("lost_id", type=int)
        found_id = request.args.get("found_id", type=int)
        if not lost_id or not found_id:
            return jsonify({"error": "Both lost_id and found_id are required."}), 400
        lost_item = db.session.get(Item, lost_id)
        found_item = db.session.get(Item, found_id)
        if not lost_item or not found_item or lost_item.is_deleted or found_item.is_deleted:
            return jsonify({"error": "One or both reports could not be found."}), 404
        dist_km = calculate_distance_km(lost_item, found_item)
        scores = compute_match_scores(lost_item, found_item)
        radius_km = app.config.get("NEARBY_MATCH_RADIUS_METERS", 500) / 1000.0
        item_details_similar = scores["category_score"] >= 50.0 or scores["image_score"] >= 60.0
        return jsonify(
            {
                "lost_item_id": lost_item.id,
                "found_item_id": found_item.id,
                "distance_km": dist_km,
                "distance_meters": int(round(dist_km * 1000)) if dist_km is not None else None,
                "within_nearby_threshold": bool(dist_km is not None and dist_km <= radius_km),
                "scores": scores,
                "location_sufficient_alone": False,
                "possible_match": bool(
                    item_details_similar
                    and (
                        scores["overall_score"] >= app.config["MATCH_ALERT_THRESHOLD"]
                        or (dist_km is not None and dist_km <= radius_km)
                    )
                ),
            }
        )

    @app.route("/api/items/<int:item_id>/location", methods=["POST"])
    @login_required
    def api_update_item_location(item_id):
        item = db.session.get(Item, item_id)
        if not item or item.is_deleted:
            return jsonify({"error": "Item not found"}), 404
        user = get_current_user()
        if item.user_id != user.id and not user.is_admin:
            return jsonify({"error": "Unauthorized to modify another user's report."}), 403

        payload = request.get_json(silent=True) or {}
        lat, lng, err = _validate_lat_lng(payload.get("latitude"), payload.get("longitude"))
        if err or lat is None or lng is None:
            return jsonify({"error": err or "Valid latitude and longitude are required."}), 400

        location_name = (payload.get("location_name") or "").strip()
        location_address = (payload.get("location_address") or "").strip()
        if location_name:
            item.location_name = location_name[:200]
        if location_address:
            item.location_address = location_address[:400]
        item.latitude = lat
        item.longitude = lng
        db.session.commit()
        return jsonify(
            {
                "status": "ok",
                "item_id": item.id,
                "latitude": item.latitude,
                "longitude": item.longitude,
                "location_name": item.location_name,
                "location_address": item.location_address,
            }
        )

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True, host="127.0.0.1", port=5000)
