ALTER TABLE accounts ADD COLUMN IF NOT EXISTS closed BOOLEAN NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS charges (
 request_id TEXT PRIMARY KEY, reservation_id VARCHAR(30) NOT NULL, guest_email TEXT NOT NULL,
 amount NUMERIC(10,2) NOT NULL CHECK (amount > 0), status TEXT NOT NULL CHECK (status IN ('Charged','Declined')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS refunds (
 request_id TEXT PRIMARY KEY, charge_request TEXT NOT NULL, reservation_id VARCHAR(30) NOT NULL,
 guest_email TEXT NOT NULL, amount NUMERIC(10,2) NOT NULL CHECK (amount > 0),
 status TEXT NOT NULL CHECK (status IN ('Refunded','Refused')), created_at TIMESTAMPTZ NOT NULL DEFAULT now());
