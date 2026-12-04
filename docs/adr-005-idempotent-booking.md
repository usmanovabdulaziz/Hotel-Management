# ADR-005: a booking can be retried safely

## Status
Accepted (P11)

## Context
A client that does not receive a response cannot know whether the request was lost, the server failed before committing, or the booking committed and only the reply was lost. Blindly retrying is unsafe: in the third case the reservation already exists, so P09 correctly sees the room as occupied and answers `409 Unavailable` — even though the guest owns that reservation. The client needs a way to repeat an intention without creating another booking or being told that its own room is taken.

## Decision
A client may send an optional `Idempotency-Key` header to `POST /reservations`. The client creates the key once when the guest presses Book and sends the same key on every attempt for that booking intention. Requests without the header retain the P10 behavior.

The server hashes the canonical request fields in this order: `guestName|email|room|checkIn|checkOut`. It claims the key and creates the reservation in **one PostgreSQL transaction**. The key is the primary key in `idempotency_keys`; the row also stores the request hash, reservation id and creation time. The key and reservation are committed together or rolled back together.

When the key insert collides, PostgreSQL reports SQLSTATE `23505`. The server rolls back only to the insert savepoint and reads the stored row. If the request hash matches, it returns `201` with the existing reservation id and creates no new booking. If the hash differs, it returns `422 IdempotencyKeyReused`. A refused booking does not retain a key. The existing P09 exclusion constraint remains responsible for preventing two different booking intentions from overlapping.

Clients may retry transient failures with exponential backoff starting at 100 ms, doubling to a 3200 ms cap, using full jitter (a random wait from zero to the current cap), and stopping at the caller's monotonic deadline. A client must not retry a `400` or `422` as though it were transient.

Keys are retained for 24 hours. A cleanup job may delete rows older than 24 hours; it must not delete keys sooner than the documented retry window.

## Consequences
A retry after a lost reply receives the reservation created by the first attempt, so the guest is not told that her own room is taken. Repeating the same request does not send a second confirmation or create a second reservation. A key reused for a different request is reported clearly with `422`.

The design costs a table, one row per idempotent booking intention, a request hash, and a cleanup job. Deleting a key too early turns a late retry into a new booking attempt and can reintroduce the duplicate-booking problem. The guarantee is limited to data in this PostgreSQL database; it does not make a future external payment-provider call part of the same transaction.

The retry helper is client-side protection against retry storms, not a guarantee that every request succeeds before its deadline. The key mechanism does not replace P09's exclusion constraint: one protects repeated requests; the other protects distinct requests that overlap. Both are required.

## Rejected

- **Check whether a matching reservation already exists:** the check itself travels through the same unreliable network, and two legitimate bookings can have identical guest, room and date fields. A matching booking is not proof that it belongs to this request.
- **Ask the guest to check before retrying:** the guest has no reliable answer when the first response was lost.
- **Commit the key before creating the reservation:** a crash between the two commits leaves a key pointing to no booking. Keeping both writes in one transaction avoids this partial state.
