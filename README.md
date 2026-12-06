# Hotel Booking — P12c

A modular-monolith hotel booking application with FastAPI, PostgreSQL primary/replica, Redis availability cache, a durable Redis Streams notification broker, a transactional outbox, an external-card saga, and version-vector handling for offline special-request edits.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
docker compose up -d --wait
```

P12c uses two independent Redis services: cache on host port `6379` and durable broker on `6380`. PostgreSQL primary, read replica and payments database use host ports `5432`, `5433` and `5434` by default. See [P12c setup](docs/p12c-setup.md) for existing-volume migrations and manual exercises.

## Run checks

```bash
python -m unittest -v
lint-imports
python main.py demo
python main.py race
```

The Python suite contains 45 tests. The three import-linter contracts are configured in `pyproject.toml`.

## Run the API

```bash
python main.py
```

- API: http://localhost:5080
- OpenAPI contract: http://localhost:5080/openapi.yaml
- Counters: http://localhost:5080/stats

## P12c architecture decisions

- **Room safety:** `Pending` and `Confirmed` reservations both participate in the PostgreSQL exclusion constraint.
- **External deposit:** a saga performs Pending hold → idempotent card charge → Confirmed. Compensation is a refund, not a database rollback. Stable IDs are `c-R<n>` and `r-R<n>`.
- **Notifications:** reservation and outbox row commit together. A relay publishes to Redis Streams; the consumer deduplicates by reservation note ID.
- **Offline edits:** version vectors distinguish same, older, newer and concurrent edits. Concurrent edits are preserved in `clashes`.
- **Cancellation:** remains one hotel-database status change and does not refund the deposit, as decided in P12b.

See [ADR-008](docs/adr-008-outbox-saga-version-vectors.md), [outbox trace](docs/outbox-trace.md), [saga trace](docs/saga-trace.md), and [clash report](docs/clash-report.md).

P12b's two-phase-commit decision is retained as history in [ADR-007](docs/adr-007-two-phase-commit.md), now superseded by ADR-008.

## Cache policy

- Redis cache-aside is used only for `GET /rooms/availability`.
- Cache entries use versioned keys and a 30-second TTL.
- Successful bookings and cancellations invalidate the cache after the database commit.
- Booking decisions never trust the cache; PostgreSQL remains the source of truth.

To stop containers while preserving data, use `docker compose down`, not `docker compose down -v`.
