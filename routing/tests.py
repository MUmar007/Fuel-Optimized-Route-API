from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase

from routing.algorithm import (
    _haversine_miles,
    calculate_cost,
    filter_stations_near_route,
    select_fuel_stops,
)
from routing.models import FuelStation


def _make_candidate(distance, price):
    station = MagicMock()
    station.price = Decimal(str(price))
    return {'station': station, 'distance_from_start_miles': distance}


def _make_station(**kwargs):
    defaults = dict(
        address='', city='Testville', state='OH',
        price=Decimal('3.00'),
        geocode_status=FuelStation.GEOCODE_EXACT,
    )
    defaults.update(kwargs)
    return FuelStation.objects.create(**defaults)


class HaversineTest(SimpleTestCase):
    def test_same_point_is_zero(self):
        self.assertAlmostEqual(_haversine_miles(40.0, -74.0, 40.0, -74.0), 0.0)

    def test_nyc_to_boston(self):
        # ~190 miles great-circle
        dist = _haversine_miles(40.7128, -74.0060, 42.3601, -71.0589)
        self.assertAlmostEqual(dist, 190, delta=5)

    def test_symmetrical(self):
        a = _haversine_miles(34.05, -118.24, 40.71, -74.0)
        b = _haversine_miles(40.71, -74.0, 34.05, -118.24)
        self.assertAlmostEqual(a, b, places=6)


class SelectFuelStopsTest(SimpleTestCase):
    def test_short_route_needs_no_stops(self):
        stops = select_fuel_stops([_make_candidate(200, 3.0)], total_miles=400)
        self.assertEqual(stops, [])

    def test_exactly_at_range_needs_no_stops(self):
        stops = select_fuel_stops([_make_candidate(400, 3.0)], total_miles=500)
        self.assertEqual(stops, [])

    def test_picks_cheapest_in_window(self):
        candidates = [
            _make_candidate(200, 3.50),
            _make_candidate(300, 2.99),
            _make_candidate(400, 3.20),
        ]
        stops = select_fuel_stops(candidates, total_miles=800)
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]['station'].price, Decimal('2.99'))

    def test_multiple_stops_for_long_route(self):
        candidates = [
            _make_candidate(400, 3.00),
            _make_candidate(850, 3.10),
        ]
        stops = select_fuel_stops(candidates, total_miles=1100)
        self.assertEqual(len(stops), 2)

    def test_no_reachable_station_raises(self):
        # Only station is at mile 600 — beyond first 500-mile window
        with self.assertRaises(ValueError):
            select_fuel_stops([_make_candidate(600, 3.0)], total_miles=1000)

    def test_empty_candidates_on_long_route_raises(self):
        with self.assertRaises(ValueError):
            select_fuel_stops([], total_miles=1000)

    def test_zero_distance_raises(self):
        with self.assertRaises(ValueError):
            select_fuel_stops([], total_miles=0)

    def test_station_at_start_is_skipped(self):
        # Station at mile 0 is not strictly after current position
        candidates = [
            _make_candidate(0, 2.50),
            _make_candidate(400, 3.00),
        ]
        stops = select_fuel_stops(candidates, total_miles=800)
        self.assertEqual(stops[0]['distance_from_start_miles'], 400)


class CalculateCostTest(SimpleTestCase):
    def test_no_stops_zero_cost(self):
        result = calculate_cost([], total_miles=200)
        self.assertEqual(result['total_gallons'], 20.0)
        self.assertEqual(result['total_cost_usd'], Decimal('0'))
        self.assertEqual(result['stop_costs'], [])

    def test_single_stop_cost(self):
        # Stop at mile 300, finish at mile 800 → leg = 500 miles → 50 gal × $3.00 = $150
        stops = [_make_candidate(300, 3.00)]
        result = calculate_cost(stops, total_miles=800)
        self.assertEqual(result['stop_costs'][0]['gallons'], 50.0)
        self.assertEqual(result['stop_costs'][0]['cost'], Decimal('150.00'))

    def test_total_gallons_is_total_miles_over_mpg(self):
        stops = [_make_candidate(400, 3.00)]
        result = calculate_cost(stops, total_miles=1000)
        self.assertEqual(result['total_gallons'], 100.0)

    def test_two_stops_costs_sum(self):
        # Stop at 400 (leg: 400→700 = 300mi = 30gal) and 700 (leg: 700→1000 = 300mi = 30gal)
        stops = [_make_candidate(400, 3.00), _make_candidate(700, 4.00)]
        result = calculate_cost(stops, total_miles=1000)
        expected = Decimal('30') * Decimal('3.00') + Decimal('30') * Decimal('4.00')
        self.assertAlmostEqual(float(result['total_cost_usd']), float(expected), places=2)


