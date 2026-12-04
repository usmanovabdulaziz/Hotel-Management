"""Composition root: choose in-memory demo or PostgreSQL + Redis API."""
from __future__ import annotations

import os
import sys
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

import uvicorn
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError

from hotel_booking.notifications.internal import (
    AfterCommitNotificationSender, EmailNotificationSender, QueuedNotificationSender,
)
from hotel_booking.reservations import BookingResult, BookingService, DateRange, Guest
from hotel_booking.reservations.internal import (
    InMemoryReservationStore, PostgresIdempotencyStore, PostgresReservationStore,
)
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import InMemoryRoomCatalog, PostgresRoomCatalog

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
MAYA = Guest("Maya", "maya@example.com")
OMAR = Guest("Omar", "omar@example.com")
NORA = Guest("Nora", "nora@example.com")
CATALOG = InMemoryRoomCatalog([R7, R8])


def nov(check_in: int, check_out: int) -> DateRange:
    return DateRange(date(2026, 11, check_in), date(2026, 11, check_out))


def names(rooms: list[Room]) -> str:
    return ", ".join(room.number for room in rooms)


def run_demo() -> None:
    store = InMemoryReservationStore()
    email = EmailNotificationSender()
    service = BookingService(CATALOG.all(), store, email)
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya books R7 12-14 Nov: {service.reserve(MAYA, R7, nov(12, 14))}")
    print(f"Omar books R7 13-15 Nov: {service.reserve(OMAR, R7, nov(13, 15))}")
    print(f"Nora books R7 14-16 Nov: {service.reserve(NORA, R7, nov(14, 16))}")
    print(f"Omar books R8 15-15 Nov: {service.reserve(OMAR, R8, nov(15, 15))}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya cancels R101: {service.cancel('R101')}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Confirmation emails sent: {email.sent}")


def run_race() -> None:
    store = InMemoryReservationStore()
    service = BookingService(CATALOG.all(), store, EmailNotificationSender(), slow_step_seconds=0.5)
    stay = nov(12, 14)
    results: dict[str, BookingResult] = {}
    print("Maya and Omar both book R7 for 12-14 Nov at the same moment...")
    maya_request = threading.Thread(target=lambda: results.update(Maya=service.reserve(MAYA, R7, stay)))
    omar_request = threading.Thread(target=lambda: results.update(Omar=service.reserve(OMAR, R7, stay)))
    maya_request.start()
    time.sleep(0.1)
    omar_request.start()
    maya_request.join()
    omar_request.join()
    confirmed = store.count_confirmed(R7, stay)
    print(f"Maya: {results['Maya']}")
    print(f"Omar: {results['Omar']}")
    print(f"Confirmed reservations for R7 on 12-14 Nov: {confirmed}")
    print("Double booking! Both requests checked before either one saved."
          if confirmed > 1 else "Only one guest has R7.")


def run_api() -> None:
    from redis import Redis

    from fastapi import Response

    from hotel_booking.api import CountingReservationStore, Stats, create_app
    from hotel_booking.api_reads import ReadAnswer, ReadFrom, ReadYourWrites
    from hotel_booking.api_cache import AvailabilityCache, RedisKeyValueStore

    database_url = (
        f"postgresql+psycopg://hotel:hotel@localhost:"
        f"{os.getenv('HOTEL_DB_PORT', '5432')}/hotel"
    )
    engine = create_engine(database_url, pool_pre_ping=True)
    replica_url = (
        f"postgresql+psycopg://hotel:hotel@localhost:"
        f"{os.getenv('HOTEL_REPLICA_PORT', '5433')}/hotel"
    )
    replica_engine = create_engine(replica_url, pool_pre_ping=True, connect_args={"connect_timeout": 2})
    rooms = PostgresRoomCatalog(engine).all()
    email = EmailNotificationSender(
        send_seconds=float(os.getenv("HOTEL_EMAIL_SECONDS", "0"))
    )
    notifications = QueuedNotificationSender(
        email,
        capacity=int(os.getenv("HOTEL_QUEUE_CAPACITY", "10")),
        workers=int(os.getenv("HOTEL_WORKERS", "1")),
    )
    stats = Stats()

    redis_client = Redis(
        host=os.getenv("HOTEL_REDIS_HOST", "localhost"),
        port=int(os.getenv("HOTEL_REDIS_PORT", "6379")),
        decode_responses=True,
    )
    # P08 intentionally has no Redis-down fallback: fail clearly at startup.
    redis_client.ping()
    cache = AvailabilityCache(RedisKeyValueStore(redis_client))

    slow_step = float(os.getenv("HOTEL_SLOW_STEP", "0"))
    own_writes = ReadYourWrites(
        lambda: datetime.now(timezone.utc),
        timedelta(seconds=float(os.getenv("HOTEL_READ_YOUR_WRITES_SECONDS", "5"))),
    )

    def read_on(database, work):
        # A read has its own short-lived session and never commits application state.
        with Session(database) as session:
            store = PostgresReservationStore(session, rooms)
            service = BookingService(
                rooms, CountingReservationStore(store, stats), notifications,
                slow_step_seconds=0,
            )
            return work(service)

    def reads(wanted, work):
        if wanted == ReadFrom.REPLICA:
            try:
                return ReadAnswer(read_on(replica_engine, work), ReadFrom.REPLICA)
            except OperationalError as error:
                # Only connection/query operational failures fall back; programming errors surface.
                message = " ".join(str(getattr(error, "orig", error)).split())
                print(f"The replica did not answer ({message}); reading from the primary.")
        return ReadAnswer(read_on(engine, work), ReadFrom.PRIMARY)
    # Each process owns its own service instance; PostgreSQL enforces the shared rule.
    def configured_unit_of_work(work):
        """Run all request writes through one explicit PostgreSQL transaction."""
        with Session(engine) as session:
            transaction = session.begin()
            postgres_store = PostgresReservationStore(session, rooms)
            keys = PostgresIdempotencyStore(session)
            counting_store = CountingReservationStore(postgres_store, stats)
            after_commit = AfterCommitNotificationSender(notifications)
            service = BookingService(
                rooms, counting_store, after_commit, slow_step_seconds=slow_step
            )
            try:
                answer = work(service, keys)
                postgres_store.save_changes()
                if isinstance(answer, Response):
                    commit = 200 <= answer.status_code < 300
                elif isinstance(answer, bool):
                    commit = answer
                else:
                    commit = True

                if commit:
                    transaction.commit()
                    # A confirmation enters the P10 queue only after the DB commit.
                    after_commit.commit()
                else:
                    transaction.rollback()
                    after_commit.discard()
                return answer
            except Exception:
                after_commit.discard()
                if transaction.is_active:
                    transaction.rollback()
                raise

    try:
        uvicorn.run(
            create_app(rooms, configured_unit_of_work, cache, stats, notifications.counts, reads, own_writes),
            host="localhost",
            port=int(os.getenv("HOTEL_PORT", "5080")),
        )
    finally:
        print("Draining the notification queue...")
        notifications.close(drain=True)
        counts = notifications.counts()
        print(
            "Notification worker stopped. "
            f"accepted={counts.accepted} completed={counts.completed} queued={counts.queued}"
        )
        redis_client.close()
        replica_engine.dispose()
        engine.dispose()


if __name__ == "__main__":
    if "--demo" in sys.argv:
        run_demo()
    elif "--race" in sys.argv:
        run_race()
    else:
        run_api()
