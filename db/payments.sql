CREATE TABLE IF NOT EXISTS accounts (
    guest_email TEXT PRIMARY KEY,
    balance NUMERIC(10,2) NOT NULL CHECK (balance >= 0),
    closed BOOLEAN NOT NULL DEFAULT false
);

INSERT INTO accounts (guest_email, balance) VALUES
    ('maya@example.com', 500.00),
    ('omar@example.com', 500.00),
    ('nora@example.com', 500.00),
    ('ali@example.com', 100.00)
ON CONFLICT (guest_email) DO NOTHING;

-- P10 generated guests used by the burst benchmark.
INSERT INTO accounts (guest_email, balance)
SELECT 'guest' || night || room || '@example.com', 500.00
FROM generate_series(1, 15) AS night
CROSS JOIN (VALUES ('R7'), ('R8')) AS rooms(room)
ON CONFLICT (guest_email) DO NOTHING;


-- P12c: external card-company operations use idempotent request IDs.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS closed BOOLEAN NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS charges (
    request_id TEXT PRIMARY KEY, reservation_id VARCHAR(30) NOT NULL, guest_email TEXT NOT NULL,
    amount NUMERIC(10,2) NOT NULL CHECK (amount > 0),
    status TEXT NOT NULL CHECK (status IN ('Charged','Declined')), created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS refunds (
    request_id TEXT PRIMARY KEY, charge_request TEXT NOT NULL, reservation_id VARCHAR(30) NOT NULL,
    guest_email TEXT NOT NULL, amount NUMERIC(10,2) NOT NULL CHECK (amount > 0),
    status TEXT NOT NULL CHECK (status IN ('Refunded','Refused')), created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
