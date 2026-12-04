CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE IF NOT EXISTS rooms (
    number VARCHAR(20) PRIMARY KEY,
    room_type VARCHAR(50) NOT NULL
);

CREATE TABLE IF NOT EXISTS reservations (
    id VARCHAR(30) PRIMARY KEY,
    guest_name VARCHAR(120) NOT NULL,
    guest_email VARCHAR(255) NOT NULL,
    room VARCHAR(20) NOT NULL REFERENCES rooms(number),
    check_in DATE NOT NULL,
    check_out DATE NOT NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('Confirmed', 'Cancelled')),
    CONSTRAINT valid_stay CHECK (check_out > check_in)
);

INSERT INTO rooms (number, room_type) VALUES
    ('R7', 'Standard'),
    ('R8', 'Deluxe')
ON CONFLICT (number) DO NOTHING;

-- Sequence IDs remain unique across concurrent application instances.
CREATE SEQUENCE IF NOT EXISTS reservation_ids START WITH 101;
SELECT setval(
    'reservation_ids',
    GREATEST(
        COALESCE((SELECT MAX(substring(id FROM 2)::bigint)
                  FROM reservations WHERE id ~ '^R[0-9]+$'), 100),
        100
    ),
    true
);

-- Database-level invariant: confirmed reservations for one room may not overlap.
-- If this fails on an existing database, clean up the duplicate confirmed rows first.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'reservations_no_overlap'
    ) THEN
        ALTER TABLE reservations
            ADD CONSTRAINT reservations_no_overlap
            EXCLUDE USING gist (
                room WITH =,
                daterange(check_in, check_out, '[)') WITH &&
            ) WHERE (status = 'Confirmed');
    END IF;
END
$$;

-- P11: one idempotency key identifies one booking intention for 24 hours.
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key            TEXT PRIMARY KEY,
    request_hash   TEXT NOT NULL,
    reservation_id TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idempotency_keys_created_at_idx
    ON idempotency_keys (created_at);


-- P12: retain WAL until the physical replica has received it.
SELECT pg_create_physical_replication_slot('replica')
WHERE NOT EXISTS (SELECT 1 FROM pg_replication_slots WHERE slot_name = 'replica');

-- P12b: durable coordinator decision log. Existing volumes also receive this via
-- db/migrations/013_p12b_decisions.sql (apply it once if this volume predates P12b).
CREATE TABLE IF NOT EXISTS decisions (
    reservation_id VARCHAR(30) PRIMARY KEY,
    decision VARCHAR(10) NOT NULL CHECK (decision IN ('commit', 'abort')),
    decided_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
