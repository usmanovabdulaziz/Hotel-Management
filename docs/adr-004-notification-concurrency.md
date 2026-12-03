# ADR-004: Send confirmation emails from a bounded queue

- Status: accepted
- Date: 2026-12-03
- Supersedes: nothing. Extends ADR-003 (the booking rule in the database).

## Context

Sending a confirmation email inside the booking request makes a few milliseconds of booking work
take about one second when the sender is slow. The reservation has already committed before the
email starts; waiting for a mail server does not make the room any more the guest's. An unbounded
queue removes the wait but merely accumulates an unlimited backlog in process memory. If producers
continue faster than the worker, memory grows until the process can fail and take bookings down
with it. The measurements and queue behavior are recorded in `docs/queue-trace.md`.

## Decision

Send confirmations through a **bounded in-memory queue** with a background worker.

- Queue capacity: 10 jobs by default (`HOTEL_QUEUE_CAPACITY`).
- Worker count: 1 by default (`HOTEL_WORKERS`).
- Email delay is configurable with `HOTEL_EMAIL_SECONDS`; it defaults to zero for ordinary tests.
- Enqueue is an offer (`put_nowait`), never a wait. If the queue is full, the email is refused and
  `notificationsRejected` increments. The reservation remains successful.
- `GET /stats` publishes four process-local counters: `notificationsAccepted`,
  `notificationsRejected`, `notificationsCompleted`, and `notificationsQueued`.
- On a graceful shutdown, the app drains the queue before stopping its worker.

The chosen concurrency model is one bounded queue with one worker: the simplest model that provides
an explicit limit for this single fire-and-forget stage.

## Alternatives considered

**Keep sending in the request (no queue).** Rejected because the guest waits for the external mail
sender after the booking has already committed; a slow or unavailable mail service increases
booking latency or makes a successful booking look failed.

**An unbounded queue.** Rejected because a slow consumer lets pending work grow without an
application-chosen limit. A large burst or sustained overload can exhaust process memory.

**Actor per room.** Rejected because the work is one notification stage, not room-owned state
processing. It would also risk moving booking serialization out of the PostgreSQL invariant chosen
in ADR-003.

**Reactive pipeline.** Rejected because there is one stage, not a multi-stage stream that needs
composable backpressure and stream operators.

**Fork–join / parallel streams.** Rejected because the email is not a subtask whose result the
booking must join; the request explicitly does not wait for it.

**Structured concurrency.** Rejected because the confirmation must outlive the request scope that
created it. Structured concurrency is appropriate when the request owns and awaits the work.

**Software transactional memory.** Rejected because there is no compound shared-memory state to
compose; the thread-safe queue is the only shared structure.

## Consequences

- A booking responds in milliseconds and no longer waits for the email sender.
- A full queue refuses some confirmations while every valid booking still succeeds. Those guests
  have a room but may receive no email; this is a real customer cost, surfaced by the rejected count.
- The four counters make overload visible. A non-zero rejected count during normal operation means
  the capacity, worker count, or sender throughput needs attention.
- A graceful shutdown drains accepted jobs, but a forced process/container death loses jobs still
  in memory. No durable record remains of those lost notifications.
- Booking success and notification success are intentionally separate outcomes.

## When to revisit

- When losing a confirmation after process death is no longer acceptable: adopt the transactional
  outbox planned for P17.
- When `notificationsRejected` is regularly above zero: measure the sender and tune capacity or
  worker count, or introduce a durable job runner.
- When a second kind of background job appears: reconsider a shared job-processing system rather
  than adding more hand-built queues and workers.
