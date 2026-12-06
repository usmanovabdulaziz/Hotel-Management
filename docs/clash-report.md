# P12c — offline special-request clash report

Machine A (the guest's phone) and Machine B (the front-desk tablet) can edit while disconnected. Each edit carries the vector it was based on. Equal vectors can be advanced; a causally newer vector is merged by taking the per-machine maximum; an older vector is rejected unless it repeats the same accepted text; concurrent divergence is preserved in `clashes` and returns `409 EditClash`.

A machine cannot claim a counter greater than the counter already stored for itself. This rejects fabricated future versions with `400 InvalidRequest`. Reservation-row locking serializes edits for the same reservation, and clash inserts are idempotent.
