"""Send two overlapping reservation requests concurrently to one or two app instances."""
from __future__ import annotations

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import httpx

ROOT = Path(__file__).resolve().parents[1]


def payload(name: str, email: str) -> dict[str, str]:
    return {
        "guestName": name,
        "email": email,
        "room": "R7",
        "checkIn": "2026-11-12",
        "checkOut": "2026-11-14",
    }


def post_booking(url: str, data: dict[str, str], barrier: Barrier):
    with httpx.Client(timeout=20) as client:
        barrier.wait()
        response = client.post(f"{url.rstrip('/')}/reservations", json=data)
        try:
            body = response.json()
        except ValueError:
            body = response.text
        return response.status_code, body


def count_confirmed() -> int | None:
    try:
        import psycopg

        port = os.getenv("HOTEL_DB_PORT", "5432")
        with psycopg.connect(
            f"host=localhost port={port} dbname=hotel user=hotel password=hotel"
        ) as connection:
            row = connection.execute(
                """SELECT COUNT(*) FROM reservations
                   WHERE room = 'R7' AND status = 'Confirmed'
                     AND check_in < DATE '2026-11-14'
                     AND DATE '2026-11-12' < check_out"""
            ).fetchone()
            return int(row[0])
    except Exception as exc:
        print(f"Could not read PostgreSQL count: {exc}")
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", nargs="?", default="http://localhost:5080")
    parser.add_argument("--second-url", default=None,
                        help="Send Omar to a second app instance, e.g. http://localhost:5081")
    args = parser.parse_args()

    maya_url = args.base_url
    omar_url = args.second_url or args.base_url
    barrier = Barrier(2)
    maya = payload("Maya", "maya@example.com")
    omar = payload("Omar", "omar@example.com")

    print("Two bookings for R7, 2026-11-12 to 2026-11-14, sent at the same moment.")
    print(f"Maya -> {maya_url}   Omar -> {omar_url}")
    with ThreadPoolExecutor(max_workers=2) as pool:
        maya_future = pool.submit(post_booking, maya_url, maya, barrier)
        omar_future = pool.submit(post_booking, omar_url, omar, barrier)
        maya_result = maya_future.result()
        omar_result = omar_future.result()

    for guest, url, result in (
        ("Maya", maya_url, maya_result),
        ("Omar", omar_url, omar_result),
    ):
        status, body = result
        print(f"{guest} -> {url}   {status} {json.dumps(body, sort_keys=True)}")

    confirmed = count_confirmed()
    if confirmed is not None:
        print(f"Confirmed reservations for R7 on 12-14 Nov: {confirmed}")
        print("DOUBLE BOOKED: the room has two confirmed reservations for the same nights."
              if confirmed > 1 else "Only one guest has R7.")


if __name__ == "__main__":
    main()
