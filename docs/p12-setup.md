# P12 local setup and manual checks

## Upgrade an existing P11 folder without deleting its database

The uploaded P11 project uses PostgreSQL 16 and the existing `hotel_postgres_data` volume. P12 keeps both the primary and replica on PostgreSQL 16 so physical replication uses the same major version and the existing primary volume remains usable.

Do **not** run `docker compose down -v` on a project whose P11 database data you want to keep. That command deletes named volumes.

1. Recreate the primary so it loads the P12 `pg_hba.conf` and WAL-slot settings:

   ```bash
   docker compose up -d db cache
   ```

2. Create the physical replication slot on an already-initialized P11 database:

   ```bash
   docker compose exec -T db psql -U hotel -d hotel < db/migrations/012_replication_slot.sql
   ```

   On a brand-new database, `db/init.sql` creates the slot automatically.

3. Start the replica and wait for both databases:

   ```bash
   docker compose up -d replica
   docker compose up -d --wait
   ```

4. Confirm streaming on the primary:

   ```bash
   docker compose exec db psql -U hotel -d hotel -c "SELECT client_addr, state, sync_state FROM pg_stat_replication;"
   ```

5. Confirm the replica is in recovery and read-only:

   ```bash
   docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_is_in_recovery();"
   docker compose exec replica psql -U hotel -d hotel -c "INSERT INTO rooms VALUES ('R9', 'Suite');"
   ```

   The first query should return `t`; the INSERT should be rejected as a read-only transaction.

## Measure lag

Run the SQL experiment from `docs/replica-lag.md` / the P12 activity sheet on the primary. Record the values from your own laptop; do not copy the course-laptop timings as if they were measured locally.

## Pause and resume replay

```bash
docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_wal_replay_pause();"
# Run the booking and GET requests described in P12 Step 3 / Step 4.
docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_wal_replay_resume();"
```

With replay paused, a client carrying a fresh `hotel-wrote-at` cookie should read its own booking from `primary`. A client without that cookie can receive 404 from `replica` until replay resumes.

## Replica-down fallback

```bash
docker compose stop replica
# GET requests should fall back to primary; asynchronous bookings should still complete.
docker compose start replica
```

## Restore asynchronous commits after the synchronous experiment

If Step 5 enabled synchronous replication, restore the P12 default on the primary:

```sql
ALTER SYSTEM RESET synchronous_standby_names;
ALTER SYSTEM RESET synchronous_commit;
SELECT pg_reload_conf();
SELECT state, sync_state FROM pg_stat_replication;
```

The final `sync_state` should be `async`.
