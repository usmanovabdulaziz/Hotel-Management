# ADR-008: durable notifications, external-payment saga, and offline edit conflicts

## Status

Accepted — 7 November 2026. Supersedes ADR-007.

## Context

P12b used an in-memory notification queue and PostgreSQL two-phase commit across the hotel and payments databases. A process crash could lose a queued confirmation. A real card company cannot participate in PostgreSQL `PREPARE TRANSACTION`. Front-desk tablets can also edit a reservation while offline, creating concurrent special-request changes.

## Decision

| Hotel job | Decision | Reason |
|---|---|---|
| Never sell one room twice | One hotel DB transaction plus exclusion constraint over `Pending` and `Confirmed` | PostgreSQL is the authority for room overlap. |
| Reservation and external deposit | Saga: Pending hold → idempotent charge → Confirmed; compensate with refund | A card company commits independently and cannot join 2PC. |
| Confirmation email | Transactional outbox → Redis Stream → idempotent consumer | The outbox row commits atomically with the booking. |
| Cancellation | One hotel DB status change; no deposit refund | Preserve the P12b cancellation rule. |
| Offline special request | Version vectors; persist concurrent edits in `clashes` | Preserve both sides of a concurrent edit. |

The card-company request IDs are stable: `c-R<n>` for charge and `r-R<n>` for refund. Saga transitions use compare-and-set semantics. A refund refusal leaves the saga in `stuck` for the in-tray; it does not restore the room hold.

## Consequences

- The outbox relay may publish more than once. The consumer deduplicates by reservation note ID; the design promises at-least-once transport and idempotent processing, not exactly-once delivery by an external email provider.
- A pending reservation blocks overlapping dates. If a charge is declined, the hold is released and the idempotency key may be reused.
- A crash after charge is recovered by retrying the same charge request ID, then completing or compensating the saga.
- A closed card can refuse a refund. The room is released, the saga is marked `stuck`, and staff can inspect the exact failure.
- Concurrent special-request edits are not last-write-wins. A clash is stored for resolution.
- If the hotel held its own money, the reservation and debit could be committed in one hotel-database transaction, eliminating the cross-system saga.

## Rejected

- **Sequential commits:** leave a partial-commit window.
- **Two-phase commit with the card company:** external card providers do not expose PostgreSQL prepared transactions.
- **In-memory queue:** process death loses accepted but undelivered messages.
- **Last-write-wins for offline edits:** silently discards a concurrent user's change.
