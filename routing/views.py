from django.core.cache import cache
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status

from .geocoding import geocode_location
from .osrm import get_route
from .models import FuelStation
from .algorithm import (
    METERS_PER_MILE,
    VEHICLE_RANGE_MILES,
    MPG,
    filter_stations_near_route,
    select_fuel_stops,
    calculate_cost,
)

MAX_QUERY_LEN = 200


def _validate_query(value: str, param: str) -> str | None:
    if not value:
        return f"'{param}' is required."
    if len(value) > MAX_QUERY_LEN:
        return f"'{param}' must be {MAX_QUERY_LEN} characters or fewer."
    if not any(c.isalpha() for c in value):
        return f"'{param}' must contain at least one letter (e.g. a city or state name)."
    return None


@api_view(['GET'])
def route_view(request):
    start_query = request.query_params.get('start', '').strip()
    finish_query = request.query_params.get('finish', '').strip()

    errors = {}
    err = _validate_query(start_query, 'start')
    if err:
        errors['start'] = err
    err = _validate_query(finish_query, 'finish')
    if err:
        errors['finish'] = err
    if errors:
        return Response({'errors': errors}, status=status.HTTP_400_BAD_REQUEST)

    if start_query.lower() == finish_query.lower():
        return Response(
            {'error': 'start and finish must be different locations.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    route_cache_key = f'route:{start_query.lower().strip()}:{finish_query.lower().strip()}'
    cached_response = cache.get(route_cache_key)
    if cached_response is not None:
        return Response(cached_response)

    if not FuelStation.objects.filter(
        geocode_status__in=[FuelStation.GEOCODE_EXACT, FuelStation.GEOCODE_CITY_FALLBACK]
    ).exists():
        return Response(
            {'error': 'Fuel station data has not been loaded. '
                      'Run: python manage.py load_fuel_data'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    try:
        start_lat, start_lng = geocode_location(start_query)
    except ValueError as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except (TimeoutError, ConnectionError) as exc:
        return Response({'error': str(exc)}, status=status.HTTP_504_GATEWAY_TIMEOUT)
    except Exception as exc:
        return Response(
            {'error': f'Geocoding error for start: {exc}'}, status=status.HTTP_502_BAD_GATEWAY
        )

    try:
        finish_lat, finish_lng = geocode_location(finish_query)
    except ValueError as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except (TimeoutError, ConnectionError) as exc:
        return Response({'error': str(exc)}, status=status.HTTP_504_GATEWAY_TIMEOUT)
    except Exception as exc:
        return Response(
            {'error': f'Geocoding error for finish: {exc}'}, status=status.HTTP_502_BAD_GATEWAY
        )

    try:
        route_data = get_route(start_lat, start_lng, finish_lat, finish_lng)
    except ValueError as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except (TimeoutError, ConnectionError) as exc:
        return Response({'error': str(exc)}, status=status.HTTP_504_GATEWAY_TIMEOUT)
    except Exception as exc:
        return Response({'error': f'Routing error: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)

    total_miles = route_data['distance_meters'] / METERS_PER_MILE
    coordinates = route_data['coordinates']

    candidates = filter_stations_near_route(coordinates)

    try:
        stops = select_fuel_stops(candidates, total_miles)
    except ValueError as exc:
        return Response({'error': str(exc)}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

    cost_info = calculate_cost(stops, total_miles)

    fuel_stops_out = [
        {
            'name': item['station'].name,
            'address': item['station'].address,
            'city': item['station'].city,
            'state': item['station'].state,
            'price_per_gallon': float(item['station'].price),
            'distance_from_start_miles': round(item['distance_from_start_miles'], 2),
            'lat': item['station'].latitude,
            'lng': item['station'].longitude,
        }
        for item in stops
    ]

    response_data = {
        'start': {'query': start_query, 'lat': start_lat, 'lng': start_lng},
        'finish': {'query': finish_query, 'lat': finish_lat, 'lng': finish_lng},
        'route': {
            'total_distance_miles': round(total_miles, 2),
            'polyline': route_data['polyline'],
            'coordinates': coordinates,
        },
        'fuel_stops': fuel_stops_out,
        'fuel_summary': {
            'vehicle_range_miles': VEHICLE_RANGE_MILES,
            'miles_per_gallon': MPG,
            'total_gallons': cost_info['total_gallons'],
            'total_cost_usd': float(cost_info['total_cost_usd']),
        },
    }
    cache.set(route_cache_key, response_data)
    return Response(response_data)
