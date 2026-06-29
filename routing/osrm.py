import polyline as polyline_lib
import requests
from django.conf import settings


def get_route(start_lat: float, start_lng: float, finish_lat: float, finish_lng: float) -> dict:
    for name, lat, lng in [('start', start_lat, start_lng), ('finish', finish_lat, finish_lng)]:
        if not (-90 <= lat <= 90):
            raise ValueError(f'Invalid latitude for {name}: {lat}')
        if not (-180 <= lng <= 180):
            raise ValueError(f'Invalid longitude for {name}: {lng}')

    base_url = getattr(settings, 'OSRM_BASE_URL', 'https://router.project-osrm.org')
    url = f'{base_url}/route/v1/driving/{start_lng},{start_lat};{finish_lng},{finish_lat}'

    try:
        resp = requests.get(
            url,
            params={'overview': 'full', 'geometries': 'polyline', 'annotations': 'distance'},
            timeout=30,
        )
        resp.raise_for_status()
    except requests.Timeout:
        raise TimeoutError('Routing service timed out. Try again shortly.')
    except requests.ConnectionError:
        raise ConnectionError(
            'Could not connect to routing service. Check your network or try again later.'
        )

    data = resp.json()
    if data.get('code') != 'Ok' or not data.get('routes'):
        raise ValueError(
            f"Routing service returned no route: {data.get('message', 'unknown error')}"
        )

    route = data['routes'][0]
    encoded = route['geometry']

    return {
        'distance_meters': route['distance'],
        'polyline': encoded,
        'coordinates': [list(c) for c in polyline_lib.decode(encoded)],
    }
