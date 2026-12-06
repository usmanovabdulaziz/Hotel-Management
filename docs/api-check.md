# P07 · Manual API verification

Start PostgreSQL and the API:

```bash
docker compose up -d
python main.py
```

Use another terminal. The dates below are hotel-local dates.

## Seven checks

1. Search availability: `GET http://localhost:5080/rooms/availability?checkIn=2026-11-12&checkOut=2026-11-14` → `200`; R7 and R8 are returned.
2. Create Maya's booking: `POST /reservations` with `{"guestName":"Maya","email":"maya@example.com","room":"R7","checkIn":"2026-11-12","checkOut":"2026-11-14"}` → `201`, ID `R101`.
3. Create Omar's overlapping R7 booking for 13–15 November → `409`, title `Unavailable`.
4. Submit R8 with check-in and check-out both 15 November → `400`, title `InvalidDates`.
5. Search 12–14 November again → only R8 is available.
6. Cancel R101: `DELETE /reservations/R101` → `204`.
7. Cancel R101 again → `404`, title `NotFound`.

Example curl:

```bash
curl -i 'http://localhost:5080/rooms/availability?checkIn=2026-11-12&checkOut=2026-11-14'

curl -i -X POST http://localhost:5080/reservations \
  -H 'Content-Type: application/json' \
  -d '{"guestName":"Maya","email":"maya@example.com","room":"R7","checkIn":"2026-11-12","checkOut":"2026-11-14"}'

curl -i -X DELETE http://localhost:5080/reservations/R101
```

## Restart persistence check

Create Maya's booking again after the first one is cancelled. It should return `R102`. Stop the API with Ctrl+C, start it again with `python main.py`, then search 12–14 November. R7 must remain unavailable because R102 is still Confirmed.

Inspect persisted rows:

```bash
docker compose exec db psql -U hotel -d hotel -c "SELECT id, guest_name, room, check_in, check_out, status FROM reservations ORDER BY id;"
```

Expected state after the restart check: R101 is Cancelled and R102 is Confirmed.

## P09 concurrency checks

The P09 build uses a PostgreSQL sequence for IDs and a database exclusion
constraint for the no-overlap invariant. The sequence may skip values after a
failed insert; IDs are unique, not gapless.

For the controlled two-request race, first ensure there are no existing
confirmed R7 bookings overlapping 2026-11-12 to 2026-11-14. Start the API with
a deliberately wide check/insert gap:

```bash
# Terminal 1
HOTEL_SLOW_STEP=1 python main.py

# Terminal 2: send both requests concurrently to the same instance
python tools/race_http.py http://localhost:5080
```

Expected final P09 result: one `201 Created`, one `409 Conflict`, and exactly
one confirmed R7 reservation for those nights.

For two independent app processes:

```bash
# Terminal 1
HOTEL_SLOW_STEP=1 python main.py

# Terminal 2
HOTEL_SLOW_STEP=1 HOTEL_PORT=5081 python main.py

# Terminal 3
python tools/race_http.py http://localhost:5080 --second-url http://localhost:5081
```

The result must still be one `201` and one `409`. Check the database directly:

```sql
SELECT COUNT(*)
FROM reservations
WHERE room = 'R7' AND status = 'Confirmed'
  AND check_in < DATE '2026-11-14'
  AND DATE '2026-11-12' < check_out;
-- exactly 1
```

A direct overlapping `INSERT` into `reservations` must fail with the named
`reservations_no_overlap` exclusion constraint. This verifies that the rule
cannot be bypassed by another application code path.

## P10 notification queue checks

Start the app with a deliberately slow sender; the bounded queue is still non-blocking:

```bash
HOTEL_EMAIL_SECONDS=1 python main.py
```

In another terminal, run the 30-booking burst:

```bash
python tools/burst.py
```

All 30 bookings should return `201`; the email queue may refuse some confirmations once its default
capacity of 10 is full. The exact accepted/rejected split depends on worker scheduling. Check
`GET /stats` and verify:

- `notificationsAccepted + notificationsRejected` is 30.
- `notificationsQueued` is never greater than 10.
- `notificationsAccepted - notificationsCompleted - notificationsQueued` is between 0 and the
  worker count (jobs currently being sent).
- After the worker catches up, accepted equals completed and queued is zero.

The four notification counters are process-local and appear alongside the P08 cache counters.
Capacity and worker count can be configured with `HOTEL_QUEUE_CAPACITY` and `HOTEL_WORKERS`.

Press Ctrl+C and wait for the shutdown message. The app drains accepted jobs before exiting, so
`accepted == completed` and `queued == 0` after a successful graceful shutdown. A forced process
kill cannot drain an in-memory queue; see `docs/queue-trace.md` and ADR-004 for the limitation.

P10 adds three tests: immediate hand-off to a slow sender, bounded/refused burst with published
counters, and drained shutdown. Expected total: 19 Python tests plus 3 import contracts = 22 checks.

## P11 · Idempotent booking and safe retries

Run the complete suite (23 Python tests plus 3 architecture contracts = 26 checks):

```bash
python -m unittest -v
lint-imports
```

The P11 API checks prove:

- Two identical `POST /reservations` requests with the same `Idempotency-Key` both return `201` with identical bodies, while only one reservation is stored.
- Reusing a key with a different request body returns `422 IdempotencyKeyReused`.
- Two different keys can create two independent bookings; requests without the header keep the P10 behavior.
- The retry helper stops at its deadline, counting both operation time and backoff waits.

For the PostgreSQL API, the key row and reservation row are committed in one transaction. The key table is created by `db/init.sql`. For an existing P10 database, apply the additive migration without deleting existing reservations:

```bash
docker compose exec -T db psql -U hotel -d hotel < db/migrations/011_idempotency_keys.sql
```

A fresh database also receives the table from `db/init.sql`. Avoid `docker compose down -v` unless you intentionally want to delete the local PostgreSQL volume.

Example request header:

```http
Idempotency-Key: k-7f3a
```

Use the same key only for retries of the same booking payload. Generate a new key for a new booking intention. Keys are retained for 24 hours; cleanup must not shorten that window.



## P12 replica and read-your-writes checks

- Confirm `pg_stat_replication` reports `streaming` and `async` on the primary.
- Confirm `pg_is_in_recovery()` is true on the replica and a write there is rejected.
- Record lag measurements in `docs/replica-lag.md`.
- Book a reservation, then GET it with the cookie: expect 200 from `primary`. Clear the cookie and repeat while replay is paused: expect 404 from `replica`.
- Resume replay and confirm the reservation becomes readable from `replica`.
- Stop the replica: reads should fall back to `primary` and bookings should continue in asynchronous mode.
- Restore `synchronous_standby_names` and `synchronous_commit` to defaults after the synchronous failure experiment.

## P12c — saga and offline edit checks

- `POST /reservations` runs Pending hold → external card charge → Confirmed. Use an `Idempotency-Key`; a retry while the saga is unfinished returns `409 BookingInProgress` with `Retry-After: 1`.
- `PUT /reservations/{reservation_id}/special-request` accepts `{ "text": "...", "machine": "phone", "basedOn": {"phone": 1} }`. It returns `200 Applied`, `409 VersionStale`, or `409 EditClash`; invalid/future counters return `400 InvalidRequest`.
- `GET /reservations/{reservation_id}` now includes `specialRequest` and `version`.
- Confirmation delivery is persisted in `outbox`, published to the Redis Stream, and deduplicated in `emails` by `note_id`.
- The `stuck` saga in-tray is `SELECT * FROM saga_runs WHERE state NOT IN ('done','compensated')`.
