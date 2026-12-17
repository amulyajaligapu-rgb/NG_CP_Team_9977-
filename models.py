from datetime import datetime, timezone
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False, index=True)
    phone = db.Column(db.String(30), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    reward_points = db.Column(db.Integer, default=0, nullable=False)
    hide_phone_by_default = db.Column(db.Boolean, default=True, nullable=False)
    hide_exact_location_by_default = db.Column(db.Boolean, default=True, nullable=False)
    reset_token = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    items = db.relationship("Item", backref="owner", lazy=True, cascade="all, delete-orphan")
    notifications = db.relationship(
        "Notification", backref="user", lazy=True, cascade="all, delete-orphan"
    )
    claims = db.relationship(
        "Claim",
        foreign_keys="Claim.claimant_id",
        backref="claimant",
        lazy=True,
        cascade="all, delete-orphan",
    )

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


class Item(db.Model):
    __tablename__ = "items"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    report_type = db.Column(db.String(10), nullable=False, index=True)  # 'lost' or 'found'
    title = db.Column(db.String(160), nullable=False)
    category = db.Column(db.String(80), nullable=False, index=True)
    description = db.Column(db.Text, nullable=False)
    image_filename = db.Column(db.String(255), nullable=True)
    ai_tags = db.Column(db.String(255), nullable=True)
    ai_dominant_color = db.Column(db.String(60), nullable=True)
    ai_features = db.Column(db.Text, nullable=True)  # JSON serialized visual descriptor
    event_date = db.Column(db.Date, nullable=False, index=True)
    location_name = db.Column(db.String(200), nullable=False, index=True)  # Public approximate location
    location_address = db.Column(db.String(400), nullable=True)  # Full geocoded public address
    exact_location = db.Column(db.String(220), nullable=True)  # Private exact location (hidden publicly)
    hide_exact_location = db.Column(db.Boolean, default=True, nullable=False)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    contact_info = db.Column(db.String(180), nullable=True)
    safe_contact_method = db.Column(db.String(100), nullable=True)
    finder_full_name = db.Column(db.String(120), nullable=True)
    finder_email = db.Column(db.String(150), nullable=True)
    finder_phone = db.Column(db.String(30), nullable=True)
    share_phone_with_owner = db.Column(db.Boolean, default=False, nullable=False)
    return_option = db.Column(db.String(40), default="direct_collection", nullable=True)
    collection_location = db.Column(db.String(220), nullable=True)
    collection_datetime = db.Column(db.String(80), nullable=True)
    return_instructions = db.Column(db.Text, nullable=True)
    hidden_detail = db.Column(db.Text, nullable=True)  # Private proof detail for claim verification
    status = db.Column(db.String(60), default="Lost Report Submitted", nullable=False, index=True)
    is_deleted = db.Column(db.Boolean, default=False, nullable=False, index=True)
    resolved_at = db.Column(db.DateTime, nullable=True)
    deleted_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    claims = db.relationship(
        "Claim",
        foreign_keys="Claim.item_id",
        backref="item",
        lazy=True,
        cascade="all, delete-orphan",
    )
    return_requests = db.relationship(
        "ReturnRequest",
        foreign_keys="ReturnRequest.found_item_id",
        backref="found_item",
        lazy=True,
        cascade="all, delete-orphan",
    )
    qr_code = db.relationship(
        "ItemQRCode",
        backref="item",
        uselist=False,
        lazy=True,
        cascade="all, delete-orphan",
    )

    def status_badge(self) -> str:
        s = (self.status or "").lower()
        if (
            "successfully returned" in s
            or "found by owner" in s
            or "delivered" in s
            or "claimed" in s
            or "resolved" in s
        ):
            return "approved"
        if "deleted" in s:
            return "rejected"
        if "match" in s or "scheduled" in s or "office" in s or "dispatched" in s:
            return "matched"
        if "requested" in s:
            return "pending"
        if "found" in s:
            return "found"
        return "lost"

    def return_option_label(self) -> str:
        from config import Config
        return Config.RETURN_OPTIONS.get(self.return_option or "direct_collection", "Option A – Direct Collection")

    def to_dict(self):
        return {
            "id": self.id,
            "report_type": self.report_type,
            "title": self.title,
            "category": self.category,
            "description": self.description,
            "image_filename": self.image_filename,
            "image_url": f"/static/uploads/{self.image_filename}" if self.image_filename else None,
            "ai_tags": [t.strip() for t in (self.ai_tags or "").split(",") if t.strip()],
            "ai_dominant_color": self.ai_dominant_color,
            "event_date": self.event_date.isoformat() if self.event_date else None,
            "location_name": self.location_name,
            "location_address": self.location_address if (self.report_type == "lost" or not self.hide_exact_location) else None,
            "approx_latitude": round(self.latitude, 2) if self.latitude is not None else None,
            "approx_longitude": round(self.longitude, 2) if self.longitude is not None else None,
            "return_option": self.return_option,
            "return_option_label": self.return_option_label(),
            "safe_contact_method": self.safe_contact_method,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Match(db.Model):
    __tablename__ = "matches"

    id = db.Column(db.Integer, primary_key=True)
    lost_item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    found_item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    image_score = db.Column(db.Float, nullable=False, default=0.0)
    category_score = db.Column(db.Float, nullable=False, default=0.0)
    location_score = db.Column(db.Float, nullable=False, default=0.0)
    date_score = db.Column(db.Float, nullable=False, default=0.0)
    overall_score = db.Column(db.Float, nullable=False, default=0.0, index=True)
    status = db.Column(db.String(20), default="suggested", nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    lost_item = db.relationship("Item", foreign_keys=[lost_item_id])
    found_item = db.relationship("Item", foreign_keys=[found_item_id])

    __table_args__ = (
        db.UniqueConstraint("lost_item_id", "found_item_id", name="uq_lost_found_pair"),
    )


class Claim(db.Model):
    __tablename__ = "claims"

    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matched_item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="SET NULL"), nullable=True
    )
    claimant_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    proof_description = db.Column(db.Text, nullable=False)
    identifying_marks = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(20), default="pending", nullable=False, index=True)
    admin_notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    reviewed_at = db.Column(db.DateTime, nullable=True)

    matched_item = db.relationship("Item", foreign_keys=[matched_item_id])


