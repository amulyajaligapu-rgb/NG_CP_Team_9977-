import json
import math
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

USER_AGENT = "ReFind-AI-LostAndFound/1.0 (worldwide-openstreetmap-client)"
CACHE_TTL_SECONDS = 900  # 15 minutes
MIN_NOMINATIM_INTERVAL_SECONDS = 1.05

_cache_lock = threading.Lock()
_nominatim_lock = threading.Lock()
_last_nominatim_ts = 0.0
_cache: Dict[str, Tuple[float, Any]] = {}


def _cache_get(key: str) -> Optional[Any]:
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if not entry:
            return None
        ts, value = entry
        if now - ts > CACHE_TTL_SECONDS:
            _cache.pop(key, None)
            return None
        return value


def _cache_set(key: str, value: Any) -> None:
    now = time.monotonic()
    with _cache_lock:
        if len(_cache) >= 500:
            # Evict oldest entry when cache reaches cap
            oldest_key = min(_cache, key=lambda k: _cache[k][0])
            _cache.pop(oldest_key, None)
        _cache[key] = (now, value)


def _throttle_nominatim() -> None:
    """Enforce >= 1 request/sec pacing per OpenStreetMap Nominatim policy."""
    global _last_nominatim_ts
    with _nominatim_lock:
        elapsed = time.monotonic() - _last_nominatim_ts
        if elapsed < MIN_NOMINATIM_INTERVAL_SECONDS:
            time.sleep(MIN_NOMINATIM_INTERVAL_SECONDS - elapsed)
        _last_nominatim_ts = time.monotonic()


def _http_get_json(url: str, timeout: float = 6.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post_json(url: str, form_data: Dict[str, str], timeout: float = 10.0) -> Any:
    encoded = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    earth_radius_m = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lng2 - lng1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    )
    return 2.0 * earth_radius_m * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _format_photon_address(props: Dict[str, Any]) -> str:
    parts = [
        props.get("name"),
        props.get("street"),
        props.get("district") or props.get("suburb"),
        props.get("city") or props.get("town") or props.get("village") or props.get("county"),
        props.get("state"),
        props.get("postcode"),
        props.get("country"),
    ]
    cleaned: List[str] = []
    for p in parts:
        if p and str(p).strip() and str(p).strip() not in cleaned:
            cleaned.append(str(p).strip())
    return ", ".join(cleaned)


def _format_nominatim_label(row: Dict[str, Any], fallback_query: str = "") -> str:
    addr = row.get("address") or {}
    named = (
        row.get("name")
        or addr.get("college")
        or addr.get("university")
        or addr.get("school")
        or addr.get("hospital")
        or addr.get("station")
        or addr.get("amenity")
        or addr.get("building")
        or addr.get("road")
        or addr.get("suburb")
        or addr.get("city")
        or addr.get("town")
    )
    city = addr.get("city") or addr.get("town") or addr.get("state_district") or addr.get("state") or ""
    if named:
        return f"{named}, {city}" if city and city.lower() not in named.lower() else named
    display = row.get("display_name", "")
    return display.split(",")[0].strip() or fallback_query


def search_locations(query: str) -> Dict[str, Any]:
    """Search locations worldwide via Nominatim + OpenStreetMap Photon fallback."""
    clean_q = " ".join((query or "").strip().split())
    if len(clean_q) < 2:
        return {"results": [], "error": "Enter at least 2 characters to search worldwide locations."}

    cache_key = f"search:{clean_q.lower()}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    results: List[Dict[str, Any]] = []
    seen_coords = set()
    api_failed = False

    # 1. Primary: OpenStreetMap Nominatim Geocoding API
    try:
        _throttle_nominatim()
        url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
            {"format": "json", "addressdetails": "1", "limit": "6", "q": clean_q}
        )
        rows = _http_get_json(url, timeout=6.0)
        for row in rows:
            lat_v = round(float(row["lat"]), 6)
            lng_v = round(float(row["lon"]), 6)
            ckey = (round(lat_v, 4), round(lng_v, 4))
            if ckey in seen_coords:
                continue
            seen_coords.add(ckey)
            results.append(
                {
                    "label": _format_nominatim_label(row, clean_q),
                    "address": row.get("display_name", clean_q),
                    "lat": lat_v,
                    "lng": lng_v,
                    "category": row.get("type") or row.get("class") or "place",
                    "source": "nominatim",
                }
            )
    except Exception:
        api_failed = True

    # 2. Companion: OpenStreetMap Photon API handles word-order variations worldwide
    if len(results) < 2:
        try:
            purl = "https://photon.komoot.io/api/?" + urllib.parse.urlencode({"q": clean_q, "limit": "6"})
            pdata = _http_get_json(purl, timeout=6.0)
            for feat in pdata.get("features", []):
                coords = (feat.get("geometry") or {}).get("coordinates") or []
                props = feat.get("properties") or {}
                if len(coords) < 2:
                    continue
                lng_v = round(float(coords[0]), 6)
                lat_v = round(float(coords[1]), 6)
                ckey = (round(lat_v, 4), round(lng_v, 4))
                if ckey in seen_coords:
                    continue
                seen_coords.add(ckey)
                full_addr = _format_photon_address(props) or clean_q
                short_name = props.get("name") or full_addr.split(",")[0].strip()
                city = props.get("city") or props.get("state") or ""
                label = f"{short_name}, {city}" if city and city.lower() not in short_name.lower() else short_name
                results.append(
                    {
                        "label": label,
                        "address": full_addr,
                        "lat": lat_v,
                        "lng": lng_v,
                        "category": props.get("osm_value") or props.get("type") or "place",
                        "source": "photon",
                    }
                )
            api_failed = False
        except Exception:
            if not results:
                api_failed = True

    payload = {
        "results": results[:6],
        "error": (
            "Geocoding service temporarily unavailable. You can click directly on the map to drop a pin."
            if api_failed and not results
            else None
        ),
    }
    if results:
        _cache_set(cache_key, payload)
    return payload


