# ADR-007: a booking and its deposit commit together, with two-phase commit

## Status

Superseded by ADR-008.

## Context

A booking takes a deposit of 120 EUR per night from the guest's account. Accounts are in a second
PostgreSQL database, which commits independently of the hotel database. Committing the two one
after the other leaves a failure window: the hotel reservation may commit while the payment does
not, or vice versa.

## Decision

- The app coordinates bookings that take a deposit with PostgreSQL two-phase commit.
- The hotel participant prepares `booking-<reservation_id>` and the payments participant prepares
  `payment-<reservation_id>`.
- The coordinator writes the durable `commit` decision to the hotel `decisions` table in its own
  transaction, then sends `COMMIT PREPARED` to both participants.
- A participant no vote records `abort` and rolls back all participants known to have prepared.
  If the decision log cannot be written, prepared transactions remain for manual recovery.
- Once `commit` is durable, the operation is never rolled back. A failed `COMMIT PREPARED` is
  completed later using the decision log.
- Requests that take no deposit (cancellation or an idempotency retry) commit only in the hotel DB.
- `max_prepared_transactions=10` is configured on the hotel primary, replica and payments DB.
- Cancelling a reservation does not refund the deposit in P12b.

## Consequences

- The reservation and its deposit have a durable shared outcome across a coordinator crash, provided
  both PostgreSQL databases retain their prepared transactions and the decision log is available.
- Every paid booking writes five durable records instead of two sequential commits. See
  `docs/two-phase-cost.md` for the three measurements from this machine.
- Room and account locks remain held from PREPARE until COMMIT PREPARED or ROLLBACK PREPARED.
- If the coordinator dies after writing the decision, both databases can remain prepared with no
  timeout that resolves them. An operator must inspect `pg_prepared_xacts`, read `decisions`, and
  finish each transaction. There is no automatic recovery worker in P12b.
- Confirmation notification delivery is queued only after the coordinator returns from commit.
  P12c's outbox will make notification delivery durable across a process crash.
- This works because both participants are PostgreSQL databases under our control. A card provider
  generally does not support PREPARE TRANSACTION; a saga with compensating actions is the alternative.

## Rejected

- **Sequential commits:** can leave a booking without a payment or a payment without a booking.
- **One database for both:** simpler and cheaper, but does not model the separate payments system
  required by this exercise.
- **Saga:** avoids holding database locks across services, but intermediate states are visible and
  compensating actions can themselves fail. It is the better fit for external payment providers.


## Superseded

P12c replaces this decision. The hotel database now owns the reservation hold and saga state; the external card company owns idempotent charge/refund requests. See [ADR-008](adr-008-outbox-saga-version-vectors.md). PostgreSQL prepared transactions are no longer part of the booking path.
