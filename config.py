import os

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "refind-dev-secret-key-change-in-prod")
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL",
        f"sqlite:///{os.path.join(BASE_DIR, 'instance', 'refind.db')}",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")
    MAX_CONTENT_LENGTH = 8 * 1024 * 1024  # 8 MB max upload
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}

    # Email / SMTP settings (falls back cleanly to in-app EmailLog when unconfigured)
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "")
    MAIL_PORT = int(os.environ.get("MAIL_PORT", 587))
    MAIL_USE_TLS = os.environ.get("MAIL_USE_TLS", "true").lower() == "true"
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_DEFAULT_SENDER = os.environ.get("MAIL_DEFAULT_SENDER", "noreply@refind.local")
    APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://127.0.0.1:5000")

    # Item Return Tracking Statuses (in lifecycle order)
    ITEM_STATUSES = [
        "Lost Report Submitted",
        "Found Report Submitted",
        "Possible Match Found",
        "Return Requested",
        "Collection Scheduled",
        "Submitted to Lost and Found Office",
        "Dispatched",
        "Delivered",
        "Successfully Returned",
        "Found by Owner",
    ]

    RESOLVED_STATUSES = (
        "Found by Owner",
        "Successfully Returned",
        "Delivered",
        "claimed",
        "resolved",
        "Deleted by Owner",
        "Deleted by Admin",
    )

    RETURN_OPTIONS = {
        "direct_collection": "Option A – Direct Collection (Safe Public Spot)",
        "college_office": "Option B – College Lost and Found Office",
        "delivery_courier": "Option C – Delivery or Courier",
    }

    # AI Smart Match Score weights (must sum to 1.0)
    AI_WEIGHTS = {
        "image": 0.40,
        "category": 0.25,
        "location": 0.20,
        "date": 0.15,
    }
    MATCH_ALERT_THRESHOLD = 55.0

    # Google Maps & Location Matching Settings
    # Keep GOOGLE_MAPS_API_KEY in environment variables; never hardcode keys.
    # If empty, ReFind automatically falls back to Leaflet + OpenStreetMap.
    GOOGLE_MAPS_API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "")
    NEARBY_MATCH_RADIUS_METERS = int(os.environ.get("NEARBY_MATCH_RADIUS_METERS", 500))

    CATEGORIES = [
        "Electronics",
        "Wallet & Cards",
        "Bags & Backpacks",
        "Keys",
        "Documents & ID",
        "Jewelry & Watches",
        "Books & Stationery",
        "Accessories & Eyewear",
        "Clothing",
        "Other",
    ]