def reverse_geocode(lat: float, lng: float) -> Dict[str, Any]:
    """Reverse-geocode coordinates worldwide via OpenStreetMap Nominatim (or Photon backup)."""
    cache_key = f"reverse:{round(lat, 5)}:{round(lng, 5)}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    label = None
    address = None
    error = None

    try:
        _throttle_nominatim()
        url = "https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(
            {"format": "json", "addressdetails": "1", "lat": f"{lat:.6f}", "lon": f"{lng:.6f}", "zoom": "18"}
        )
        data = _http_get_json(url, timeout=6.0)
        if data and not data.get("error"):
            label = _format_nominatim_label(data)
            address = data.get("display_name") or label
    except Exception:
        pass

    if not address:
        try:
            purl = "https://photon.komoot.io/reverse?" + urllib.parse.urlencode(
                {"lat": f"{lat:.6f}", "lon": f"{lng:.6f}"}
            )
            pdata = _http_get_json(purl, timeout=6.0)
            feats = pdata.get("features") or []
            if feats:
                props = feats[0].get("properties") or {}
                address = _format_photon_address(props)
                label = props.get("name") or (address.split(",")[0].strip() if address else None)
        except Exception:
            pass

    if not address:
        error = "Address lookup unavailable right now; coordinates preserved."
        label = f"Selected Pin ({lat:.4f}, {lng:.4f})"
        address = f"Coordinates: {lat:.6f}, {lng:.6f}"

    result = {
        "latitude": round(lat, 6),
        "longitude": round(lng, 6),
        "label": label,
        "address": address,
        "error": error,
    }
    if not error:
        _cache_set(cache_key, result)
    return result


def _classify_overpass_poi(tags: Dict[str, Any]) -> Tuple[str, str]:
    amenity = (tags.get("amenity") or "").lower()
    railway = (tags.get("railway") or "").lower()
    highway = (tags.get("highway") or "").lower()
    shop = (tags.get("shop") or "").lower()
    leisure = (tags.get("leisure") or "").lower()
    aeroway = (tags.get("aeroway") or "").lower()

    if amenity in ("college", "university"):
        return "college", "College / University"
    if amenity == "school":
        return "school", "School"
    if railway in ("station", "halt"):
        return "railway", "Railway Station"
    if amenity == "bus_station" or highway == "bus_stop":
        return "bus", "Bus Station / Stop"
    if amenity in ("hospital", "clinic"):
        return "hospital", "Hospital / Clinic"
    if aeroway == "aerodrome":
        return "public", "Airport"
    if shop == "mall":
        return "public", "Shopping Mall"
    if leisure == "park":
        return "public", "Park"
    if amenity == "library":
        return "public", "Library"
    return "public", "Public Place"


