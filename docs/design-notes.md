# P06 design notes

## Before

- Tests: P04 dagi 8 ta test yashil.
- Demo: kutilgan 9 qatorli natija.
- Race: R7 uchun bir vaqtda yuborilgan ikkala so‘rov ham qabul qilinadi; double booking mavjud.

## Modules

| Modul | Public contract | Internal code |
|---|---|---|
| Rooms | `Room`, `RoomCatalog` | `InMemoryRoomCatalog` |
| Reservations | `BookingService`, `BookingResult`, `Reservation`, `DateRange`, `Guest`, `ReservationStatus`, `ReservationStore` | `InMemoryReservationStore` |
| Payments | `PaymentStatus`, `PaymentService` | `SimulatedPaymentService` |
| Notifications | `Confirmation`, `NotificationSender` | `EmailNotificationSender`, `SmsNotificationSender` |

## Architecture rules

1. Reservations boshqa modullarning faqat public contract laridan foydalanadi; `*.internal` ga import qilmaydi.
2. Rooms boshqa modullarga bog‘liq bo‘lmaydi.
3. Payments va Notifications Reservations ga bog‘liq bo‘lmaydi. Bog‘liqlik yo‘nalishi Reservations dan tashqariga qarab boradi; dependency cycle bo‘lmaydi.

## Broken on purpose

Step 7 da `reservations/booking.py` ichiga `from hotel_booking.notifications.internal import EmailNotificationSender` importi vaqtincha qo‘shildi. Birinchi qoida buzildi; `lint-imports` Reservations modulining `notifications.internal` ga taqiqlangan bog‘liqligini ko‘rsatdi. Import olib tashlangach, uchala contract yana KEPT bo‘ldi.

## After

- Tests: 8 ta behavior test.
- Architecture: 3 ta contract KEPT (jami 11 ta yashil tekshiruv).
- Demo: P04 dagi o‘sha 9 qator.
- Race: double booking hanuz takrorlanadi; uni P09 hal qiladi.


# P07 design notes

## API decisions

- `hotel_booking/api.py` is the HTTP adapter. It translates HTTP payloads into `Guest` and `DateRange`, then calls the existing `BookingService`.
- API routes depend on a Unit of Work provider. They do not construct database stores.
- Problem responses use `application/problem+json` with stable titles such as `InvalidDates`, `Unavailable`, and `NotFound`.
- `/openapi.yaml` serves the checked-in API contract.

## Persistence decisions

- PostgreSQL is the source of truth for room catalog and reservation records.
- `PostgresRoomCatalog` belongs to Rooms; `PostgresReservationStore` belongs to Reservations.
- `main.py` is the composition root and selects PostgreSQL implementations for the API, while `--demo` and `--race` continue to use in-memory implementations.
- `save_changes()` commits the Unit of Work after a successful request.

## Tests

- 8 existing behavior tests remain.
- 3 import-linter architecture contracts remain.
- 4 API integration tests cover search, booking/conflict, invalid dates, and cancellation/not-found.

## After

- API and PostgreSQL wiring are added without changing the four bounded-context public contracts.
- The race demonstration remains intentionally reproducible; atomicity is scheduled for P09.
- P08 should measure search latency before deciding whether Redis caching is worthwhile.


# P08 design notes

## Cache rule

- Redis caches only `GET /rooms/availability`; the key contains a global availability version and the requested stay.
- Cache entries contain available room numbers and expire after 30 seconds.
- A successful booking or cancellation increments `availability:version` only after the PostgreSQL Unit of Work has committed.
- Booking and cancellation always use `BookingService` and PostgreSQL. They never read the availability cache.
- PostgreSQL remains the source of truth. The cache is only an optimization for search responses.

## After

- Tests: 14 Python tests pass.
- Architecture: 3 import-linter contracts remain KEPT (17 checks in total).
- Measurement: `docs/cache-experiment.md` records the no-cache and with-cache runs using actual local timings.
- Stale result: before invalidation, a cached search may briefly show a room that has just been booked; PostgreSQL still rejects the conflicting booking.
- Fix: successful POST and DELETE operations increment the cache version after commit, so the next availability search uses a fresh key.
- Remaining issue: the simultaneous-booking race is intentionally still reproducible and is addressed in P09.

# P09 design notes

## Booking concurrency

- The invariant is enforced in PostgreSQL, not by an application-process lock.
- `InMemoryReservationStore.save()` protects its overlap check and append with
  one `threading.Lock`; this makes the `--race` demo safe inside one process.
- `PostgresReservationStore` uses `reservation_ids` for unique IDs across
  processes and relies on the `reservations_no_overlap` GiST exclusion
  constraint as the final authority.
