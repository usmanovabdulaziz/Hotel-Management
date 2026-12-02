# P07 · Capacity assumptions and measurements

## Assumptions

1. The first deployment serves one hotel with a small room catalog.
2. Availability searches are read-heavy compared with reservation writes.
3. PostgreSQL is the source of truth for rooms and reservations.
4. The API runs as one application process for this project stage.
5. The current in-memory race demonstration is intentionally retained; atomic booking protection is addressed in P09.

## Results to record before P08

| Scenario | Requests | Result to record |
|---|---:|---|
| Availability search | 1,000 | Total duration and average latency |
| Availability search | 1,000 | CPU time or process CPU usage, if available |
| Reservation creation | 100 | Success/conflict counts and duration |
| Database restart | 1 | Confirm reservation data persists |
| Application restart | 1 | Confirm reservation data persists |

No performance improvement is claimed in P07. P08 will use the measurements above to decide whether a cache is justified.

## P08 metrics

- Availability-search p50/p95 latency over 1,000 requests.
- Cache hit ratio and stale-result rate after cache introduction.
