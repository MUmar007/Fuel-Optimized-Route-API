import math
from decimal import Decimal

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
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    return R * 2 * math.asin(math.sqrt(a))


def _point_to_segment_distance_miles(
    plat: float, plng: float,
    alat: float, alng: float,
    blat: float, blng: float,
) -> float:
    # Flat-earth projection at the segment's mid-latitude
    mid_lat = math.radians((alat + blat) / 2)
    lat_scale = 69.0
    lng_scale = 69.0 * math.cos(mid_lat)

    px = (plng - alng) * lng_scale
    py = (plat - alat) * lat_scale
    bx = (blng - alng) * lng_scale
    by = (blat - alat) * lat_scale

    seg_len_sq = bx * bx + by * by
    if seg_len_sq == 0:
        return math.sqrt(px * px + py * py)

    t = max(0.0, min(1.0, (px * bx + py * by) / seg_len_sq))
    return math.sqrt((px - t * bx) ** 2 + (py - t * by) ** 2)


def filter_stations_near_route(
    coordinates: list[list[float]],
    threshold_miles: float = CORRIDOR_MILES,
) -> list[dict]:
    if len(coordinates) < 2:
        return []

    lats = [c[0] for c in coordinates]
    lngs = [c[1] for c in coordinates]

    bbox_qs = FuelStation.objects.filter(
        geocode_status__in=[FuelStation.GEOCODE_EXACT, FuelStation.GEOCODE_CITY_FALLBACK],
        latitude__gte=min(lats) - BBOX_PAD_DEGREES,
        latitude__lte=max(lats) + BBOX_PAD_DEGREES,
        longitude__gte=min(lngs) - BBOX_PAD_DEGREES,
        longitude__lte=max(lngs) + BBOX_PAD_DEGREES,
    ).only('id', 'truckstop_id', 'name', 'address', 'city', 'state', 'price', 'latitude', 'longitude')

    bbox_stations = list(bbox_qs)
    if not bbox_stations:
        return []

    cumulative = [0.0]
    for i in range(1, len(coordinates)):
        d = _haversine_miles(
            coordinates[i - 1][0], coordinates[i - 1][1],
            coordinates[i][0], coordinates[i][1],
        )
        cumulative.append(cumulative[-1] + d)

    candidates = []
    for station in bbox_stations:
        slat, slng = station.latitude, station.longitude
        min_dist = float('inf')
        best_t_dist = 0.0

        for i in range(1, len(coordinates)):
            alat, alng = coordinates[i - 1]
            blat, blng = coordinates[i]
            seg_dist = _point_to_segment_distance_miles(slat, slng, alat, alng, blat, blng)
            if seg_dist < min_dist:
                min_dist = seg_dist
                seg_len = cumulative[i] - cumulative[i - 1]
                if seg_len > 0:
                    mid_lat = math.radians((alat + blat) / 2)
                    lat_scale = 69.0
                    lng_scale = 69.0 * math.cos(mid_lat)
                    bx = (blng - alng) * lng_scale
                    by = (blat - alat) * lat_scale
                    px = (slng - alng) * lng_scale
                    py = (slat - alat) * lat_scale
                    seg_len_sq = bx * bx + by * by
                    t = max(0.0, min(1.0, (px * bx + py * by) / seg_len_sq)) if seg_len_sq else 0.0
                    best_t_dist = cumulative[i - 1] + t * seg_len
                else:
                    best_t_dist = cumulative[i - 1]

        if min_dist <= threshold_miles:
            candidates.append({'station': station, 'distance_from_start_miles': best_t_dist})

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
                f'No fuel station reachable within {vehicle_range} miles of mile marker {position:.0f}. '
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