- `BookingService` retains the overlap pre-check for a friendly fast `409`,
  but treats `OverlapRejected` from storage as `Unavailable` too.
- API responses map both conflict paths to HTTP `409`; successful POST/DELETE
  operations still invalidate the P08 availability cache only after commit.
- `HOTEL_SLOW_STEP` widens the check/insert gap for controlled race experiments;
  `HOTEL_PORT` allows a second API process to listen on another local port.

## Verification

- Python: 16 unit/API tests, including two concurrent-booking tests.
- Architecture: the same three import-linter contracts should remain KEPT.
- Manual PostgreSQL checks: one `201` and one `409` against one or two app
  instances; exactly one confirmed reservation; a direct overlapping SQL
  insert is rejected by `reservations_no_overlap`.
- The actual PostgreSQL race and the two psql timing exercises must be run on
  the learner's Docker environment; their measured timings belong in
  `docs/interleaving.md`.

# P10 design notes

## Notification concurrency model

- **Actor:** rejected because confirmations are one background stage; a mailbox per room would also move booking serialization away from PostgreSQL's P09 constraint.
- **Reactive pipeline:** rejected because this workflow has one stage, not a multi-stage stream that needs composable backpressure.
- **Fork–join:** rejected because the booking does not wait for the email and the email is not a part of the booking result.
- **Structured concurrency:** rejected because the confirmation must outlive the HTTP request that caused it.
- **Software transactional memory:** rejected because there is no compound shared in-memory state to compose; the thread-safe queue is the only shared structure.
- **Kept: bounded in-memory queue with one worker.** It is the smallest model that moves fire-and-forget work out of the request and places a deliberate limit on pending jobs.

## Explicit limit

- A normal shutdown drains accepted jobs, but a forced process/container death loses jobs still in memory. P17's transactional outbox is the durable fix.
- A full queue refuses the email, not the booking; `notificationsRejected` makes that cost visible.

# P11 design notes

- The test sends the same booking twice with one `Idempotency-Key`; both responses must be the same `201` and only one reservation may exist. P10 ignores the header, so the retry currently receives `409 Unavailable` for Maya's own room.
- `23505` on the idempotency-key primary key means this key has already been claimed; compare the stored request hash and return the stored reservation, or `422` if the request differs.
- The idempotency-key row and reservation row share one PostgreSQL transaction. A rollback removes both; a commit makes both visible together.
- Reservation inserts use a savepoint so the P09 exclusion violation (`23P01`) does not poison the outer P11 transaction.
- Client retries use exponential backoff, full jitter and a monotonic deadline; only transient failures should be passed to the retry helper.



# P12 design notes

A streaming replica serves reads that may be briefly stale. Writes remain on the primary. The `hotel-wrote-at` cookie routes the same client's reads to the primary for five seconds after a successful booking or cancellation. Replica connection failures fall back to the primary. Redis cache hits remain independent of the database router and can preserve a stale availability result for up to the existing 30-second TTL.

A refresh without the cookie can return 404 just after a successful booking because the replica has not replayed the primary's committed WAL yet; the booking exists on the primary.


# P12b design notes

- Reservations depends on the public `PaymentService` contract, not `payments.internal`.
- A paid booking computes `120.00 EUR × DateRange.nights()` and stages the payment in the payments DB transaction.
- `main.py` is the composition root. `TwoPhaseCommit` prepares both sessions, writes the durable decision in the hotel DB, then commits each prepared transaction through dedicated connections.
- Requests without a new deposit (cancellation and idempotency replay) commit only the hotel DB transaction.
- A durable `commit` decision is never rolled back. An uncertain decision or a coordinator crash is recovered by reading `decisions` and inspecting `pg_prepared_xacts`.


# P12c design notes

- **Room exclusivity:** the hotel database exclusion constraint covers both `Pending` and `Confirmed`; a pending saga hold blocks another guest from taking the room.
- **Booking plus external deposit:** a saga is used because a card company cannot join PostgreSQL two-phase commit. The workflow holds the room, charges with a stable request ID, then confirms. A failed later step is compensated with a refund, not a database rollback.
- **Confirmation email:** the booking transaction inserts an outbox row. A relay publishes to a durable Redis Stream; the consumer records a unique note ID so redelivery does not create a duplicate email record. Delivery is at-least-once at the broker boundary.
- **Cancellation:** one hotel-database status change; the P12b rule remains that cancellation does not refund the deposit.
- **Offline special requests:** version vectors distinguish a stale edit from a causally newer edit and a concurrent clash. A clash is preserved for staff review rather than silently overwriting either edit.
- If the hotel kept its own money and no external card company existed, the deposit debit and reservation could be committed together inside the hotel database transaction; the cross-system saga would no longer be needed.
