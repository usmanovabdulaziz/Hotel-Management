# ADR-002: Cache the free-room search in Redis

**Status:** Accepted, 2 December 2026

## Context

Availability search is a read-heavy operation. With two rooms, 1,000 uncached searches call the reservation store twice each (2,000 operations). Search results change when a reservation is created or cancelled. The booking rule must never depend on a potentially stale cache copy.

## Decision

Use cache-aside with Redis for `GET /rooms/availability` only. The key format is:

`availability:v{version}:{checkIn}:{checkOut}`

The value is a sorted, comma-separated list of available room numbers. Each entry has a 30-second TTL. A successful booking or cancellation increments `availability:version` after the database Unit of Work commits. `POST /reservations` and `DELETE /reservations/{id}` never read the availability cache. PostgreSQL remains the source of truth.

## Alternatives considered

- **No cache:** always reads current database state and is simplest, but every search performs a store query for each room.
- **TTL only:** simple to operate, but a recently booked room may appear available for up to 30 seconds.
- **Invalidation only:** makes changes visible after successful invalidation, but a missed invalidation can leave a stale entry until Redis restarts or the key is otherwise removed.

## Consequences

- Repeated searches for the same stay are served from Redis after the first miss. With two rooms, the measured counter pattern should be 2 database queries for 1,000 searches rather than 2,000.
- If an invalidation is missed, the stale entry expires after at most 30 seconds.
- Every successful booking or cancellation changes the global version, so all cached stay keys become unreachable. During a busy booking period, this can reduce the hit rate.
- Redis is another service to operate. This implementation intentionally has no PostgreSQL fallback when Redis is unavailable: API startup fails if Redis cannot be reached, and cache operations fail rather than silently bypassing the cache.
- Two simultaneous cache misses may both query PostgreSQL; request coalescing is not implemented.

## Revisit when

Bookings, rather than searches, become the limiting factor (P09), or the measured cache hit rate under realistic load is materially lower than the local experiment (future load-testing work).
