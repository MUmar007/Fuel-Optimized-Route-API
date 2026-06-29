# Fuel-Optimized Route API

A Django 5.2 REST API that calculates the cheapest fuel stops along a driving route in the USA.

Given a start and finish location, the API returns the driving route, cost-optimal fuel stops (500-mile vehicle range, 10 MPG), and total fuel cost based on real station prices.

---

## Tech Stack

- **Python 3.13** / **Django 5.2** / **Django REST Framework**
- **PostgreSQL 16** — fuel station data
- **OSRM** — driving route and distance
- **Geoapify** — geocoding (batch offline + per-request)
- **Docker + Docker Compose** — local setup

---

## Prerequisites

- [Docker](https://docs.docker.com/get-docker/) and Docker Compose
- A free [Geoapify API key](https://myprojects.geoapify.com) (no credit card required)
- The fuel prices CSV: `fuel-prices-for-be-assessment.csv` in the project root

---

## Quick Start (Docker)

### 1. Configure environment

```bash
cp .env.example .env
```

Open `.env` and set your `GEOAPIFY_API_KEY`. All other defaults work out of the box for Docker.

### 2. Build and start

```bash
docker compose up --build
```

Wait for `Starting development server at http://0.0.0.0:8000/`.

### 3. Run migrations

```bash
docker compose exec web python manage.py migrate
```

### 4. Load fuel station data (one-time, ~10–15 minutes)

```bash
docker compose exec web python manage.py load_fuel_data
```

This reads the CSV, deduplicates stations, and geocodes ~3,400 unique city/state pairs via the Geoapify batch API. It prints a summary on completion:

```
--- Summary ---
  Total stations : 6738
  Exact geocode  : 5554
  City fallback  : 1175
  Failed         : 9
  Pending        : 0
  Success rate   : 99.9%
```

The command is **resumable** — if interrupted, re-run safely; already-geocoded stations are skipped.

---

## Local Setup (without Docker)

### Prerequisites

- Python 3.11+
- PostgreSQL 14+ running locally

### Steps

```bash
# 1. Create and activate a virtual environment
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Create the database
psql -U postgres -c "CREATE DATABASE fuel_route;"

# 4. Configure environment
cp .env.example .env
# Open .env and set POSTGRES_HOST=localhost and your local Postgres credentials

# 5. Run migrations
python manage.py migrate

# 6. Load fuel station data
python manage.py load_fuel_data

# 7. Start the dev server
python manage.py runserver
```

---

## Running Tests

```bash
# Docker
docker compose exec web python manage.py test routing --verbosity 2

# Local (venv active)
python manage.py test routing --verbosity 2
```

---

## Environment Variables

| Variable | Description | Default |
|---|---|---|
| `SECRET_KEY` | Django secret key | required |
| `DEBUG` | Debug mode | `False` |
| `ALLOWED_HOSTS` | Comma-separated allowed hosts | `` |
| `POSTGRES_DB` | Database name | `fuel_route` |
| `POSTGRES_USER` | Database user | `postgres` |
| `POSTGRES_PASSWORD` | Database password | required |
| `POSTGRES_HOST` | Database host (`db` for Docker, `localhost` for local) | `db` |
| `POSTGRES_PORT` | Database port | `5432` |
| `OSRM_BASE_URL` | OSRM routing API base URL | `https://router.project-osrm.org` |
| `GEOAPIFY_API_KEY` | Geoapify API key | required |
| `CACHE_TIMEOUT` | Geocode cache TTL in seconds | `86400` |

---

## API Reference

### `GET /api/route/`

**Query parameters**

| Parameter | Required | Description |
|---|---|---|
| `start` | Yes | Starting location (free-text US address, city, or state) |
| `finish` | Yes | Destination location (free-text US address, city, or state) |

**Example request**

```
GET /api/route/?start=New+York,+NY&finish=Los+Angeles,+CA
```

**Example response**

```json
{
  "start": { "query": "New York, NY", "lat": 40.7127281, "lng": -74.0060152 },
  "finish": { "query": "Los Angeles, CA", "lat": 34.0536909, "lng": -118.242766 },
  "route": {
    "total_distance_miles": 2798.19,
    "polyline": "<encoded polyline string>",
    "coordinates": [[40.71, -74.00], ["..."]]
  },
  "fuel_stops": [
    {
      "name": "SHEETZ #639",
      "address": "3900 MARKET ST",
      "city": "Youngstown",
      "state": "OH",
      "price_per_gallon": 3.059,
      "distance_from_start_miles": 394.4,
      "lat": 41.09,
      "lng": -80.64
    }
  ],
  "fuel_summary": {
    "vehicle_range_miles": 500,
    "miles_per_gallon": 10,
    "total_gallons": 279.82,
    "total_cost_usd": 748.75
  }
}
```

**Error responses**

| Status | Meaning |
|---|---|
| `400` | Missing, invalid, or unrecognisable `start`/`finish` |
| `422` | Route cannot be completed — no fuel station reachable within 500 miles |
| `502` | Upstream API (Geoapify or OSRM) returned an unexpected error |
| `503` | Fuel station data not loaded — run `load_fuel_data` first |
| `504` | Upstream API (Geoapify or OSRM) timed out or unreachable |

---

## Architecture

### One routing call per request

Exactly **one OSRM call** is made per request, fetching the full route geometry and distance in one shot (`overview=full&geometries=polyline`). All fuel stop selection is done locally against the pre-loaded database.

### Geocoding

- **Offline (load time):** Geoapify batch API geocodes ~3,400 unique city/state pairs in chunks of 1,000. Results are fanned out to all stations in each city via `bulk_update`.
- **Per-request:** Geoapify search geocodes `start` and `finish` with `filter=countrycode:us`. Results are cached in Django's in-memory cache (7-day TTL) — repeated queries cost zero additional API calls.

### Fuel stop algorithm

1. Decode the OSRM polyline into hundreds of lat/lng points.
2. Bounding-box DB query (indexed) → narrow to stations in the route's geographic envelope.
3. Point-to-segment perpendicular distance filter — keep only stations within 5 miles of the actual road.
4. Project each candidate onto the polyline to assign `distance_from_start_miles`.
5. **Greedy walk:** from the current position, look at all stations reachable within the next 500 miles, pick the cheapest, advance, repeat until the remaining distance ≤ 500 miles.

### Cost model

At each stop, buy exactly the fuel needed to reach the next waypoint (next stop or finish). Cost = `leg_miles / MPG × price_per_gallon`. Uses `Decimal` arithmetic to avoid floating-point drift on currency.

### Data deduplication

The CSV contains multiple rows per station (different dates/prices). Stations are collapsed to **one row per truckstop ID keeping the lowest price**.

---

## Project Structure

```
fuel_route/                   Django project package
├── settings.py               All config loaded from .env
└── urls.py                   Root URL routing

routing/                      Main application
├── models.py                 FuelStation model
├── geocoding.py              Geoapify geocoder (cached)
├── osrm.py                   OSRM routing call + polyline decode
├── algorithm.py              Corridor filter + greedy selection + cost math
├── views.py                  GET /api/route/ endpoint
└── management/
    └── commands/
        └── load_fuel_data.py Offline CSV → geocode → DB pipeline

fuel-prices-for-be-assessment.csv   Source fuel price data
.env.example                        Environment variable template
docker-compose.yml                  PostgreSQL + Django services
Dockerfile                          Python 3.13-slim image
requirements.txt                    Pinned Python dependencies
```
