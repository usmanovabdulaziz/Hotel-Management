"""P12b two-phase commit coordinator for the hotel and payments databases."""
from __future__ import annotations

import os
import re
from sqlalchemy import text

class PrepareRejected(Exception):
    """At least one participant voted no; the durable decision is abort."""

class DecisionLogUnavailable(Exception):
    """The coordinator could not durably record a decision; prepared work may remain."""


_GID = re.compile(r"^[a-zA-Z0-9_-]{1,180}$")


def _gid(value: str) -> str:
    if not _GID.fullmatch(value):
        raise ValueError("Unsafe prepared transaction id")
    return value


class TwoPhaseCommit:
    """Coordinates two SQLAlchemy Sessions using PostgreSQL prepared transactions.

    The decision is durably committed in the hotel database before either participant
    receives COMMIT PREPARED. After that point recovery must always commit, never abort.
    """
    def __init__(self, hotel_engine, payments_engine) -> None:
        self.hotel_engine = hotel_engine
        self.payments_engine = payments_engine

    @staticmethod
    def _prepare(session, gid: str) -> None:
        session.execute(text(f"PREPARE TRANSACTION '{_gid(gid)}'"))

    @staticmethod
    def _finish(engine, gid: str, decision: str) -> None:
        gid = _gid(gid)
        if decision not in {"COMMIT", "ROLLBACK"}:
            raise ValueError("Invalid prepared transaction decision")
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql(f"{decision} PREPARED '{gid}'")

    def _write_decision(self, reservation_id: str, decision: str) -> None:
        with self.hotel_engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO decisions (reservation_id, decision)
                       VALUES (:reservation_id, :decision)
                       ON CONFLICT (reservation_id) DO UPDATE SET decision = EXCLUDED.decision,
                         decided_at = now()"""),
                {"reservation_id": reservation_id, "decision": decision},
            )

    def commit(self, reservation_id: str, hotel_session, payments_session) -> None:
        booking_gid = f"booking-{reservation_id}"
        payment_gid = f"payment-{reservation_id}"
        # Include every participant we ask, not only confirmed replies. A connection
        # can disappear after PostgreSQL prepared the transaction but before the reply
        # reached us; ROLLBACK PREPARED is safe to attempt for either GID.
        asked: list[tuple[object, str]] = [
            (self.hotel_engine, booking_gid),
            (self.payments_engine, payment_gid),
        ]
        try:
            self._prepare(hotel_session, booking_gid)
            self._prepare(payments_session, payment_gid)
        except Exception as prepare_error:
            # A failed PREPARE is a no vote. Record abort first; if the decision log
            # cannot be written, leave promises prepared rather than guessing.
            try:
                self._write_decision(reservation_id, "abort")
            except Exception as decision_error:
                raise DecisionLogUnavailable(
                    "Could not record abort; inspect decisions and pg_prepared_xacts."
                ) from decision_error
            for engine, gid in reversed(asked):
                try:
                    self._finish(engine, gid, "ROLLBACK")
                except Exception as recovery_error:
                    print(f"MANUAL RECOVERY REQUIRED: ROLLBACK PREPARED {gid}: {recovery_error}", flush=True)
            raise PrepareRejected("A participant could not prepare the booking.") from prepare_error

        # If this fails or its outcome is unknown, leave both prepared. Never guess.
        try:
            self._write_decision(reservation_id, "commit")
        except Exception as decision_error:
            raise DecisionLogUnavailable(
                "Could not record commit; both prepared transactions may need manual recovery."
            ) from decision_error

        # Deliberate crash hook for P12b Step 5. No finally/rollback can run after os._exit.
        if os.getenv("HOTEL_CRASH_BETWEEN_PHASES") == "1":
            print(
                f"HOTEL_CRASH_BETWEEN_PHASES: {booking_gid} and {payment_gid} are prepared; "
                "the commit decision is durable; stopping before either database is told.",
                flush=True,
            )
            os._exit(1)

        # The decision is durable. Failures here are recoverable by COMMIT PREPARED later;
        # they must never be converted into rollback.
        for engine, gid in asked:
            try:
                self._finish(engine, gid, "COMMIT")
            except Exception as error:
                print(
                    f"COMMIT DECIDED; MANUAL RECOVERY REQUIRED: COMMIT PREPARED {gid}: {error}",
                    flush=True,
                )
