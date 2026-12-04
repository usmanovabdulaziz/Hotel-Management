# Booking and deposit across two databases

## Why sequential commits are unsafe

The hotel reservation and the payment are stored in separate PostgreSQL databases. If the hotel
transaction commits first and the process dies before the payment commits, the reservation exists
without its deposit. If payments commits first, the reverse failure can charge a guest without a
reservation. Step 2's manual experiment should record the actual reservation ID and balances seen
on this machine; do not copy the sample IDs from the lesson.

## Two-phase commit protocol

1. The request opens a transaction in the hotel database and one in the payments database.
2. Each participant executes `PREPARE TRANSACTION` using `booking-<reservation_id>` and
   `payment-<reservation_id>` as its global transaction IDs.
3. The coordinator writes `commit` to the hotel's durable `decisions` table in a separate short
   transaction.
4. Only after that decision is durable does it send `COMMIT PREPARED` to both databases.
5. A no vote writes `abort` and rolls back every participant that prepared. If the decision log
   cannot be written, prepared transactions are left for manual recovery; the coordinator does not
   guess.

## Recovery after a coordinator crash

Start the app with `HOTEL_CRASH_BETWEEN_PHASES=1`, POST a booking request, then inspect
`pg_prepared_xacts` in both databases. The same reservation ID should have one `booking-...` and
one `payment-...` promise. Another request for an overlapping stay waits on the room lock.

Read the decision first:

```sql
SELECT reservation_id, decision FROM decisions ORDER BY decided_at;
```

For `commit`, execute the matching `COMMIT PREPARED` on each database. For `abort`, or when no
row exists (the coordinator always writes the decision before telling either participant to
commit), execute `ROLLBACK PREPARED` on each database. Never roll back a transaction whose durable
decision is `commit`. Confirm that both `pg_prepared_xacts` queries return zero rows, then record
the actual reservation ID, waiting request result, locks and final balances observed on this run.