class FilterStationsNearRouteTest(TestCase):
    def setUp(self):
        # Straight route along 40°N from -74° to -86°
        self.coords = [
            [40.7128, -74.0],
            [40.7128, -80.0],
            [40.7128, -86.0],
        ]
        self.near = _make_station(truckstop_id=1, name='Near', latitude=40.7128, longitude=-80.0)
        self.far = _make_station(truckstop_id=2, name='Far', latitude=41.80, longitude=-80.0)
        self.failed = _make_station(
            truckstop_id=3, name='Failed', latitude=40.7128, longitude=-82.0,
            geocode_status=FuelStation.GEOCODE_FAILED,
        )
        self.pending = _make_station(
            truckstop_id=4, name='Pending', latitude=40.7128, longitude=-83.0,
            geocode_status=FuelStation.GEOCODE_PENDING,
        )

    def test_near_station_included(self):
        names = [c['station'].name for c in filter_stations_near_route(self.coords)]
        self.assertIn('Near', names)

    def test_far_station_excluded(self):
        names = [c['station'].name for c in filter_stations_near_route(self.coords)]
        self.assertNotIn('Far', names)

    def test_failed_station_excluded(self):
        names = [c['station'].name for c in filter_stations_near_route(self.coords)]
        self.assertNotIn('Failed', names)

    def test_pending_station_excluded(self):
        names = [c['station'].name for c in filter_stations_near_route(self.coords)]
        self.assertNotIn('Pending', names)

    def test_results_sorted_by_distance_from_start(self):
        _make_station(truckstop_id=5, name='Later', latitude=40.7128, longitude=-84.0)
        candidates = filter_stations_near_route(self.coords)
        dists = [c['distance_from_start_miles'] for c in candidates]
        self.assertEqual(dists, sorted(dists))

    def test_city_fallback_included(self):
        _make_station(
            truckstop_id=6, name='Fallback', latitude=40.7128, longitude=-78.0,
            geocode_status=FuelStation.GEOCODE_CITY_FALLBACK,
        )
        names = [c['station'].name for c in filter_stations_near_route(self.coords)]
        self.assertIn('Fallback', names)

    def test_single_coordinate_returns_empty(self):
        self.assertEqual(filter_stations_near_route([[40.0, -74.0]]), [])

    def test_empty_coordinates_returns_empty(self):
        self.assertEqual(filter_stations_near_route([]), [])


