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
