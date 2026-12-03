# ADR-003: Protect the booking rule in the database

- Status: accepted
- Date: 2026-12-03
- Supersedes: nothing. Extends ADR-001 (the modular monolith) and ADR-002 (the cache).

## Context

The booking invariant is that a room must never have two Confirmed reservations
covering the same night. P08 checked for an overlap and then inserted a new row.
Two concurrent transactions could both read an empty result and insert
separate rows. This is write skew, not a lost update. Repeatable Read does not
prevent it, and locking existing reservation rows is ineffective because no
conflicting row exists at check time. The statement-by-statement trace and
repair experiments are recorded in `docs/interleaving.md`.

## Decision

Enforce the invariant in PostgreSQL using a GiST exclusion constraint. Keep
the application pre-check so the ordinary conflict is reported as a readable
`409 Unavailable`; translate the database constraint violation to the same
result as a final safety net.

```sql
CREATE EXTENSION IF NOT EXISTS btree_gist;

ALTER TABLE reservations
    ADD CONSTRAINT reservations_no_overlap
    EXCLUDE USING gist (
        room WITH =,
        daterange(check_in, check_out, '[)') WITH &&
    ) WHERE (status = 'Confirmed');
```

Use a PostgreSQL sequence for reservation IDs so concurrent app instances do
not generate the same identifier:

```sql
CREATE SEQUENCE IF NOT EXISTS reservation_ids START WITH 101;
```

`db/init.sql` contains the extension, sequence initialization, and named
constraint. The PostgreSQL store obtains IDs with `nextval('reservation_ids')`.

For an already initialized P08 volume, Docker does not replay
`docker-entrypoint-initdb.d`. Back up the database, inspect and resolve any
existing overlapping confirmed rows, then apply the migration explicitly. Do
not cancel a real guest booking automatically; the hotel operator must decide
which duplicate reservation to retain.

```sql
-- Find conflicting confirmed rows before enabling the constraint.
SELECT a.id AS reservation_a, b.id AS reservation_b,
       a.room, a.check_in, a.check_out, b.check_in, b.check_out
FROM reservations a
JOIN reservations b
  ON a.room = b.room AND a.id < b.id
 AND a.status = 'Confirmed' AND b.status = 'Confirmed'
 AND daterange(a.check_in, a.check_out, '[)')
     && daterange(b.check_in, b.check_out, '[)');

CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE SEQUENCE IF NOT EXISTS reservation_ids START WITH 101;
SELECT setval(
  'reservation_ids',
  GREATEST(COALESCE((SELECT MAX(substring(id FROM 2)::bigint)
                     FROM reservations WHERE id ~ '^R[0-9]+$'), 100), 100),
  true
);

ALTER TABLE reservations
  ADD CONSTRAINT reservations_no_overlap
  EXCLUDE USING gist (
    room WITH =,
    daterange(check_in, check_out, '[)') WITH &&
  ) WHERE (status = 'Confirmed');
```

## Alternatives considered

**In-process lock.** The list store checks and appends under one mutex. This is
correct for threads in one process, but a second app process owns a different
mutex. Step 4 reproduced the double booking across two instances. Rejected:
`docs/capacity.md` already assumes horizontal scaling.

**`SELECT ... FOR UPDATE` on a guard row.** A row per room can be locked before
the overlap check. This works across processes, but serializes bookings for the
same room and holds the lock until commit. It also requires a guard row to be
created whenever a room is added. The worksheet's example measured a 0.91 s
wait; replace this reference with the wait measured on your machine. Rejected
because this simple same-table invariant can be expressed directly as a
constraint.

**Optimistic version checking.** Read a guard-row version without locking,
then update it with `WHERE version = :old_version`. The losing update affects
zero rows and must roll back and retry the entire operation, including the
availability check. No one waits for the initial read, but the loser repeats
work. Rejected because it adds retry logic to every write path and the database
constraint is simpler and cannot be forgotten by a writer.

**Serializable isolation.** PostgreSQL can detect the dangerous dependency and
abort one transaction. Rejected for now because all relevant transactions
would need bounded serialization-failure retries, a broader change than this
single invariant requires. Revisit if additional cross-row write-skew rules
appear.

## Consequences

- PostgreSQL enforces the no-overlap rule regardless of which process or code
  path writes the row, including direct SQL.
- The application still performs the pre-check for a friendly response; the
  named constraint remains authoritative under races.
- `reservations_no_overlap` violations become the same HTTP `409 Unavailable`
  response as a pre-check conflict.
- The constraint covers this rule within the `reservations` table. It does not
  directly enforce invariants spanning multiple tables.
- Inserts and relevant updates maintain a GiST index, adding some write cost.
  At the workload in `docs/capacity.md`, correctness is worth this small cost;
  revisit if measurements show index maintenance is material.
- Reservation IDs come from a PostgreSQL sequence. Sequence gaps are expected
  after rollbacks and are not a correctness problem.
- The constraint cannot be enabled while existing confirmed rows overlap.
  Existing duplicates must be identified and resolved before applying it.
  `docker-entrypoint-initdb.d` scripts run only when a fresh data volume is
  initialized, so an existing P08 database needs the migration applied
  explicitly; changing `db/init.sql` alone does not alter that volume.

## When to revisit

Reconsider this decision if a booking invariant must span multiple tables, if
GiST write overhead becomes visible in measurements, or if transaction
serialization failures become common enough that a broader Serializable
strategy is justified.