class Notification(db.Model):
    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    title = db.Column(db.String(160), nullable=False)
    message = db.Column(db.Text, nullable=False)
    link = db.Column(db.String(255), nullable=True)
    category = db.Column(db.String(30), default="system", nullable=False)
    is_read = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class EmailLog(db.Model):
    __tablename__ = "email_logs"

    id = db.Column(db.Integer, primary_key=True)
    recipient_email = db.Column(db.String(150), nullable=False)
    subject = db.Column(db.String(200), nullable=False)
    body = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(30), default="logged_demo", nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class ContactMessage(db.Model):
    __tablename__ = "contact_messages"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), nullable=False)
    subject = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class SecureMessage(db.Model):
    __tablename__ = "secure_messages"

    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sender_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    recipient_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    body = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    item = db.relationship("Item", foreign_keys=[item_id])
    sender = db.relationship("User", foreign_keys=[sender_id])
    recipient = db.relationship("User", foreign_keys=[recipient_id])


class ReturnRequest(db.Model):
    __tablename__ = "return_requests"

    id = db.Column(db.Integer, primary_key=True)
    found_item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    lost_item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="SET NULL"), nullable=True
    )
    owner_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    finder_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    return_option = db.Column(db.String(40), nullable=False, default="direct_collection")
    hidden_identifying_details = db.Column(db.Text, nullable=False)
    ownership_verified = db.Column(db.Boolean, default=False, nullable=False)
    verified_by = db.Column(db.String(40), nullable=True)  # 'finder' or 'admin'
    verified_at = db.Column(db.DateTime, nullable=True)

    collection_location = db.Column(db.String(220), nullable=True)
    collection_datetime = db.Column(db.String(80), nullable=True)
    collection_instructions = db.Column(db.Text, nullable=True)

    courier_name = db.Column(db.String(120), nullable=True)
    tracking_reference = db.Column(db.String(120), nullable=True)
    delivery_address = db.Column(db.Text, nullable=True)

    status = db.Column(db.String(60), default="Return Requested", nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    lost_item = db.relationship("Item", foreign_keys=[lost_item_id])
    owner = db.relationship("User", foreign_keys=[owner_id])
    finder = db.relationship("User", foreign_keys=[finder_id])

    def option_label(self) -> str:
        from config import Config
        return Config.RETURN_OPTIONS.get(self.return_option, self.return_option)


class ContactRequest(db.Model):
    __tablename__ = "contact_requests"

    id = db.Column(db.Integer, primary_key=True)
    requester_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    finder_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    found_item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    lost_item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="SET NULL"), nullable=True
    )
    message = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), default="Pending", nullable=False, index=True)  # Pending, Accepted, Rejected
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    responded_at = db.Column(db.DateTime, nullable=True)

    requester = db.relationship("User", foreign_keys=[requester_id])
    finder = db.relationship("User", foreign_keys=[finder_id])
    found_item = db.relationship("Item", foreign_keys=[found_item_id])
    lost_item = db.relationship("Item", foreign_keys=[lost_item_id])

    __table_args__ = (
        db.UniqueConstraint("found_item_id", "requester_id", name="uq_contact_request_pair"),
    )


class ItemQRCode(db.Model):
    __tablename__ = "item_qr_codes"

    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(
        db.Integer, db.ForeignKey("items.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    qr_token = db.Column(db.String(64), unique=True, nullable=False, index=True)
    qr_url = db.Column(db.String(255), nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    disabled_reason = db.Column(db.String(255), nullable=True)
    scan_count = db.Column(db.Integer, default=0, nullable=False)
    is_suspicious = db.Column(db.Boolean, default=False, nullable=False, index=True)
    last_scanned_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    scans = db.relationship(
        "QRScanLog",
        backref="qr_code",
        lazy=True,
        cascade="all, delete-orphan",
    )


class QRScanLog(db.Model):
    __tablename__ = "qr_scan_logs"

    id = db.Column(db.Integer, primary_key=True)
    qr_id = db.Column(
        db.Integer, db.ForeignKey("item_qr_codes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    scanner_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    ip_address = db.Column(db.String(64), nullable=True)
    user_agent = db.Column(db.String(200), nullable=True)
    is_flagged = db.Column(db.Boolean, default=False, nullable=False)
    scanned_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    scanner = db.relationship("User", foreign_keys=[scanner_user_id])
