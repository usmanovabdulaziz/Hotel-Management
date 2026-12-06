# P12c — transactional outbox trace

## Step 1 — reproduce the lost notification

With the P12b in-memory queue, accept a booking while email delivery is deliberately delayed, then terminate the process. The reservation and deposit remain committed, but the queued email disappears with process memory. The restarted process has no durable record of the owed notification.

## Step 2 — durable hand-off

The booking transaction inserts the reservation and its `outbox` row in the same hotel-database transaction. A relay publishes pending rows to the durable Redis Stream (`hotel:confirmations`) and marks them sent. The email consumer records `note_id` in `emails` before acknowledging the stream entry. Redelivery is safe because `note_id` is unique.

The transport is at-least-once. An external email provider can still accept a message immediately before a consumer crash; exactly-once external delivery cannot be guaranteed without provider-side idempotency.

## Local crash check

Set `HOTEL_EMAIL_SECONDS=10`, submit a successful booking, and terminate the app while the email worker is in its simulated send delay. The reservation and outbox row are already committed. Redis AOF retains the stream entry. Restart the app; after the 30-second pending-entry idle threshold, `XAUTOCLAIM` reassigns the unacknowledged entry and the email worker records its note ID. Re-running the same stream delivery does not create a second `emails` row.
