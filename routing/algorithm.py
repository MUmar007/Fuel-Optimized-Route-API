import math
from decimal import Decimal
import numpy as np

from routing.models import FuelStation

METERS_PER_MILE = 1609.344
VEHICLE_RANGE_MILES = 500
MPG = 10
CORRIDOR_MILES = 5
BBOX_PAD_DEGREES = 0.1


def _haversine_miles(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    R = 3958.8
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2)
    return R * 2 * math.asin(math.sqrt(a))


def filter_stations_near_route(
    coordinates: list[list[float]],
    threshold_miles: float = CORRIDOR_MILES,
) -> list[dict]:
    if len(coordinates) < 2:
        return []

    # Downsample to at most 1500 points — one every ~2 miles for a cross-country
    # route. Accurate enough for a 5-mile corridor; avoids iterating 34k segments.
    step = max(1, len(coordinates) // 1500)
    sampled = coordinates[::step]
    if sampled[-1] != coordinates[-1]:
        sampled = sampled + [coordinates[-1]]

    coords = np.array(sampled, dtype=np.float64)  # (N, 2)
    lats, lngs = coords[:, 0], coords[:, 1]

    bbox_qs = FuelStation.objects.filter(
        geocode_status__in=[FuelStation.GEOCODE_EXACT, FuelStation.GEOCODE_CITY_FALLBACK],
        latitude__gte=lats.min() - BBOX_PAD_DEGREES,
        latitude__lte=lats.max() + BBOX_PAD_DEGREES,
        longitude__gte=lngs.min() - BBOX_PAD_DEGREES,
        longitude__lte=lngs.max() + BBOX_PAD_DEGREES,
    ).only(
        'id', 'truckstop_id', 'name', 'address', 'city', 'state', 'price', 'latitude', 'longitude'
    )

    bbox_stations = list(bbox_qs)
    if not bbox_stations:
        return []

    # Cumulative route distances at each sampled point
    cumulative = np.zeros(len(sampled))
    for i in range(1, len(sampled)):
        cumulative[i] = cumulative[i - 1] + _haversine_miles(
            sampled[i - 1][0], sampled[i - 1][1],
            sampled[i][0], sampled[i][1],
        )

    # Station coords as (M,) arrays — processed all at once per segment
    slats = np.array([s.latitude for s in bbox_stations], dtype=np.float64)
    slngs = np.array([s.longitude for s in bbox_stations], dtype=np.float64)

    min_dists = np.full(len(bbox_stations), np.inf)
    best_proj = np.zeros(len(bbox_stations))

    for i in range(1, len(sampled)):
        alat, alng = sampled[i - 1]
        blat, blng = sampled[i]
        mid_lat = math.radians((alat + blat) / 2)
        lng_scale = 69.0 * math.cos(mid_lat)

        # Project all M stations onto this segment simultaneously
        px = (slngs - alng) * lng_scale
        py = (slats - alat) * 69.0
        bx = (blng - alng) * lng_scale
        by = (blat - alat) * 69.0

        seg_len_sq = bx * bx + by * by
        if seg_len_sq == 0:
            dists = np.sqrt(px * px + py * py)
            t = np.zeros(len(bbox_stations))
        else:
            t = np.clip((px * bx + py * by) / seg_len_sq, 0.0, 1.0)
            dists = np.sqrt((px - t * bx) ** 2 + (py - t * by) ** 2)

        improved = dists < min_dists
        min_dists = np.where(improved, dists, min_dists)
        seg_len = cumulative[i] - cumulative[i - 1]
        best_proj = np.where(improved, cumulative[i - 1] + t * seg_len, best_proj)

    mask = min_dists <= threshold_miles
    candidates = [
        {'station': bbox_stations[j], 'distance_from_start_miles': float(best_proj[j])}
        for j in np.where(mask)[0]
    ]
    candidates.sort(key=lambda x: x['distance_from_start_miles'])
    return candidates


def select_fuel_stops(
    candidates: list[dict],
    total_miles: float,
    vehicle_range: float = VEHICLE_RANGE_MILES,
) -> list[dict]:
    if total_miles <= 0:
        raise ValueError('Route distance must be greater than zero.')

    if total_miles <= vehicle_range:
        return []

    position = 0.0
    stops = []

    while True:
        if total_miles - position <= vehicle_range:
            break

        window = [
            c for c in candidates
            if position < c['distance_from_start_miles'] <= position + vehicle_range
        ]

        if not window:
            raise ValueError(
                f'No fuel station reachable within {vehicle_range} miles '
                f'of mile marker {position:.0f}. '
                'The route cannot be completed with the available station data.'
            )

        chosen = min(window, key=lambda c: c['station'].price)
        stops.append(chosen)
        position = chosen['distance_from_start_miles']

    return stops


def calculate_cost(stops: list[dict], total_miles: float, mpg: float = MPG) -> dict:
    # Buy fuel at each stop to cover the leg to the next waypoint (or finish)
    waypoints = [0.0] + [s['distance_from_start_miles'] for s in stops] + [total_miles]
    total_cost = Decimal('0')
    stop_costs = []

    for i, stop in enumerate(stops):
        leg_miles = waypoints[i + 2] - waypoints[i + 1]
        gallons = leg_miles / mpg
        cost = Decimal(str(round(gallons, 6))) * stop['station'].price
        total_cost += cost
        stop_costs.append({'gallons': round(gallons, 4), 'cost': round(cost, 2)})

    return {
        'total_gallons': round(total_miles / mpg, 4),
        'total_cost_usd': round(total_cost, 2),
        'stop_costs': stop_costs,
    }
