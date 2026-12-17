import colorsys
import json
import math
import os
import re
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageFilter, ImageOps

from config import Config
from models import Item, Match, db

RELATED_CATEGORIES = {
    frozenset({"Wallet & Cards", "Documents & ID"}),
    frozenset({"Electronics", "Accessories & Eyewear"}),
    frozenset({"Bags & Backpacks", "Books & Stationery"}),
    frozenset({"Bags & Backpacks", "Clothing"}),
    frozenset({"Keys", "Accessories & Eyewear"}),
}

CATEGORY_KEYWORDS = {
    "Electronics": {
        "phone", "iphone", "samsung", "pixel", "laptop", "macbook", "ipad", "tablet",
        "earbuds", "airpods", "headphone", "charger", "powerbank", "usb", "pendrive",
        "camera", "smartwatch", "calculator", "mouse", "speaker", "kindle",
    },
    "Wallet & Cards": {
        "wallet", "purse", "card", "credit", "debit", "atm", "cash", "coin", "leather", "pouch",
    },
    "Bags & Backpacks": {
        "bag", "backpack", "rucksack", "tote", "handbag", "sling", "duffel", "suitcase", "luggage",
    },
    "Keys": {
        "key", "keys", "keychain", "car key", "bike key", "fob", "lanyard", "keyring",
    },
    "Documents & ID": {
        "id", "passport", "license", "aadhar", "pan", "student card", "certificate",
        "folder", "file", "ticket", "badge", "permit",
    },
    "Jewelry & Watches": {
        "watch", "ring", "necklace", "bracelet", "earring", "gold", "silver", "chain", "bangle",
    },
    "Books & Stationery": {
        "book", "notebook", "textbook", "diary", "pen", "pencil", "journal", "notes", "binder",
    },
    "Accessories & Eyewear": {
        "glasses", "spectacles", "sunglasses", "frame", "umbrella", "bottle", "flask", "cap", "hat",
    },
    "Clothing": {
        "jacket", "hoodie", "coat", "sweater", "scarf", "shirt", "shoe", "gloves", "blazer",
    },
}

STOPWORDS = {
    "the", "a", "an", "and", "or", "in", "on", "at", "near", "by", "with", "of",
    "for", "to", "from", "my", "this", "that", "lost", "found", "item", "color",
}


def _tokenize(text: str) -> set:
    if not text:
        return set()
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return {t for t in tokens if len(t) > 1 and t not in STOPWORDS}


def _describe_rgb_color(r: float, g: float, b: float) -> str:
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    if v < 0.18:
        return "Midnight Black"
    if v > 0.86 and s < 0.14:
        return "Pure White"
    if s < 0.16:
        return "Silver / Gray" if v > 0.55 else "Charcoal Gray"

    hue_deg = h * 360.0
    if hue_deg < 15 or hue_deg >= 345:
        return "Crimson Red"
    if hue_deg < 42:
        return "Warm Brown" if v < 0.55 else "Amber / Orange"
    if hue_deg < 68:
        return "Gold / Yellow"
    if hue_deg < 160:
        return "Forest Green" if v < 0.5 else "Emerald Green"
    if hue_deg < 200:
        return "Teal / Cyan"
    if hue_deg < 255:
        return "Navy Blue" if v < 0.45 else "Cobalt Blue"
    if hue_deg < 295:
        return "Purple / Violet"
    return "Rose / Pink"


def _get_pixels(img: Image.Image) -> list:
    if hasattr(img, "get_flattened_data"):
        return list(img.get_flattened_data())
    return list(img.getdata())


