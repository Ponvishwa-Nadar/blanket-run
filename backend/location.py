"""Optional organisation coordinates and advisory great-circle distances."""

import math
from decimal import Decimal


def coordinates(value):
    """Return JSON-safe latitude/longitude or None for incomplete or invalid data."""
    if not isinstance(value, dict):
        return None
    result = {}
    for key, limit in (("latitude", 90), ("longitude", 180)):
        number = value.get(key)
        if isinstance(number, bool) or not isinstance(number, (int, float, Decimal)):
            return None
        try:
            number = float(number)
        except (ValueError, OverflowError):
            return None
        if not math.isfinite(number) or abs(number) > limit:
            return None
        result[key] = number
    return result


def haversine_km(first, second):
    first, second = coordinates(first), coordinates(second)
    if first is None or second is None:
        return None
    lat1, lat2 = map(math.radians, (first["latitude"], second["latitude"]))
    dlat = lat2 - lat1
    dlon = math.radians(second["longitude"] - first["longitude"])
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1.0, a)))


def advisory_km(first, second):
    distance = haversine_km(first, second)
    return round(distance, 2) if distance is not None else None
