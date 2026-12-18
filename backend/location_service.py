"""Lazy, bounded Amazon Location V2 adapters; no calls occur at import time."""

from functools import lru_cache

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from location import coordinates


class LocationUnavailable(Exception):
    """Location service or its response is unavailable."""


class GeocodeAmbiguous(Exception):
    """The address did not produce exactly one valid result."""


@lru_cache(maxsize=2)
def _client(service):
    return boto3.client(service, config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 2, "mode": "standard"}))


def geocode_address(address, *, store=False, client=None):
    """Return an unconfirmed Pune-biased candidate; caller must review before storing."""
    if not isinstance(address, str) or not address.strip():
        raise ValueError("Address is required")
    try:
        result = (client or _client("geo-places")).geocode(
            QueryText=address.strip(), BiasPosition=[73.8567, 18.5204],
            Filter={"IncludeCountries": ["IND"]}, MaxResults=2,
            IntendedUse="Storage" if store else "SingleUse",
        )
    except (BotoCoreError, ClientError) as exc:
        raise LocationUnavailable("Geocoding unavailable") from exc
    items = result.get("ResultItems") if isinstance(result, dict) else None
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise GeocodeAmbiguous("Address requires review")
    item = items[0]
    position = item.get("Position")
    label = item.get("Address", {}).get("Label") if isinstance(item.get("Address"), dict) else None
    country = item.get("Address", {}).get("Country", {}) if isinstance(item.get("Address"), dict) else {}
    if not isinstance(position, list) or len(position) != 2 or not isinstance(label, str) or not label.strip() or not isinstance(country, dict) or country.get("Code3") != "IND":
        raise GeocodeAmbiguous("Address requires review")
    point = coordinates({"latitude": position[1], "longitude": position[0]})
    if point is None:
        raise GeocodeAmbiguous("Address requires review")
    return {**point, "address": label, "source": "amazon-location-places-v2", "requiresReview": True}


def calculate_road_route(origin, destination, *, client=None):
    """Return validated GeoJSON and metres/seconds for a car route."""
    origin, destination = coordinates(origin), coordinates(destination)
    if origin is None or destination is None:
        raise ValueError("Invalid coordinates")
    try:
        result = (client or _client("geo-routes")).calculate_routes(
            Origin=[origin["longitude"], origin["latitude"]],
            Destination=[destination["longitude"], destination["latitude"]],
            TravelMode="Car", LegGeometryFormat="Simple",
        )
    except (BotoCoreError, ClientError) as exc:
        raise LocationUnavailable("Routing unavailable") from exc
    try:
        routes = result["Routes"]
        legs = routes[0]["Legs"]
        if not isinstance(legs, list) or not legs:
            raise ValueError
        line, distance, duration = [], 0, 0
        for leg in legs:
            geometry = leg["Geometry"]["LineString"]
            details = leg.get("VehicleLegDetails") or leg.get("FerryLegDetails")
            summary = details["Summary"]["Overview"]
            length, seconds = summary["Distance"], summary["Duration"]
            if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in (length, seconds)):
                raise ValueError
            if not isinstance(geometry, list) or len(geometry) < 2:
                raise ValueError
            points = []
            for pair in geometry:
                if not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError
                point = coordinates({"longitude": pair[0], "latitude": pair[1]})
                if point is None:
                    raise ValueError
                points.append([point["longitude"], point["latitude"]])
            if line and line[-1] != points[0]:
                raise ValueError
            line.extend(points[1:] if line else points)
            distance += length
            duration += seconds
        return {"distanceMeters": distance, "durationSeconds": duration, "geometry": {"type": "LineString", "coordinates": line}}
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise LocationUnavailable("Invalid routing response") from exc
