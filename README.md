# Hotel Booking · P08

Modular-monolith hotel booking application with a FastAPI adapter, PostgreSQL persistence and Redis availability caching.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
docker compose up -d
docker compose exec cache redis-cli ping
```

Redis should answer `PONG`. PostgreSQL and Redis are both started by Compose.

## Run checks and demonstrations

```bash
python -m unittest -v
lint-imports
python main.py --demo
python main.py --race
```

The race demonstration intentionally still shows the P03 double-booking problem; P09 addresses it.

## Run the API

```bash
python main.py
```

API: http://localhost:5080  
OpenAPI contract: http://localhost:5080/openapi.yaml  
Counters: http://localhost:5080/stats

## Measure availability search

Run the API in one terminal. In a second terminal:

```bash
docker compose exec cache redis-cli FLUSHALL
python tools/measure.py
python tools/measure.py 2026-12-31 2027-01-02
docker compose exec cache redis-cli KEYS "availability:*"
```

Record the real average, p95 and total duration in `docs/cache-experiment.md`.

## Cache policy

- Redis cache-aside is used only for `GET /rooms/availability`.
- Cache entries have a 30-second TTL and versioned keys.
- Successful bookings and cancellations increment `availability:version` after the PostgreSQL Unit of Work commits.
- Booking and cancellation never read the cache. PostgreSQL remains the source of truth.
- This P08 implementation intentionally has no Redis-down fallback.

To stop containers while preserving PostgreSQL data, use `docker compose down` (not `docker compose down -v`).


## P12: PostgreSQL read replica

P12 adds a streaming read replica, lag measurements, `GET /reservations/{reservation_id}`, replica fallback, and a five-second read-your-writes cookie. Writes remain on the primary. See `docs/replica-lag.md` and `docs/adr-006-read-replica.md`.

## P12b: two databases and two-phase commit

P12b adds a PostgreSQL `payments` service on host port `5434`. A booking charges a deposit of
120 EUR per night. The hotel reservation and payment are prepared in separate databases, a durable
`commit`/`abort` decision is written to the hotel `decisions` table, and then both prepared
transactions are completed.

On an existing P12 checkout, keep the existing Docker volumes. Do **not** use `docker compose down -v`.
The compose change restarts the hotel primary and replica with `max_prepared_transactions=10` while
retaining their volumes; it creates a new payments volume and initializes the account seed data.

```bash
docker compose up -d --wait
docker compose ps
python -m unittest -v
python main.py
```

The app creates the `decisions` table safely on startup, including for an existing P12 hotel volume.
For the 2PC crash exercise, start with `HOTEL_CRASH_BETWEEN_PHASES=1 python main.py`; after recovery,
start normally with `python main.py`. See `docs/two-databases.md`, `docs/two-phase-cost.md`, and
`docs/adr-007-two-phase-commit.md`.