def extract_image_features(image_path: str) -> Optional[Dict]:
    """Extract perceptual dHash, RGB histogram, spatial grid, and edge stats using Pillow."""
    if not image_path or not os.path.exists(image_path):
        return None

    try:
        with Image.open(image_path) as raw_img:
            img = ImageOps.exif_transpose(raw_img).convert("RGB")
            orig_w, orig_h = img.size
            aspect_ratio = round(orig_w / max(orig_h, 1), 3)

            # 1. Perceptual dHash (9x8 grayscale -> 64 bits)
            gray_small = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            pixels = _get_pixels(gray_small)
            dhash_bits = []
            for row in range(8):
                offset = row * 9
                for col in range(8):
                    dhash_bits.append("1" if pixels[offset + col] > pixels[offset + col + 1] else "0")
            dhash = "".join(dhash_bits)

            # 2. 4x4x4 RGB color histogram (64 normalized bins)
            hist_img = img.resize((64, 64), Image.Resampling.BILINEAR)
            bins = [0] * 64
            r_sum = g_sum = b_sum = 0
            hist_pixels = _get_pixels(hist_img)
            total_px = len(hist_pixels)
            for r, g, b in hist_pixels:
                r_sum += r
                g_sum += g
                b_sum += b
                idx = ((r >> 6) << 4) | ((g >> 6) << 2) | (b >> 6)
                bins[idx] += 1
            rgb_hist = [round(count / total_px, 5) for count in bins]

            avg_r = r_sum / total_px
            avg_g = g_sum / total_px
            avg_b = b_sum / total_px
            dominant_color = _describe_rgb_color(avg_r, avg_g, avg_b)

            # 3. 4x4 spatial color grid (48 normalized floats)
            grid_img = img.resize((4, 4), Image.Resampling.BILINEAR)
            spatial_grid = []
            for r, g, b in _get_pixels(grid_img):
                spatial_grid.extend([round(r / 255.0, 4), round(g / 255.0, 4), round(b / 255.0, 4)])

            # 4. Edge density (texture/complexity cue)
            edge_img = img.resize((64, 64), Image.Resampling.BILINEAR).convert("L").filter(ImageFilter.FIND_EDGES)
            edge_vals = _get_pixels(edge_img)
            edge_density = round(sum(edge_vals) / (len(edge_vals) * 255.0), 4)

            return {
                "dhash": dhash,
                "rgb_hist": rgb_hist,
                "spatial_grid": spatial_grid,
                "edge_density": edge_density,
                "aspect_ratio": aspect_ratio,
                "dominant_color": dominant_color,
            }
    except Exception:
        return None


def classify_item_image(
    image_path: Optional[str] = None, title: str = "", description: str = ""
) -> Dict:
    """Predict item category, dominant color, and AI visual tags from image + optional text."""
    features = extract_image_features(image_path) if image_path else None
    tokens = _tokenize(f"{title} {description}")

    # Score categories from keyword evidence
    cat_scores = {cat: 0.0 for cat in Config.CATEGORIES}
    for cat, kws in CATEGORY_KEYWORDS.items():
        for kw in kws:
            kw_parts = kw.split()
            if len(kw_parts) == 1 and kw in tokens:
                cat_scores[cat] += 3.0
            elif len(kw_parts) > 1 and kw in f"{title} {description}".lower():
                cat_scores[cat] += 4.0

    # Add visual cues from Pillow features
    tags: List[str] = []
    dominant_color = "Neutral"
    if features:
        dominant_color = features["dominant_color"]
        tags.append(dominant_color)
        ar = features["aspect_ratio"]
        ed = features["edge_density"]

        if ar < 0.72:
            tags.append("Vertical / Portrait")
            cat_scores["Electronics"] += 0.9
            cat_scores["Books & Stationery"] += 0.6
        elif ar > 1.35:
            tags.append("Wide / Horizontal")
            cat_scores["Wallet & Cards"] += 0.9
            cat_scores["Documents & ID"] += 0.8
            cat_scores["Accessories & Eyewear"] += 0.7
        else:
            tags.append("Compact / Balanced")
            cat_scores["Bags & Backpacks"] += 0.6
            cat_scores["Jewelry & Watches"] += 0.5

        if ed > 0.16:
            tags.append("High-Detail Pattern")
            cat_scores["Keys"] += 0.7
            cat_scores["Bags & Backpacks"] += 0.6
        elif ed < 0.08:
            tags.append("Smooth Surface")
            cat_scores["Electronics"] += 0.7
            cat_scores["Wallet & Cards"] += 0.6
        else:
            tags.append("Moderate Texture")

    best_cat = max(cat_scores, key=lambda c: cat_scores[c])
    best_val = cat_scores[best_cat]
    if best_val <= 0.1:
        best_cat = "Other"
        confidence = 48.0
    else:
        confidence = min(97.0, round(58.0 + best_val * 9.5, 1))

    # Add up to 2 semantic tags from text
    for t in sorted(tokens):
        if len(tags) >= 5:
            break
        if t.capitalize() not in tags:
            tags.append(t.capitalize())

    return {
        "suggested_category": best_cat,
        "confidence": confidence,
        "dominant_color": dominant_color,
        "tags": tags[:5],
        "features": features,
    }


