"""Measure 1,000 sequential availability searches against the local API."""
from __future__ import annotations

import http.client
import json
import math
import os
import statistics
import sys
import time
from urllib.parse import urlencode


HOST = os.getenv("HOTEL_API_HOST", "localhost")
PORT = int(os.getenv("HOTEL_API_PORT", "5080"))
REQUESTS = 1000


def get_json(connection: http.client.HTTPConnection, path: str):
    connection.request("GET", path)
    response = connection.getresponse()
    body = response.read()
    if response.status != 200:
        raise RuntimeError(f"GET {path} returned {response.status}: {body.decode()}")
    return json.loads(body)


def main() -> None:
    check_in = sys.argv[1] if len(sys.argv) > 1 else "2026-11-12"
    check_out = sys.argv[2] if len(sys.argv) > 2 else "2026-11-14"
    query = urlencode({"checkIn": check_in, "checkOut": check_out})
    search_path = f"/rooms/availability?{query}"

    connection = http.client.HTTPConnection(HOST, PORT, timeout=10)
    before = get_json(connection, "/stats")
    latencies_ms: list[float] = []

    total_started = time.perf_counter()
    for _ in range(REQUESTS):
        started = time.perf_counter()
        connection.request("GET", search_path)
        response = connection.getresponse()
        body = response.read()
        elapsed_ms = (time.perf_counter() - started) * 1000
        if response.status != 200:
            raise RuntimeError(
                f"Availability search returned {response.status}: {body.decode()}"
            )
        latencies_ms.append(elapsed_ms)
    total_seconds = time.perf_counter() - total_started

    after = get_json(connection, "/stats")
    connection.close()

    latencies_ms.sort()
    p95_index = math.ceil(0.95 * REQUESTS) - 1
    differences = {key: after[key] - before[key] for key in before}

    print(f"Stay: {check_in} to {check_out}")
    print(f"Searches: {REQUESTS}")
    print(f"Average: {statistics.mean(latencies_ms):.3f} ms")
    print(f"p95: {latencies_ms[p95_index]:.3f} ms")
    print(f"Total: {total_seconds:.3f} s")
    print(f"Stats difference: {json.dumps(differences, sort_keys=True)}")


if __name__ == "__main__":
    main()
