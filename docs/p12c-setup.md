# P12c setup and verification (Kali/Linux)

## 1. Start the databases and both Redis instances

```bash
docker compose up -d --wait
docker compose ps
```

The existing `hotel_postgres_data`, `hotel_replica_data`, `payments_postgres_data`, and cache volume are preserved. P12c adds a separate durable Redis broker on host port `6380`; the availability cache remains on `6379`. Do not run `docker compose down -v`.

## 2. Apply P12c migrations to an existing volume

Fresh volumes run the updated `db/init.sql` and `db/payments.sql` automatically. For an existing P12b volume, apply both migrations once:

```bash
docker compose exec -T db psql -U hotel -d hotel < db/migrations/014_p12c_outbox_saga_versions.sql
docker compose exec -T payments psql -U hotel -d payments < db/migrations/015_p12c_card_company.sql
```

The hotel exclusion constraint is recreated to include both `Pending` and `Confirmed` reservations. Existing P12b confirmed reservations remain blocking. The payment database adds `accounts.closed`, `charges`, and `refunds`.

## 3. Start the API

```bash
python main.py
```

The app recovers unfinished saga rows before accepting HTTP traffic, then starts an outbox relay and an email-stream consumer. The broker is a distinct Redis instance with AOF and `appendfsync always`.

## 4. Try the successful booking and durable confirmation

```bash
curl -i -X POST http://localhost:5080/reservations \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: maya-p12c-001' \
  --data @docs/requests/maya-r7.json
```

Expected: `201`, `R101` (assuming a fresh sequence), status `Confirmed`; Maya's 2-night deposit is 240 EUR. Check the hotel outbox and email record:

```bash
docker compose exec db psql -U hotel -d hotel -c "SELECT id,reservation_id,sent_at FROM outbox ORDER BY created_at;"
docker compose exec db psql -U hotel -d hotel -c "SELECT note_id,guest_email FROM emails ORDER BY sent_at;"
docker compose exec payments psql -U hotel -d payments -c "SELECT request_id,reservation_id,status FROM charges ORDER BY created_at;"
```

`emails.note_id` is unique. If the relay publishes twice, the consumer processes the reservation note once in its database ledger.

## 5. Declined card, room withdrawal, and refund refusal

Ali has 100 EUR, less than the 240 EUR two-night deposit:

```bash
curl -i -X POST http://localhost:5080/reservations -H 'Content-Type: application/json' --data @docs/requests/ali-r7.json
```

Expected: `402 DepositDeclined`; the pending hold is released and the idempotency claim is freed. To test a room withdrawal after charge, set its room out of service while a saga is in progress. To reproduce a refund refusal, use the crash hook to stop after Nora's card has been charged but before the saga advances:

```bash
HOTEL_CRASH_AFTER_CHARGE=1 python main.py
# In another terminal, submit docs/requests/nora-r8-crash.json.
# The app exits after c-R<n> is committed.
docker compose exec db psql -U hotel -d hotel -c "UPDATE rooms SET in_service=false WHERE number='R8';"
docker compose exec payments psql -U hotel -d payments -c "UPDATE accounts SET closed=true WHERE guest_email='nora@example.com';"
# Restart without the crash hook:
python main.py
```

Startup replays the same charge ID, sees that R8 is out of service, releases the room and attempts `r-R<n>`. The closed card refuses the refund, leaving a `stuck` saga row. To test a successful refund instead, keep the card open while taking the room out of service. Inspect the in-tray:

```bash
docker compose exec db psql -U hotel -d hotel -c "SELECT * FROM saga_runs WHERE state NOT IN ('done','compensated');"
```

## 6. Crash recovery

Set the crash hook and start the app:

```bash
HOTEL_CRASH_AFTER_CHARGE=1 python main.py
```

A request that reaches the successful charge exits the process before the saga records `charged`. Restart normally:

```bash
python main.py
```

Startup replays the same `c-R<n>` request ID. The card-company ledger returns the original result, so the guest is not charged twice. The saga then confirms or compensates based on the live front-desk flag.

## 7. Version-vector edits

```bash
curl -i -X PUT http://localhost:5080/reservations/R101/special-request \
  -H 'Content-Type: application/json' \
  --data '{"text":"Late checkout","machine":"phone","basedOn":{}}'
```

A stale edit returns `409 VersionStale`; concurrent divergence returns `409 EditClash` and is preserved in `clashes`. A machine cannot claim a future value for its own counter (`400 InvalidRequest`).

## 8. Final local checks

```bash
python -m unittest -v
python -m compileall -q hotel_booking main.py
lint-imports
docker compose ps
```

The Python suite contains 45 tests. The three import-linter contracts are configured in `pyproject.toml`; run `lint-imports` in the project virtual environment. PostgreSQL migration, Redis persistence, and crash-recovery exercises must be run in the learner's Docker environment.
