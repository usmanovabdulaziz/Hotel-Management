# P08 · Cache experiment

## Measurement setup

- Endpoint: `GET /rooms/availability`
- Requests per run: 1,000 sequential requests
- Metrics: average latency, p95 latency, total duration and counter differences from `GET /stats`
- Cache: Redis 8, TTL 30 seconds
- Database: PostgreSQL 16
- Catalog: 2 rooms (R7 and R8)

## No cache (Step 1)

The no-cache baseline measurement was not preserved in the available benchmark results.

| Run | Searches | Database queries | Cache hits | Cache misses | Average (ms) | p95 (ms) | Total (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| No cache | 1,000 | 2,000 | 0 | 0 | Not recorded | Not recorded | Not recorded |

With the two-room catalog, each uncached search checks both rooms in PostgreSQL. Therefore, 1,000 uncached searches result in 2,000 counted database queries.

## With cache (Step 4)

Redis was cleared before the measurement:

```bash
sudo docker compose exec cache redis-cli FLUSHALL
python tools/measure.py
```

Measured for 12–14 November 2026:

| Run | Searches | Database queries | Cache hits | Cache misses | Average (ms) | p95 (ms) | Total (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| With cache | 1,000 | 2 | 999 | 1 | 0.686 | 1.223 | 0.687 |

The first request missed the cache and queried PostgreSQL for both rooms. The remaining 999 requests were served from Redis.

This reduced counted database queries from 2,000 to 2 for this workload, a 99.9% reduction.

## New Year search measurement

A second 1,000-request measurement was performed for 31 December 2026 to 2 January 2027:

```bash
python tools/measure.py 2026-12-31 2027-01-02
```

| Run | Searches | Database queries | Cache hits | Cache misses | Average (ms) | p95 (ms) | Total (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| New Year | 1,000 | 2 | 999 | 1 | 0.670 | 1.308 | 0.670 |

The Redis keys were checked with:

```bash
sudo docker compose exec cache redis-cli KEYS "availability:*"
```

Observed keys:

```text
availability:v0:2026-11-12:2026-11-14
availability:v0:2026-12-31:2027-01-02
```

Each date range has its own versioned cache key.

## Stale result (Step 5)

Before cache invalidation was implemented, the following scenario demonstrated why TTL alone is not enough:

1. Search 12–14 November and cache R7 and R8.
2. Maya books R7.
3. Search the same dates again before the 30-second TTL expires. The old cached response can still include R7.
4. Omar tries to book R7 for overlapping dates.
5. The booking service checks PostgreSQL and rejects the booking with `409 Unavailable`.

The stale availability response is a presentation problem; it does not authorize an invalid booking. PostgreSQL remains the source of truth for booking decisions.

## After invalidation (Step 6)

After a successful booking or cancellation, the API increments `availability:version` only after the Unit of Work has committed.

The next search uses a different versioned cache key and retrieves fresh availability from PostgreSQL.

| Action | Expected result |
|---|---|
| Search 12–14 November | R7 and R8 |
| Maya books R7 | `201 Created`; cache version increments |
| Search 12–14 November | R8 only |
| Cancel Maya's reservation | `204 No Content`; cache version increments |
| Search 12–14 November | R7 and R8 |

The API tests verify cache reuse and freshness after a booking and cancellation.

## Hot key and the next bottleneck (Step 7)

Many guests searching for the same stay use the same versioned cache key:

```text
availability:v{version}:2026-12-31:2027-01-02
```

The first search fills the key. Subsequent searches are cache hits until the key expires or a successful booking/cancellation increments the version.

When a booking changes the version, the next search misses once and fills a new key. The old key remains in Redis until its 30-second TTL expires.

Availability searches now mostly use Redis instead of querying PostgreSQL. The next database bottleneck is `POST /reservations`, which still performs the overlap check and persistence operations.

The intentional simultaneous-booking race remains and is scheduled to be fixed in P09.

## Notes on the measurement

The measurement script records latency and cache/database counters. It does not directly measure electrical energy.

Therefore, the S6 energy-reduction target cannot be claimed as proven from these latency results alone. A separate, repeatable power or energy measurement is required to verify that target.

## Summary

- 1,000 searches for 12–14 November: 999 cache hits, 1 cache miss and 2 database queries.
- Average latency: 0.686 ms; p95: 1.223 ms.
- 1,000 New Year searches: 999 cache hits, 1 cache miss and 2 database queries.
- Average latency: 0.670 ms; p95: 1.308 ms.
- Successful bookings and cancellations invalidate old search results by incrementing the cache version.
- PostgreSQL remains the source of truth.
- The simultaneous-booking race is the next issue to address in P09.