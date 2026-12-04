CREATE TABLE IF NOT EXISTS decisions (
    reservation_id VARCHAR(30) PRIMARY KEY,
    decision VARCHAR(10) NOT NULL CHECK (decision IN ('commit', 'abort')),
    decided_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
