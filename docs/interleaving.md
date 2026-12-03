# The interleaving that double-books R7

## What I ran

`tools/race_http.py` sends two `POST /reservations` requests for room R7,
2026-11-12 to 2026-11-14, at the same time. To reproduce the original P08
race, run this experiment before enabling `reservations_no_overlap` (Step 1).
The final P09 build includes the constraint, so the same command now returns
one `201` and one `409`.

Original P08 behaviour (illustrative transcript; replace IDs and output with
your own Step 1 run):

```text
Two bookings for R7, 2026-11-12 to 2026-11-14, sent at the same moment.
Maya -> 201 Created   {"id":"R101","status":"Confirmed"}
Omar -> 201 Created   {"id":"R102","status":"Confirmed"}
Confirmed reservations for R7 on 12-14 Nov: 2
DOUBLE BOOKED: the room has two confirmed reservations for the same nights.
```

## The interleaving, statement by statement

| # | Maya's request | Omar's request | What the database holds |
|---|---|---|---|
| 1 | `BEGIN` | | no confirmed reservation for R7 |
| 2 | `SELECT count(*)` -> 0 | | unchanged |
| 3 | | `BEGIN` | unchanged |
| 4 | | `SELECT count(*)` -> 0 | unchanged: Maya has inserted nothing yet |
| 5 | `INSERT R101` | | R101 exists, uncommitted and invisible to Omar |
| 6 | | `INSERT R102` | both rows exist, each invisible to the other |
| 7 | `COMMIT` | | R101 is now visible to everyone |
| 8 | | `COMMIT` | R101 and R102 are both Confirmed for the same nights |

Both requests read "no clash", and both were telling the truth when they read
it. The gap between the overlap check and the insert is the race: another
transaction fits between two separate statements.

## Which anomaly is this?

**Write skew.** Each transaction reads the same set of confirmed reservations,
finds no overlap, and inserts a different row. It is not a lost update because
neither request overwrites the other's row. Repeatable Read does not stop this
pattern: neither transaction changes a row that the other transaction read.
Serializable can detect the dangerous read/write dependency and abort one
transaction.

## The invariant this breaks

> A room never has two Confirmed reservations covering the same night.

## Why locking the reservation rows cannot fix it

`SELECT ... FOR UPDATE` locks rows returned by the query. At check time the
query finds no overlapping reservation, so there is no row to lock. A guard
row that always exists for each room is needed for a pessimistic-locking repair.

## The four repairs, and what each one cost

| Repair | Did it stop the double booking? | What it cost |
|---|---|---|
| In-process lock | One instance: yes. Two independent processes: no. | Very small critical section, but each process owns a separate lock. |
| `SELECT ... FOR UPDATE` on a guard row | Yes | The second transaction waits until the first commits. Record your measured wait here: **_____ seconds**. Worksheet example: 0.91 seconds. |
| Optimistic version checking | Yes, with a bounded retry | Nobody waits for the initial read; the losing conditional update affects 0 rows and the request must redo the overlap check. Record your retry result here: **UPDATE 0; retry found 1 overlap**. |
| Exclusion constraint | Yes | Enforces the invariant for every writer; limited to a rule expressible within this table; violation must map to HTTP 409; existing duplicate rows must be cleaned first. |

The middle two repairs are the pessimistic and optimistic answers to the same
problem: one makes the loser wait, the other makes the loser retry. The actual
wait depends on transaction duration and machine load; replace the worksheet
example above with the measurement from your own two-terminal run.

## Guard-row experiment SQL

```sql
CREATE TABLE IF NOT EXISTS room_booking_guard (
    room text PRIMARY KEY,
    version integer NOT NULL DEFAULT 0
);
INSERT INTO room_booking_guard (room) VALUES ('R7'), ('R8')
ON CONFLICT (room) DO NOTHING;
```

Pessimistic lock (Terminal A):

```sql
BEGIN;
SELECT version FROM room_booking_guard WHERE room = 'R7' FOR UPDATE;
SELECT count(*) FROM reservations
WHERE room = 'R7' AND status = 'Confirmed'
  AND check_in < DATE '2026-11-14' AND DATE '2026-11-12' < check_out;
-- Keep the transaction open while Terminal B runs the same FOR UPDATE.
-- Insert only in A, then COMMIT; B proceeds and sees the committed overlap.
```

Optimistic version (reset the test guard row and remove only the test bookings
before running this experiment):

```sql
BEGIN;
SELECT version FROM room_booking_guard WHERE room = 'R7';
SELECT count(*) FROM reservations
WHERE room = 'R7' AND status = 'Confirmed'
  AND check_in < DATE '2026-11-14' AND DATE '2026-11-12' < check_out;
UPDATE room_booking_guard SET version = version + 1
WHERE room = 'R7' AND version = 0;
-- UPDATE 1 wins; UPDATE 0 loses and must ROLLBACK, then retry from the start.
```

## What it took to turn the constraint on

The constraint cannot be added while existing confirmed rows already overlap.
Find and resolve those bookings first (in a real hotel, this requires an
operational decision and guest contact). Then apply `db/init.sql` or the
migration SQL in `docs/adr-003-booking-concurrency.md`.

## What I kept

The PostgreSQL exclusion constraint, with the application pre-check retained.
The pre-check gives the normal case a readable `409 Unavailable`; the
constraint is the final authority and protects every database writer, including
future endpoints, background jobs, migration scripts and direct SQL.
