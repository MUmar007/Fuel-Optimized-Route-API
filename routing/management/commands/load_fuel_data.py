import csv
import time
from decimal import Decimal
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from routing.models import FuelStation

CSV_PATH = settings.BASE_DIR / 'fuel-prices-for-be-assessment.csv'
GEOAPIFY_BATCH_URL = 'https://api.geoapify.com/v1/batch/geocode/search'
POLL_INTERVAL = 5    # seconds between job status polls
POLL_TIMEOUT = 1800  # give up after 30 minutes
BATCH_SIZE = 1000    # Geoapify batch API limit per request


class Command(BaseCommand):
    help = (
        'Load fuel stations from CSV and geocode them via Geoapify batch API. '
        'Unique city/state pairs are sent in one batch job (~1,947 credits, '
        'within the 3,000/day free tier). Get a free key at https://myprojects.geoapify.com'
    )

    def add_arguments(self, parser):
        parser.add_argument('--csv', default=str(CSV_PATH), help='Path to the fuel prices CSV.')
        parser.add_argument(
            '--reset', action='store_true', help='Delete all stations before loading.'
        )

    def handle(self, *args, **options):
        api_key = getattr(settings, 'GEOAPIFY_API_KEY', '')
        if not api_key:
            raise CommandError(
                'GEOAPIFY_API_KEY is not set. '
                'Get a free key at https://myprojects.geoapify.com and add it to your .env file.'
            )

        csv_path = Path(options['csv'])
        if not csv_path.exists():
            raise CommandError(f'CSV not found: {csv_path}')

        if options['reset']:
            deleted, _ = FuelStation.objects.all().delete()
            self.stdout.write(f'Deleted {deleted} existing stations.')

        self._load_csv(csv_path)

        pending_qs = FuelStation.objects.filter(geocode_status=FuelStation.GEOCODE_PENDING)
        total_pending = pending_qs.count()
        self.stdout.write(f'Stations to geocode: {total_pending}')
        if total_pending == 0:
            self.stdout.write('Nothing to geocode. Done.')
            self._print_summary()
            return

        self._geoapify_batch_pass(pending_qs, api_key, options['verbosity'])

        self.stdout.write(self.style.SUCCESS('Geocoding complete.'))
        self._print_summary()

    def _load_csv(self, csv_path: Path):
        self.stdout.write('Reading CSV …')
        best: dict[int, dict] = {}
        with open(csv_path, newline='', encoding='utf-8') as fh:
            for row in csv.DictReader(fh):
                tid = int(row['OPIS Truckstop ID'])
                price = Decimal(row['Retail Price'])
                if tid not in best or price < best[tid]['price']:
                    best[tid] = {
                        'truckstop_id': tid,
                        'name': row['Truckstop Name'].strip(),
                        'address': row['Address'].strip(),
                        'city': row['City'].strip(),
                        'state': row['State'].strip(),
                        'price': price,
                    }
        self.stdout.write(f'Unique stations after dedupe: {len(best)}')

        created = 0
        for data in best.values():
            obj, is_new = FuelStation.objects.get_or_create(
                truckstop_id=data['truckstop_id'],
                defaults={**data, 'geocode_status': FuelStation.GEOCODE_PENDING},
            )
            if is_new:
                created += 1
            elif data['price'] < obj.price:
                obj.price = data['price']
                obj.save(update_fields=['price'])
        self.stdout.write(f'New stations inserted: {created}')

    def _geoapify_batch_pass(self, pending_qs, api_key: str, verbosity: int):
        unique_cities = list(pending_qs.values_list('city', 'state').distinct())
        total = len(unique_cities)
        estimated_credits = total * 0.5 + 2
        self.stdout.write(
            f'Sending {total} unique city/state pairs to Geoapify '
            f'(~{estimated_credits:.0f} of 3,000 free daily credits) …'
        )

        inputs = [f"{city}, {state}, USA" for city, state in unique_cities]
        chunks = [inputs[i:i + BATCH_SIZE] for i in range(0, len(inputs), BATCH_SIZE)]
        city_chunks = [
            unique_cities[i:i + BATCH_SIZE] for i in range(0, len(unique_cities), BATCH_SIZE)
        ]
        num_chunks = len(chunks)
        self.stdout.write(f'Splitting into {num_chunks} batch job(s) of up to {BATCH_SIZE} each …')

        city_coords: dict = {}
        for idx, (chunk, city_chunk) in enumerate(zip(chunks, city_chunks), 1):
            self.stdout.write(f'  Submitting job {idx}/{num_chunks} ({len(chunk)} cities) …')
            job_url = self._submit_job(chunk, api_key)
            if not job_url:
                raise CommandError(
                    f'Geoapify job {idx} submission failed. Check your API key and try again.'
                )

            raw_results = self._poll_job(job_url, verbosity)
            if raw_results is None:
                raise CommandError(f'Geoapify job {idx} timed out. Try running the command again.')

            city_coords.update(self._parse_results(raw_results, city_chunk))

        stations = list(pending_qs)
        to_update = []
        for s in stations:
            coords = city_coords.get((s.city, s.state))
            if coords:
                s.latitude, s.longitude = coords
                s.geocode_status = FuelStation.GEOCODE_EXACT
            else:
                s.geocode_status = FuelStation.GEOCODE_FAILED
            to_update.append(s)

        FuelStation.objects.bulk_update(to_update, ['latitude', 'longitude', 'geocode_status'])

        matched = sum(1 for s in to_update if s.geocode_status == FuelStation.GEOCODE_EXACT)
        failed_count = len(stations) - matched
        self.stdout.write(f'Done — matched: {matched}/{len(stations)}, failed: {failed_count}')

    def _submit_job(self, inputs: list, api_key: str) -> str | None:
        try:
            resp = requests.post(
                GEOAPIFY_BATCH_URL,
                params={'apiKey': api_key},
                json=inputs,
                timeout=30,
            )
            resp.raise_for_status()
            return resp.json().get('url')
        except Exception as exc:
            self.stderr.write(f'Geoapify submit error: {exc}')
            return None

    def _poll_job(self, job_url: str, verbosity: int) -> dict | None:
        deadline = time.monotonic() + POLL_TIMEOUT
        interval = POLL_INTERVAL

        while time.monotonic() < deadline:
            time.sleep(interval)
            try:
                resp = requests.get(job_url, timeout=30)
                resp.raise_for_status()
                data = resp.json()
            except Exception as exc:
                self.stderr.write(f'Geoapify poll error: {exc}')
                interval = min(interval * 2, 30)
                continue

            # When complete, Geoapify returns the results list directly
            if isinstance(data, list):
                if verbosity >= 1:
                    self.stdout.write('  status: completed …')
                return data

            status = data.get('status', 'pending')
            if verbosity >= 1:
                self.stdout.write(f'  status: {status} …')

            if status in ('error', 'failed'):
                self.stderr.write(f'Geoapify job failed: {data}')
                return None

            interval = min(interval * 1.5, 30)

        return None

    def _parse_results(self, results: list, unique_cities: list) -> dict[tuple, tuple]:
        coords: dict[tuple[str, str], tuple[float, float]] = {}
        for i, item in enumerate(results):
            if i >= len(unique_cities):
                break
            city, state = unique_cities[i]
            if isinstance(item, list):
                item = item[0] if item else {}
            lat = item.get('lat')
            lon = item.get('lon')
            if lat is not None and lon is not None:
                coords[(city, state)] = (float(lat), float(lon))
        return coords

    def _print_summary(self):
        total = FuelStation.objects.count()
        exact = FuelStation.objects.filter(geocode_status=FuelStation.GEOCODE_EXACT).count()
        fallback = FuelStation.objects.filter(
            geocode_status=FuelStation.GEOCODE_CITY_FALLBACK
        ).count()
        failed = FuelStation.objects.filter(geocode_status=FuelStation.GEOCODE_FAILED).count()
        pending = FuelStation.objects.filter(geocode_status=FuelStation.GEOCODE_PENDING).count()
        success_rate = (exact + fallback) / total * 100 if total else 0
        self.stdout.write('--- Summary ---')
        self.stdout.write(f'  Total stations : {total}')
        self.stdout.write(f'  Exact geocode  : {exact}')
        self.stdout.write(f'  City fallback  : {fallback}')
        self.stdout.write(f'  Failed         : {failed}')
        self.stdout.write(f'  Pending        : {pending}')
        self.stdout.write(f'  Success rate   : {success_rate:.1f}%')