class RouteViewValidationTest(TestCase):
    url = '/api/route/'

    def test_missing_both_params(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 400)
        errors = resp.json()['errors']
        self.assertIn('start', errors)
        self.assertIn('finish', errors)

    def test_missing_start(self):
        resp = self.client.get(self.url, {'finish': 'Houston, TX'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('start', resp.json()['errors'])

    def test_missing_finish(self):
        resp = self.client.get(self.url, {'start': 'New York, NY'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('finish', resp.json()['errors'])

    def test_numeric_only_start(self):
        resp = self.client.get(self.url, {'start': '12345', 'finish': 'Houston, TX'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('start', resp.json()['errors'])

    def test_numeric_only_finish(self):
        resp = self.client.get(self.url, {'start': 'New York, NY', 'finish': '99999'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('finish', resp.json()['errors'])

    def test_start_too_long(self):
        resp = self.client.get(self.url, {'start': 'a' * 201, 'finish': 'Houston, TX'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('start', resp.json()['errors'])

    def test_same_start_and_finish_case_insensitive(self):
        resp = self.client.get(self.url, {'start': 'Chicago, IL', 'finish': 'chicago, il'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('error', resp.json())

    def test_no_stations_returns_503(self):
        resp = self.client.get(self.url, {'start': 'New York, NY', 'finish': 'Los Angeles, CA'})
        self.assertEqual(resp.status_code, 503)


class RouteViewTest(TestCase):
    url = '/api/route/'

    def setUp(self):
        _make_station(truckstop_id=1, name='Seed Station', latitude=41.0, longitude=-82.0)

    @patch('routing.views.geocode_location')
    def test_geocoding_not_found_returns_400(self, mock_geo):
        mock_geo.side_effect = ValueError('Location not found: "Nowhereville".')
        resp = self.client.get(self.url, {'start': 'Nowhereville', 'finish': 'Houston, TX'})
        self.assertEqual(resp.status_code, 400)

    @patch('routing.views.geocode_location')
    def test_geocoding_timeout_returns_504(self, mock_geo):
        mock_geo.side_effect = TimeoutError('Geocoding service timed out.')
        resp = self.client.get(self.url, {'start': 'New York, NY', 'finish': 'Houston, TX'})
        self.assertEqual(resp.status_code, 504)

    @patch('routing.views.geocode_location')
    def test_geocoding_connection_error_returns_504(self, mock_geo):
        mock_geo.side_effect = ConnectionError('Could not connect.')
        resp = self.client.get(self.url, {'start': 'New York, NY', 'finish': 'Houston, TX'})
        self.assertEqual(resp.status_code, 504)

    @patch('routing.views.get_route')
    @patch('routing.views.geocode_location')
    def test_osrm_failure_returns_502(self, mock_geo, mock_route):
        mock_geo.return_value = (40.71, -74.0)
        mock_route.side_effect = Exception('OSRM unavailable')
        resp = self.client.get(self.url, {'start': 'New York, NY', 'finish': 'Houston, TX'})
        self.assertEqual(resp.status_code, 502)

    @patch('routing.views.get_route')
    @patch('routing.views.geocode_location')
    def test_osrm_timeout_returns_504(self, mock_geo, mock_route):
        mock_geo.return_value = (40.71, -74.0)
        mock_route.side_effect = TimeoutError('OSRM timed out.')
        resp = self.client.get(self.url, {'start': 'New York, NY', 'finish': 'Houston, TX'})
        self.assertEqual(resp.status_code, 504)

    @patch('routing.views.select_fuel_stops')
    @patch('routing.views.filter_stations_near_route')
    @patch('routing.views.get_route')
    @patch('routing.views.geocode_location')
    def test_no_reachable_station_returns_422(self, mock_geo, mock_route, mock_filter, mock_stops):
        mock_geo.side_effect = [(40.71, -74.0), (34.05, -118.24)]
        mock_route.return_value = {
            'distance_meters': 4506000, 'polyline': 'abc',
            'coordinates': [[40.71, -74.0], [34.05, -118.24]],
        }
        mock_filter.return_value = []
        mock_stops.side_effect = ValueError('No fuel station reachable within 500 miles.')
        resp = self.client.get(self.url, {'start': 'New York, NY', 'finish': 'Los Angeles, CA'})
        self.assertEqual(resp.status_code, 422)

    @patch('routing.views.select_fuel_stops')
    @patch('routing.views.filter_stations_near_route')
    @patch('routing.views.get_route')
    @patch('routing.views.geocode_location')
    def test_happy_path_response_structure(self, mock_geo, mock_route, mock_filter, mock_stops):
        mock_geo.side_effect = [(40.71, -74.0), (34.05, -118.24)]
        mock_route.return_value = {
            'distance_meters': 4506000, 'polyline': 'abc123',
            'coordinates': [[40.71, -74.0], [34.05, -118.24]],
        }
        mock_filter.return_value = []
        mock_stops.return_value = []

        resp = self.client.get(self.url, {'start': 'New York, NY', 'finish': 'Los Angeles, CA'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/json')

        data = resp.json()
        self.assertEqual(data['start']['query'], 'New York, NY')
        self.assertEqual(data['start']['lat'], 40.71)
        self.assertEqual(data['finish']['query'], 'Los Angeles, CA')
        self.assertIn('total_distance_miles', data['route'])
        self.assertIn('polyline', data['route'])
        self.assertIn('coordinates', data['route'])
        self.assertIsInstance(data['fuel_stops'], list)
        self.assertIn('total_cost_usd', data['fuel_summary'])
        self.assertEqual(data['fuel_summary']['vehicle_range_miles'], 500)
        self.assertEqual(data['fuel_summary']['miles_per_gallon'], 10)

    @patch('routing.views.select_fuel_stops')
    @patch('routing.views.filter_stations_near_route')
    @patch('routing.views.get_route')
    @patch('routing.views.geocode_location')
    def test_short_route_has_no_fuel_stops(self, mock_geo, mock_route, mock_filter, mock_stops):
        mock_geo.side_effect = [(42.36, -71.05), (40.71, -74.0)]
        mock_route.return_value = {
            'distance_meters': 340000, 'polyline': 'abc',
            'coordinates': [[42.36, -71.05], [40.71, -74.0]],
        }
        mock_filter.return_value = []
        mock_stops.return_value = []

        resp = self.client.get(self.url, {'start': 'Boston, MA', 'finish': 'New York, NY'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['fuel_stops'], [])
