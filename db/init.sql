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
    status VARCHAR(20) NOT NULL CHECK (status IN ('Pending', 'Confirmed', 'Cancelled')),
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

-- Database-level invariant: pending holds and confirmed reservations may not overlap.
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
            ) WHERE (status IN ('Pending', 'Confirmed'));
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



ALTER TABLE rooms ADD COLUMN IF NOT EXISTS in_service BOOLEAN NOT NULL DEFAULT true;

-- P12c: durable notification outbox and offline-edit state.
ALTER TABLE reservations ADD COLUMN IF NOT EXISTS special_request TEXT NOT NULL DEFAULT '';
ALTER TABLE reservations ADD COLUMN IF NOT EXISTS version JSONB NOT NULL DEFAULT '{}'::jsonb;

CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY, reservation_id VARCHAR(30) NOT NULL REFERENCES reservations(id),
    guest_email TEXT NOT NULL, room_number VARCHAR(20) NOT NULL,
    check_in DATE NOT NULL, check_out DATE NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), sent_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS outbox_pending_idx ON outbox(created_at) WHERE sent_at IS NULL;
CREATE TABLE IF NOT EXISTS emails (
    note_id VARCHAR(30) PRIMARY KEY, guest_email TEXT NOT NULL, sent_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS saga_runs (
    reservation_id VARCHAR(30) PRIMARY KEY REFERENCES reservations(id),
    state TEXT NOT NULL CHECK (state IN ('room_reserved','charged','done','compensating','compensated','stuck')),
    guest_email TEXT NOT NULL, room_number VARCHAR(20) NOT NULL, nights INTEGER NOT NULL,
    amount NUMERIC(10,2) NOT NULL, charge_request TEXT NOT NULL UNIQUE,
    refund_request TEXT NOT NULL UNIQUE, idempotency_key TEXT, detail TEXT, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE saga_runs ADD COLUMN IF NOT EXISTS idempotency_key TEXT;
CREATE TABLE IF NOT EXISTS clashes (
    id BIGSERIAL PRIMARY KEY, reservation_id VARCHAR(30) NOT NULL REFERENCES reservations(id),
    machine TEXT NOT NULL, text TEXT NOT NULL, stored_text TEXT NOT NULL DEFAULT '', based_on JSONB NOT NULL, stored_version JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE NULLS NOT DISTINCT (reservation_id,machine,based_on)
);