def _cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _dhash_similarity(hash_a: str, hash_b: str) -> float:
    if not hash_a or not hash_b or len(hash_a) != len(hash_b):
        return 0.0
    dist = sum(1 for a, b in zip(hash_a, hash_b) if a != b)
    return max(0.0, 1.0 - (dist / len(hash_a)))


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def calculate_distance_km(item_a: Item, item_b: Item) -> Optional[float]:
    if (
        item_a.latitude is None
        or item_a.longitude is None
        or item_b.latitude is None
        or item_b.longitude is None
    ):
        return None
    return round(
        _haversine_km(item_a.latitude, item_a.longitude, item_b.latitude, item_b.longitude),
        2,
    )


def _compute_image_score(lost_item: Item, found_item: Item) -> float:
    feat_a = None
    feat_b = None
    try:
        if lost_item.ai_features:
            feat_a = json.loads(lost_item.ai_features)
        if found_item.ai_features:
            feat_b = json.loads(found_item.ai_features)
    except Exception:
        feat_a = feat_b = None

    if feat_a and feat_b:
        hist_sim = _cosine_similarity(feat_a.get("rgb_hist", []), feat_b.get("rgb_hist", []))
        grid_a = feat_a.get("spatial_grid", [])
        grid_b = feat_b.get("spatial_grid", [])
        if grid_a and grid_b and len(grid_a) == len(grid_b):
            grid_diff = sum(abs(x - y) for x, y in zip(grid_a, grid_b)) / len(grid_a)
            grid_sim = max(0.0, 1.0 - grid_diff * 1.4)
        else:
            grid_sim = 0.0
        hash_sim = _dhash_similarity(feat_a.get("dhash", ""), feat_b.get("dhash", ""))

        # Aspect ratio penalty if shapes differ dramatically
        ar_a = feat_a.get("aspect_ratio", 1.0)
        ar_b = feat_b.get("aspect_ratio", 1.0)
        ar_ratio = min(ar_a, ar_b) / max(ar_a, ar_b, 0.01)

        raw = (0.45 * hist_sim + 0.30 * grid_sim + 0.25 * hash_sim) * (0.85 + 0.15 * ar_ratio)
        return round(min(99.5, max(5.0, raw * 100.0)), 1)

    # Graceful fallback when a photo wasn't uploaded
    tok_a = _tokenize(f"{lost_item.title} {lost_item.ai_tags or ''}")
    tok_b = _tokenize(f"{found_item.title} {found_item.ai_tags or ''}")
    if not tok_a or not tok_b:
        return 25.0
    overlap = len(tok_a & tok_b) / len(tok_a | tok_b)
    return round(20.0 + overlap * 35.0, 1)


def _compute_category_score(lost_item: Item, found_item: Item) -> float:
    if lost_item.category == found_item.category:
        base = 80.0
    elif frozenset({lost_item.category, found_item.category}) in RELATED_CATEGORIES:
        base = 50.0
    else:
        base = 10.0

    tokens_a = _tokenize(f"{lost_item.title} {lost_item.description} {lost_item.ai_tags or ''}")
    tokens_b = _tokenize(f"{found_item.title} {found_item.description} {found_item.ai_tags or ''}")
    if tokens_a and tokens_b:
        jaccard = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
        bonus = min(20.0, jaccard * 45.0)
    else:
        bonus = 0.0

    return round(min(100.0, base + bonus), 1)


