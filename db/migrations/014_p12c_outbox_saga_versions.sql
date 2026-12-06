ALTER TABLE rooms ADD COLUMN IF NOT EXISTS in_service BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE reservations DROP CONSTRAINT IF EXISTS reservations_no_overlap;
ALTER TABLE reservations DROP CONSTRAINT IF EXISTS reservations_status_check;
ALTER TABLE reservations ADD CONSTRAINT reservations_status_check CHECK (status IN ('Pending','Confirmed','Cancelled'));
ALTER TABLE reservations ADD CONSTRAINT reservations_no_overlap EXCLUDE USING gist
    (room WITH =, daterange(check_in,check_out,'[)') WITH &&)
    WHERE (status IN ('Pending','Confirmed'));
ALTER TABLE reservations ADD COLUMN IF NOT EXISTS special_request TEXT NOT NULL DEFAULT '';
ALTER TABLE reservations ADD COLUMN IF NOT EXISTS version JSONB NOT NULL DEFAULT '{}'::jsonb;
CREATE TABLE IF NOT EXISTS outbox (
 id TEXT PRIMARY KEY, reservation_id VARCHAR(30) NOT NULL REFERENCES reservations(id),
 guest_email TEXT NOT NULL, room_number VARCHAR(20) NOT NULL, check_in DATE NOT NULL, check_out DATE NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), sent_at TIMESTAMPTZ);
CREATE INDEX IF NOT EXISTS outbox_pending_idx ON outbox(created_at) WHERE sent_at IS NULL;
CREATE TABLE IF NOT EXISTS emails (note_id VARCHAR(30) PRIMARY KEY, guest_email TEXT NOT NULL, sent_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS saga_runs (
 reservation_id VARCHAR(30) PRIMARY KEY REFERENCES reservations(id),
 state TEXT NOT NULL CHECK (state IN ('room_reserved','charged','done','compensating','compensated','stuck')),
 guest_email TEXT NOT NULL, room_number VARCHAR(20) NOT NULL, nights INTEGER NOT NULL,
 amount NUMERIC(10,2) NOT NULL, charge_request TEXT NOT NULL UNIQUE, refund_request TEXT NOT NULL UNIQUE,
 detail TEXT, updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
ALTER TABLE saga_runs ADD COLUMN IF NOT EXISTS idempotency_key TEXT;
CREATE TABLE IF NOT EXISTS clashes (
 id BIGSERIAL PRIMARY KEY, reservation_id VARCHAR(30) NOT NULL REFERENCES reservations(id),
 machine TEXT NOT NULL, text TEXT NOT NULL, stored_text TEXT NOT NULL DEFAULT '', based_on JSONB NOT NULL, stored_version JSONB NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE NULLS NOT DISTINCT (reservation_id,machine,based_on));

ALTER TABLE clashes ADD COLUMN IF NOT EXISTS stored_text TEXT NOT NULL DEFAULT '';