def fetch_nearby_places(lat: float, lng: float, radius_m: int = 1500) -> Dict[str, Any]:
    """Query OpenStreetMap Overpass API for nearby colleges, transit stations, hospitals, and public places."""
    radius = max(250, min(5000, int(radius_m)))
    cache_key = f"nearby:{round(lat, 3)}:{round(lng, 3)}:{radius}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    overpass_ql = (
        f"[out:json][timeout:10];("
        f'node(around:{radius},{lat:.6f},{lng:.6f})[amenity~"^(college|university|school|bus_station|hospital|clinic|library|marketplace)$"];'
        f'way(around:{radius},{lat:.6f},{lng:.6f})[amenity~"^(college|university|school|bus_station|hospital|clinic|library|marketplace)$"];'
        f'node(around:{radius},{lat:.6f},{lng:.6f})[railway~"^(station|halt)$"];'
        f'node(around:{radius},{lat:.6f},{lng:.6f})[highway="bus_stop"];'
        f'way(around:{radius},{lat:.6f},{lng:.6f})[shop="mall"];'
        f'way(around:{radius},{lat:.6f},{lng:.6f})[leisure="park"];'
        f'node(around:{radius},{lat:.6f},{lng:.6f})[aeroway="aerodrome"];'
        f");out center 40;"
    )

    endpoints = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
    ]
    raw = None
    for ep in endpoints:
        try:
            raw = _http_post_json(ep, {"data": overpass_ql}, timeout=7.0)
            if raw and "elements" in raw:
                break
        except Exception:
            continue

    places: List[Dict[str, Any]] = []
    seen = set()

    if raw and "elements" in raw:
        for elem in raw.get("elements", []):
            tags = elem.get("tags") or {}
            name = (tags.get("name") or tags.get("name:en") or "").strip()
            if not name:
                continue
            p_lat = elem.get("lat") if elem.get("lat") is not None else (elem.get("center") or {}).get("lat")
            p_lng = elem.get("lon") if elem.get("lon") is not None else (elem.get("center") or {}).get("lon")
            if p_lat is None or p_lng is None:
                continue
            p_lat = round(float(p_lat), 6)
            p_lng = round(float(p_lng), 6)
            dedup_key = (name.lower(), round(p_lat, 4), round(p_lng, 4))
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            cat_key, cat_label = _classify_overpass_poi(tags)
            addr_parts = [
                tags.get("addr:street"),
                tags.get("addr:suburb") or tags.get("addr:city"),
                tags.get("addr:state"),
            ]
            addr_str = ", ".join(p for p in addr_parts if p) or cat_label
            dist_m = int(round(haversine_meters(lat, lng, p_lat, p_lng)))
            places.append(
                {
                    "id": f"{elem.get('type', 'node')}-{elem.get('id')}",
                    "name": name,
                    "category": cat_key,
                    "category_label": cat_label,
                    "address": addr_str,
                    "lat": p_lat,
                    "lng": p_lng,
                    "distance_m": dist_m,
                }
            )

    # Fallback when Overpass endpoints are rate-limited / 502: use Nominatim bounded viewbox POI queries
    if not places:
        r_km = max(radius / 1000.0, 2.0)
        dlat = r_km / 111.0
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        dlng = r_km / (111.0 * cos_lat)
        viewbox = f"{lng - dlng:.6f},{lat + dlat:.6f},{lng + dlng:.6f},{lat - dlat:.6f}"
        poi_queries = [
            ("college", "college", "College / University"),
            ("school", "school", "School"),
            ("railway station", "railway", "Railway Station"),
            ("bus station", "bus", "Bus Station / Stop"),
            ("hospital", "hospital", "Hospital / Clinic"),
            ("park", "public", "Public Place"),
        ]
        had_success = False
        for kw, cat_key, cat_label in poi_queries:
            try:
                _throttle_nominatim()
                url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
                    {
                        "format": "json",
                        "addressdetails": "1",
                        "bounded": "1",
                        "viewbox": viewbox,
                        "limit": "4",
                        "q": kw,
                    }
                )
                rows = _http_get_json(url, timeout=5.0)
                had_success = True
                for row in rows:
                    p_lat = round(float(row["lat"]), 6)
                    p_lng = round(float(row["lon"]), 6)
                    dist_m = int(round(haversine_meters(lat, lng, p_lat, p_lng)))
                    if dist_m > max(radius, 3500):
                        continue
                    name = (row.get("name") or row.get("display_name", "").split(",")[0]).strip()
                    if not name:
                        continue
                    dedup_key = (name.lower(), round(p_lat, 4), round(p_lng, 4))
                    if dedup_key in seen:
                        continue
                    seen.add(dedup_key)
                    places.append(
                        {
                            "id": f"nom-{row.get('osm_id', len(places))}",
                            "name": name,
                            "category": cat_key,
                            "category_label": cat_label,
                            "address": row.get("display_name", cat_label),
                            "lat": p_lat,
                            "lng": p_lng,
                            "distance_m": dist_m,
                        }
                    )
            except Exception:
                continue
        if not had_success and not places:
            return {
                "places": [],
                "radius_m": radius,
                "error": "Nearby places service temporarily unavailable.",
            }

    places.sort(key=lambda p: p["distance_m"])
    result = {"places": places[:30], "radius_m": radius, "error": None}
    if places:
        _cache_set(cache_key, result)
    return result
