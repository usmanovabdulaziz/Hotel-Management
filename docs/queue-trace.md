# The confirmation email, taken out of the request

## What the email was costing the guest

The confirmation sender can be configured with `HOTEL_EMAIL_SECONDS=1`. Before the queue is
introduced, the request does the booking work (roughly 3 ms in the teaching example), commits the
reservation, then waits about one second for the sender. The room is already the guest's at commit;
the email does not change that fact.

Reference baseline from the activity sheet (measure on the local P09 app before wrapping the sender):

```text
One booking: about 1.02 s
Thirty sequential bookings: about 30.3 s
```

Replace these reference figures with the local measurements if the environment differs. A refused
or failed notification must never undo a committed booking (P04/R6).

## With a queue in front of the sender

The API now gives the `Confirmation` to `QueuedNotificationSender` and returns without waiting for
the simulated one-second email sender. The background worker owns delivery. With
`HOTEL_EMAIL_SECONDS=1`, a booking should still return `201 Created` in tens of milliseconds (the
HTTP/database work remains; the email wait does not).

The queue capacity is configured by `HOTEL_QUEUE_CAPACITY` (default `10`), and worker count by
`HOTEL_WORKERS` (default `1`).

## Why an unbounded queue is not the answer

An unbounded queue hides a slow consumer instead of fixing it. A burst of 30 requests can return
quickly while almost all confirmations accumulate in process memory. If production continues to
outpace the worker, memory grows until the operating system or container kills the application;
the email problem then becomes a booking outage.

Reference unbounded example from the activity sheet:

```text
Accepted: 30
Rejected: 0
Slowest booking: about 31 ms
Total: about 0.1 s
notificationsAccepted: 30
notificationsRejected: 0
notificationsCompleted: 0
notificationsQueued: 29
```

The worker may already have taken one job, so `queued` can be 29 while one is in flight. With
30,000 requests the queue would hold a huge backlog (and potentially exhaust process memory); the
machine, not the application, would be choosing the limit.

## With a bound, and counted rejections

The production/default teaching configuration uses a bounded queue of ten and one worker. Offering a
job uses `put_nowait`: it either enters immediately or is refused and counted. It never waits for a
free slot. A refused email does not change the already-committed booking response.

Reference HTTP burst output from the activity sheet (exact split depends on worker scheduling):

```text
Accepted bookings: 30
Rejected bookings: 0
Slowest booking: about 47 ms
Total: about 0.1 s

GET /stats
notificationsAccepted: 11
notificationsRejected: 19
notificationsCompleted: 0
notificationsQueued: 10
```

After the worker catches up (about eleven seconds with one-second emails):

```text
notificationsAccepted: 11
notificationsRejected: 19
notificationsCompleted: 11
notificationsQueued: 0
```

Use the actual output from `python tools/burst.py` in your own run in place of these reference
figures. The split may differ; assert the invariants, not the exact split:

1. `notificationsAccepted + notificationsRejected` equals the number of successful/failed email
offers (30 in the burst; booking HTTP responses should all be 201).
2. `notificationsQueued` never exceeds the configured capacity (10 by default).
3. `notificationsAccepted - notificationsCompleted - notificationsQueued` is the number in flight
(and is between zero and the worker count).
4. Once all workers are idle, `notificationsAccepted == notificationsCompleted` and
`notificationsQueued == 0`.
5. `notificationsRejected` should normally remain zero. A sustained non-zero value means the
queue capacity, worker count, or sender throughput is insufficient for the workload.

A booking still succeeds when its email is refused. That is a real customer cost, not a successful
notification: the guest has a room but has not received confirmation by email.

## What stopping the app does

A normal Ctrl+C / graceful server shutdown calls `close(drain=True)`. The queue's `join()` waits for
all accepted jobs to finish before the worker threads stop. With ten accepted jobs, one worker and a
one-second sender, shutdown can take about ten seconds; this is deliberate draining, not a hang.

Expected final counters after a clean drain:

```text
accepted=10 completed=10 queued=0
```

With `close(drain=False)`, a demonstration might stop with `accepted=10`, `completed=4`, and
`queued=6`. Those six jobs are still counted at that instant, but they disappear when the process
exits. The final P10 app uses the draining path on normal shutdown.

## What this design still loses

The queue is only in process memory. `Ctrl+C` and an ordinary graceful deploy drain it, but
`kill -9`, a crashed container, a host failure, or a power cut can destroy every queued confirmation
without updating a counter or leaving a durable record. The guest may have a confirmed room and no
email, and after restart the application cannot know which messages were lost.

The durable fix is a **transactional outbox**: write the reservation and its notification job in
the same database transaction, then let a separate worker deliver and mark the job. P17 builds that
model. P10 deliberately does not pretend that graceful shutdown makes an in-memory queue durable.

## P11 interaction

The booking is committed before its confirmation is offered to the P10 notification queue. An idempotent retry returns the stored reservation and does not stage or enqueue another confirmation.

