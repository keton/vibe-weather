"""Geographic helpers: ring sampling around a center point."""

from __future__ import annotations

import math

EARTH_R_KM = 6371.0088


def destination_point(lat: float, lon: float, bearing_deg: float, dist_km: float) -> tuple[float, float]:
    """Point at `dist_km` from (lat, lon) along `bearing_deg` (0 = N, clockwise)."""
    brng = math.radians(bearing_deg)
    d = dist_km / EARTH_R_KM
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    lat2 = math.asin(math.sin(lat1) * math.cos(d) + math.cos(lat1) * math.sin(d) * math.cos(brng))
    lon2 = lon1 + math.atan2(
        math.sin(brng) * math.sin(d) * math.cos(lat1),
        math.cos(d) - math.sin(lat1) * math.sin(lat2),
    )
    return math.degrees(lat2), math.degrees(lon2)


def sample_points(lat: float, lon: float, radius_km: float, n_ring: int) -> list[tuple[float, float]]:
    """Center point first, then `n_ring` points evenly spaced on the radius circle."""
    pts = [(lat, lon)]
    for i in range(n_ring):
        pts.append(destination_point(lat, lon, i * 360.0 / n_ring, radius_km))
    return pts
