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
