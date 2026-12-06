# P12c — booking saga trace

## Step 3 — hold, charge, confirm

The hotel creates a `Pending` reservation and a `saga_runs` row. Pending holds participate in the room-overlap exclusion constraint. The card-company charge uses `c-R<n>`. Only after a successful charge and a live front-desk `in_service` check does the reservation become `Confirmed`; its confirmation is written to the outbox in the same hotel transaction.

A declined charge releases the pending room and the idempotency claim. If the room is withdrawn after charge, the room is released and the card is refunded with `r-R<n>`. A closed card may refuse the refund; the saga then becomes `stuck`, with the reason retained for staff.

## Step 4 — crash recovery

If the process dies after the card company charged but before the saga recorded `charged`, recovery retries `c-R<n>`. The card company returns the original idempotent result rather than charging again. Recovery then confirms or compensates. A refund of a charge request that never arrived voids that stable charge request so a delayed retry cannot debit the guest later.

Unfinished states are `room_reserved`, `charged`, and `compensating`. The in-tray query is:

```sql
SELECT * FROM saga_runs WHERE state NOT IN ('done','compensated');
```
