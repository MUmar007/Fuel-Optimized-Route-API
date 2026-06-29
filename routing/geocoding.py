import requests
from django.conf import settings
from django.core.cache import cache

GEOAPIFY_SEARCH_URL = 'https://api.geoapify.com/v1/geocode/search'
CACHE_TIMEOUT = 86400 * 7


def geocode_location(query: str) -> tuple[float, float]:
    cache_key = f'geocode:{query.lower().strip()}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    api_key = getattr(settings, 'GEOAPIFY_API_KEY', '')
    if not api_key:
        raise RuntimeError('GEOAPIFY_API_KEY is not set. Add it to your .env file.')

    try:
        resp = requests.get(
            GEOAPIFY_SEARCH_URL,
            params={
                'text': query, 'format': 'json', 'limit': 1,
                'filter': 'countrycode:us', 'apiKey': api_key,
            },
            timeout=10,
        )
        resp.raise_for_status()
    except requests.Timeout:
        raise TimeoutError(f'Geocoding service timed out for "{query}". Try again shortly.')
    except requests.ConnectionError:
        raise ConnectionError(
            'Could not connect to geocoding service. Check your network or try again later.'
        )

    results = resp.json().get('results', [])
    if not results:
        raise ValueError(
            f'Location not found: "{query}". Try a more specific US address, city, or state.'
        )

    coords = (float(results[0]['lat']), float(results[0]['lon']))
    cache.set(cache_key, coords, CACHE_TIMEOUT)
    return coords
