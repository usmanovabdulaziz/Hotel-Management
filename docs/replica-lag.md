# How far behind the replica runs

Measured during P12 on the local Docker host. Replace the illustrative values below with the measurements from your own laptop after running the SQL experiment in P12 Step 2. The primary and replica run on the same machine, so these values are not a production guarantee.

| Moment | replay_lag | bytes_behind |
| --- | ---: | ---: |
| Quiet, no new writes | record your value | record your value |
| Immediately after inserting 200,000 rows | record the reported value (it may still be the previous quiet measurement) | record your value |
| One second after the burst | record your value | record your value |
| Burst run 1, time until last row replayed | record ms | — |
| Burst run 2, time until last row replayed | record ms | — |
| Burst run 3, time until last row replayed | record ms | — |

**Which number to trust immediately after a large write?** Trust `bytes_behind` for the current unapplied WAL distance. `replay_lag` describes the last change the replica confirmed and can still show the previous quiet measurement while a new burst is being replayed.

## Replica-stop experiments

- **Asynchronous mode (`sync_state = async`):** stopping the replica does not block primary commits; reads that cannot reach the replica fall back to the primary.
- **Synchronous `remote_apply` experiment:** when the primary is configured to wait for the replica, stopping it leaves commits waiting for `SyncRep`. The transaction may commit on the primary but the client receives no timely answer; after the replica returns, the commit completes. Restore asynchronous settings after the experiment.

Record your measured booking timings and SQL observations here after Step 5.

## SQL measurement procedure

Run on the **primary** (`docker compose exec db psql -U hotel -d hotel`):

```sql
-- Quiet measurement
SELECT replay_lag,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind
FROM pg_stat_replication;

-- Generate a burst of WAL
CREATE TABLE lag_test (id int, note text);
INSERT INTO lag_test
SELECT g, repeat('x', 100) FROM generate_series(1, 200000) AS g;

-- Measure immediately, then one second later
SELECT replay_lag,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind
FROM pg_stat_replication;
SELECT pg_sleep(1);
SELECT replay_lag,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind
FROM pg_stat_replication;

DROP TABLE lag_test;
```

Repeat the burst three times. Time from the INSERT until the replica can see the final row, and record each duration in the table above. `replay_lag` is the lag of the last confirmed replay and may look deceptively small immediately after a new burst; `bytes_behind` compares current WAL positions and is the more honest immediate indicator.
