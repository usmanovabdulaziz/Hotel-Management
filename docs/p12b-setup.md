# P12b setup and verification (Kali/Linux)

## 1. Preserve the P12 databases

Run these from the project root. This updates/recreates containers while preserving named volumes:

```bash
docker compose up -d --wait
docker compose ps
```

Do not run `docker compose down -v`: that deletes the hotel primary, replica and payments data.

## 2. Verify prepared transactions are enabled

```bash
docker compose exec db psql -U hotel -d hotel -c "SHOW max_prepared_transactions;"
docker compose exec replica psql -U hotel -d hotel -c "SHOW max_prepared_transactions;"
docker compose exec payments psql -U hotel -d payments -c "SHOW max_prepared_transactions;"
```

All three must return `10`. The `decisions` table is created safely by `main.py` on startup for an
existing P12 volume. The new payments volume runs `db/payments.sql` on first initialization.

## 3. Verify seed accounts

```bash
docker compose exec payments psql -U hotel -d payments -c "SELECT guest_email, balance FROM accounts ORDER BY guest_email;"
```

Maya, Omar and Nora start with 500.00 EUR; Ali starts with 100.00 EUR. P10 generated guest accounts
are also seeded.

## 4. Start and exercise the API

```bash
python main.py
```

In another terminal, test Ali first (his 2-night deposit is 240 EUR, but his balance is 100 EUR):

```bash
curl -i -X POST http://localhost:5080/reservations \
  -H 'Content-Type: application/json' \
  --data @docs/requests/ali-r7.json
```

Expected: `402 DepositDeclined`; no reservation and Ali remains at 100.00.

Then test Maya:

```bash
curl -i -X POST http://localhost:5080/reservations \
  -H 'Content-Type: application/json' \
  --data @docs/requests/maya-r7.json
```

Expected: `201`; the same reservation ID appears in the hotel reservation and payments tables, a
`commit` row appears in `decisions`, and Maya's balance becomes 260.00 EUR.

Check both sides:

```bash
docker compose exec db psql -U hotel -d hotel -c "SELECT id, guest_email, room, status FROM reservations ORDER BY id;"
docker compose exec db psql -U hotel -d hotel -c "SELECT reservation_id, decision FROM decisions ORDER BY reservation_id;"
docker compose exec payments psql -U hotel -d payments -c "SELECT reservation_id, guest_email, amount FROM payments ORDER BY reservation_id;"
docker compose exec payments psql -U hotel -d payments -c "SELECT guest_email, balance FROM accounts WHERE guest_email='maya@example.com';"
```

## 5. Payments outage

Stop only payments, send `docs/requests/maya-r8.json`, and expect `503 NotBooked` with no new
reservation or payment. Restart payments:

```bash
docker compose stop payments
# Send the curl request in another terminal.
docker compose start payments
```

## 6. Final checks

```bash
python -m unittest -v
lint-imports
docker compose ps
```

In both the hotel and payments databases, run:

```sql
SELECT count(*) FROM pg_prepared_xacts;
```

Both counts must be zero after normal requests and after completing the Step 5 manual recovery.
