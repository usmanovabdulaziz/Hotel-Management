# ADR-006: reads that may be a moment old go to a replica

## Status
Accepted (P12)

## Context

P11 sends reads and writes to one PostgreSQL server. Searches and booking-page refreshes are read-heavy. A physical streaming replica can serve those reads, but it applies committed WAL after the primary, so a read immediately after a booking can temporarily miss that booking. See `docs/replica-lag.md` for measurements from this machine; the course example measured roughly a few milliseconds while quiet and around 100 ms after a 200,000-row burst. The exact local values must be recorded after running the experiment.

## Decision

- All writes go to the primary: booking, cancellation, idempotency-key claims, overlap checks and reservation inserts.
- `GET /rooms/availability` cache misses may read from the replica. Cache hits continue to be answered by Redis.
- `GET /reservations/{reservation_id}` may read from the replica.
- A successful booking (201) or cancellation (204) sets the `hotel-wrote-at` HttpOnly cookie. For five seconds, reads carrying that cookie are routed to the primary. The duration is configurable with `HOTEL_READ_YOUR_WRITES_SECONDS`.
- Reads requested from the replica fall back to the primary on SQLAlchemy `OperationalError` (for example, a stopped or unreachable replica). The response identifies the answering database with `Hotel-Read-From`.
- Replication remains asynchronous by default. The primary does not wait for the replica before confirming a booking.

## Consequences

A guest who books or cancels and continues on the same device sees that change during the five-second window. The guarantee is device/cookie scoped: another device or a browser without the cookie reads the replica and may briefly see stale data.

The five-second window is a measured safety margin, not a proof. A long write burst, replica restart or network issue can make lag exceed it. Replica connection failures fall back to primary, but a connection that succeeds and then hangs during a query is not bounded by a read timeout in this P12 implementation.

Redis remains ahead of the database router on cache hits. A cache miss served by a lagging replica can cache a stale availability answer for the existing 30-second TTL. The primary's exclusion constraint still prevents double booking; a guest may simply receive a late 409. The booking-detail endpoint is not cached.

A read replica is not a backup or automatic failover system. If the primary is lost before its latest WAL reaches the replica, those latest acknowledged writes may be absent from the replica. P12 does not promote the replica or change the write endpoint.

## Rejected

**Send every read to the primary:** always current, but gives up read scaling and leaves search traffic competing with bookings.

**Wait for `synchronous_commit = remote_apply`:** makes the primary wait until the replica has replayed each commit. Step 5 demonstrates the cost: when the replica stops, booking requests wait and clients can time out even though the primary may later commit the transaction.

**Carry the guest's last WAL LSN and wait until the replica replays it:** more precise than a fixed five-second window, but requires carrying a position with the client and checking replay progress on reads. This is a possible future refinement if the fixed window proves insufficient.
