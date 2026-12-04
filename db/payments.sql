CREATE TABLE IF NOT EXISTS accounts (
    guest_email TEXT PRIMARY KEY,
    balance NUMERIC(10,2) NOT NULL CHECK (balance >= 0)
);

CREATE TABLE IF NOT EXISTS payments (
    reservation_id VARCHAR(30) PRIMARY KEY,
    guest_email TEXT NOT NULL REFERENCES accounts(guest_email),
    amount NUMERIC(10,2) NOT NULL CHECK (amount > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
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