def _compute_location_score(lost_item: Item, found_item: Item) -> float:
    geo_score = None
    if (
        lost_item.latitude is not None
        and lost_item.longitude is not None
        and found_item.latitude is not None
        and found_item.longitude is not None
    ):
        km = _haversine_km(
            lost_item.latitude, lost_item.longitude, found_item.latitude, found_item.longitude
        )
        if km <= 0.2:
            geo_score = 100.0
        elif km <= 1.0:
            geo_score = 98.0 - (km - 0.2) * 16.0
        elif km <= 5.0:
            geo_score = 85.0 - (km - 1.0) * 7.5
        elif km <= 20.0:
            geo_score = 55.0 - (km - 5.0) * 2.0
        else:
            geo_score = max(5.0, 25.0 - (km - 20.0) * 0.4)

    loc_a = _tokenize(lost_item.location_name)
    loc_b = _tokenize(found_item.location_name)
    text_score = 15.0
    if loc_a and loc_b:
        overlap = len(loc_a & loc_b) / len(loc_a | loc_b)
        text_score = round(15.0 + overlap * 85.0, 1)

    if geo_score is not None:
        return round(0.65 * geo_score + 0.35 * text_score, 1)
    return round(text_score, 1)


def _compute_date_score(lost_item: Item, found_item: Item) -> float:
    if not lost_item.event_date or not found_item.event_date:
        return 50.0
    delta_days = (found_item.event_date - lost_item.event_date).days
    if delta_days == 0:
        return 100.0
    if delta_days > 0:
        if delta_days <= 2:
            return 92.0
        if delta_days <= 7:
            return 80.0
        if delta_days <= 14:
            return 64.0
        if delta_days <= 30:
            return 42.0
        return max(10.0, round(35.0 - (delta_days - 30) * 0.5, 1))
    # Found slightly before reported lost date (possible date typo)
    abs_days = abs(delta_days)
    if abs_days == 1:
        return 68.0
    if abs_days == 2:
        return 42.0
    return 12.0


def compute_match_scores(lost_item: Item, found_item: Item) -> Dict[str, float]:
    image_score = _compute_image_score(lost_item, found_item)
    category_score = _compute_category_score(lost_item, found_item)
    location_score = _compute_location_score(lost_item, found_item)
    date_score = _compute_date_score(lost_item, found_item)

    w = Config.AI_WEIGHTS
    overall = (
        w["image"] * image_score
        + w["category"] * category_score
        + w["location"] * location_score
        + w["date"] * date_score
    )
    return {
        "image_score": round(image_score, 1),
        "category_score": round(category_score, 1),
        "location_score": round(location_score, 1),
        "date_score": round(date_score, 1),
        "overall_score": round(overall, 1),
    }


def generate_matches_for_item(item: Item, notify_callback=None) -> List[Match]:
    """Compare a newly reported item against active opposite-type items and save matches."""
    if item.is_deleted or item.status in Config.RESOLVED_STATUSES:
        return []

    opposite_type = "found" if item.report_type == "lost" else "lost"
    candidates = Item.query.filter(
        Item.report_type == opposite_type,
        Item.is_deleted == False,  # noqa: E712
        Item.status.notin_(Config.RESOLVED_STATUSES),
        Item.user_id != item.user_id,
    ).all()

    created_matches: List[Match] = []
    radius_km = getattr(Config, "NEARBY_MATCH_RADIUS_METERS", 500) / 1000.0
    for cand in candidates:
        lost_item = item if item.report_type == "lost" else cand
        found_item = cand if item.report_type == "lost" else item
        scores = compute_match_scores(lost_item, found_item)
        dist_km = calculate_distance_km(lost_item, found_item)
        is_nearby = dist_km is not None and dist_km <= radius_km

        existing = Match.query.filter_by(
            lost_item_id=lost_item.id, found_item_id=found_item.id
        ).first()
        if existing:
            existing.image_score = scores["image_score"]
            existing.category_score = scores["category_score"]
            existing.location_score = scores["location_score"]
            existing.date_score = scores["date_score"]
            existing.overall_score = scores["overall_score"]
            match_obj = existing
        else:
            match_obj = Match(
                lost_item_id=lost_item.id,
                found_item_id=found_item.id,
                **scores,
            )
            db.session.add(match_obj)

        created_matches.append(match_obj)

        if scores["overall_score"] >= Config.MATCH_ALERT_THRESHOLD or (
            is_nearby and scores["category_score"] >= 50.0
        ):
            if cand.status in ("Lost Report Submitted", "Found Report Submitted", "active"):
                cand.status = "Possible Match Found"
            if notify_callback:
                notify_payload = dict(scores, distance_km=dist_km, is_nearby=is_nearby)
                notify_callback(lost_item, found_item, notify_payload)

    db.session.commit()
    created_matches.sort(key=lambda m: m.overall_score, reverse=True)
    return created_matches
