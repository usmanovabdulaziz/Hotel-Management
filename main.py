"""Composition root for the P12c hotel booking application."""
from __future__ import annotations
import os, sys, threading
from datetime import date, datetime, timedelta, timezone
import uvicorn
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.exc import OperationalError
from fastapi.responses import Response

from hotel_booking.api import CountingReservationStore, Stats, create_app
from hotel_booking.api_cache import AvailabilityCache, RedisKeyValueStore
from hotel_booking.api_reads import ReadAnswer, ReadFrom, ReadYourWrites
from hotel_booking.notifications.broker import RedisStreamBroker
from hotel_booking.notifications.email_service import PostgresEmailService
from hotel_booking.notifications.internal import EmailNotificationSender
from hotel_booking.notifications.outbox import OutboxRelay
from hotel_booking.reservations import BookingService, DateRange, Guest
from hotel_booking.reservations.internal import InMemoryReservationStore, PostgresReservationStore, PostgresIdempotencyStore
from hotel_booking.reservations.versions import PostgresVersionStore
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import PostgresRoomCatalog
from hotel_booking.api_saga import PostgresSagaCoordinator



def run_demo() -> None:
    from hotel_booking.reservations.internal import InMemoryReservationStore
    from hotel_booking.notifications.internal import EmailNotificationSender as DemoEmail
    from hotel_booking.rooms.internal import InMemoryRoomCatalog
    from hotel_booking.reservations import BookingService, Guest
    rooms=[Room("R7","Standard"),Room("R8","Deluxe")]
    store=InMemoryReservationStore(); email=DemoEmail(); service=BookingService(rooms,store,email)
    stay=DateRange(date(2026,11,12),date(2026,11,14))
    print("Free rooms:", [r.number for r in service.find_free_rooms(stay)])
    print("Maya booking:", service.reserve(Guest("Maya","maya@example.com"),rooms[0],stay))


def run_race() -> None:
    import threading
    from hotel_booking.reservations.internal import InMemoryReservationStore
    from hotel_booking.notifications.internal import EmailNotificationSender
    from hotel_booking.reservations import BookingService, Guest
    rooms=[Room("R7","Standard")]; store=InMemoryReservationStore()
    service=BookingService(rooms,store,EmailNotificationSender(),slow_step_seconds=.5)
    stay=DateRange(date(2026,11,12),date(2026,11,14)); results=[]
    guests=[Guest("Maya","maya@example.com"),Guest("Omar","omar@example.com")]
    threads=[threading.Thread(target=lambda g=g: results.append(service.reserve(g,rooms[0],stay))) for g in guests]
    [t.start() for t in threads]; [t.join() for t in threads]
    print("Race results:",results,"confirmed:",store.count_confirmed(rooms[0],stay))


def run_api() -> None:
    from redis import Redis
    db_port=os.getenv("HOTEL_DB_PORT","5432")
    payments_port=os.getenv("HOTEL_PAYMENTS_PORT","5434")
    replica_port=os.getenv("HOTEL_REPLICA_PORT","5433")
    db_url=f"postgresql+psycopg://hotel:hotel@localhost:{db_port}/hotel"
    payments_url=f"postgresql+psycopg://hotel:hotel@localhost:{payments_port}/payments"
    replica_url=f"postgresql+psycopg://hotel:hotel@localhost:{replica_port}/hotel"
    engine=create_engine(db_url,pool_pre_ping=True,pool_size=5,max_overflow=5,connect_args={"connect_timeout":2})
    payments_engine=create_engine(payments_url,pool_pre_ping=True,pool_size=5,max_overflow=5,connect_args={"connect_timeout":2})
    replica_engine=create_engine(replica_url,pool_pre_ping=True,connect_args={"connect_timeout":2})
    HotelSessions=sessionmaker(engine,expire_on_commit=False)
    PaymentSessions=sessionmaker(payments_engine,expire_on_commit=False)
    rooms=PostgresRoomCatalog(engine).all(); stats=Stats()

    cache_redis=Redis(host=os.getenv("HOTEL_REDIS_HOST","localhost"),port=int(os.getenv("HOTEL_REDIS_PORT","6379")),decode_responses=True)
    cache_redis.ping(); cache=AvailabilityCache(RedisKeyValueStore(cache_redis))
    broker_redis=Redis(host=os.getenv("HOTEL_BROKER_HOST","localhost"),port=int(os.getenv("HOTEL_BROKER_PORT","6380")),decode_responses=True)
    broker_redis.ping(); broker=RedisStreamBroker(broker_redis)
    email_sender=EmailNotificationSender(send_seconds=float(os.getenv("HOTEL_EMAIL_SECONDS","0")))
    email_worker=PostgresEmailService(HotelSessions,broker,email_sender.send_confirmation)
    relay=OutboxRelay(HotelSessions,broker)
    stopping=threading.Event()
    def relay_loop():
        while not stopping.is_set():
            try: relay.relay_once()
            except Exception as exc: print(f"outbox relay retry: {exc}")
            stopping.wait(.5)
    def email_loop():
        while not stopping.is_set():
            try: email_worker.process_once("email-worker-1",10,1000)
            except Exception as exc: print(f"email worker retry: {exc}")
    threading.Thread(target=relay_loop,name="outbox-relay",daemon=True).start()
    threading.Thread(target=email_loop,name="email-worker",daemon=True).start()

    own_writes=ReadYourWrites(lambda:datetime.now(timezone.utc),timedelta(seconds=5))
    def read_on(database,work):
        with Session(database) as session:
            store=PostgresReservationStore(session,rooms)
            service=BookingService(rooms,CountingReservationStore(store,stats),EmailNotificationSender())
            return work(service)
    def reads(wanted,work):
        if wanted==ReadFrom.REPLICA:
            try: return ReadAnswer(read_on(replica_engine,work),ReadFrom.REPLICA)
            except OperationalError as exc: print(f"Replica unavailable; reading primary: {exc}")
        return ReadAnswer(read_on(engine,work),ReadFrom.PRIMARY)

    def unit_of_work(work):
        with Session(engine) as session:
            transaction=session.begin()
            try:
                store=PostgresReservationStore(session,rooms)
                service=BookingService(rooms,store,EmailNotificationSender())
                result=work(service,PostgresIdempotencyStore(session))
                store.save_changes()
                should_commit = (200 <= result.status_code < 300) if isinstance(result,Response) else bool(result)
                if should_commit: transaction.commit()
                else: transaction.rollback()
                return result
            except Exception:
                if transaction.is_active: transaction.rollback()
                raise

    saga=PostgresSagaCoordinator(HotelSessions,PaymentSessions,rooms)
    saga.recover_unfinished()
    # Recovery may have confirmed bookings while the availability cache still held old keys.
    cache.invalidate()
    saga_booking=saga.book

    def version_updates(reservation_id,text_value,machine,based_on):
        with HotelSessions() as session, session.begin():
            return PostgresVersionStore(session).update_special_request(reservation_id,text_value,machine,based_on)

    try:
        app=create_app(rooms,unit_of_work,cache,stats,reads=reads,own_writes=own_writes,
                       version_updates=version_updates,saga_booking=saga_booking)
        uvicorn.run(app,host="localhost",port=int(os.getenv("HOTEL_PORT","5080")))
    finally:
        stopping.set()

if __name__ == "__main__":
    mode=sys.argv[1] if len(sys.argv)>1 else "api"
    if mode in ("demo", "--demo"): run_demo()
    elif mode in ("race", "--race"): run_race()
    else: run_api()
