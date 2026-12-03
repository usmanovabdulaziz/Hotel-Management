"""Send 30 legal, distinct room/night bookings and print queue counters.

Run the API first with HOTEL_EMAIL_SECONDS=1. Re-running against the same database
may conflict with the fixed December sample dates; use a clean teaching database.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

BASE = "http://localhost:5080"
BURST = 30


def book(check_in: date, room: str) -> tuple[int, float]:
    check_out = check_in + timedelta(days=1)
    body = {
        "guestName": f"Guest{check_in.isoformat()}{room}",
        "email": f"guest{check_in.isoformat()}{room}@example.com",
        "room": room,
        "checkIn": check_in.isoformat(),
        "checkOut": check_out.isoformat(),
    }
    request = urllib.request.Request(
        f"{BASE}/reservations",
        method="POST",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request) as response:
            response.read()
            return response.status, time.monotonic() - started
    except urllib.error.HTTPError as error:
        error.read()
        return error.code, time.monotonic() - started


def main() -> None:
    parser = argparse.ArgumentParser(description="Send 30 distinct one-night bookings.")
    parser.add_argument(
        "--start-date",
        type=date.fromisoformat,
        help="first date (YYYY-MM-DD); by default a fresh future date window is chosen",
    )
    args = parser.parse_args()
    # A different default window on each run lets the unbounded and bounded experiments
    # run against the same teaching database without colliding with the previous burst.
    start_date = args.start_date or (
        date.today() + timedelta(days=int(time.time()) % 3650 + 1)
    )
    print(f"Sending {BURST} bookings, one after another, from {start_date.isoformat()}...\n")
    accepted = rejected = 0
    slowest = 0.0
    started = time.monotonic()
    for index in range(BURST):
        night_offset = index // 2
        room = "R7" if index % 2 == 0 else "R8"
        status, elapsed = book(start_date + timedelta(days=night_offset), room)
        slowest = max(slowest, elapsed)
        if status == 201:
            accepted += 1
        else:
            rejected += 1
    total = time.monotonic() - started
    print(f"Accepted: {accepted}")
    print(f"Rejected: {rejected}")
    print(f"Slowest booking: {slowest * 1000:.0f} ms")
    print(f"Total: {total:.1f} s\n")
    with urllib.request.urlopen(f"{BASE}/stats") as response:
        print("GET /stats")
        print(response.read().decode())


if __name__ == "__main__":
    main()
