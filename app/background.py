"""Standby scheduler for Windows sessions with the web application closed."""

import logging
import time

from app import alerts, jobs, matching, model_api
from app.db import connect


def api_active(db):
    with db.transaction():
        return not db.execute(
            "SELECT pg_try_advisory_xact_lock(%s) AS free", (jobs.API_MARKER,)
        ).fetchone()["free"]


class Handoff:
    def __init__(self, db):
        self.db = db

    def is_set(self):
        return api_active(self.db)


def cycle(db):
    if api_active(db):
        return False
    # The API may have changed the provider or revoked cloud access before exiting.
    with model_api.lock:
        model_api.profiles, model_api.selected = model_api.load()
    jobs.update_if_due()
    if api_active(db):
        return False
    matching.wake.set()
    matching.worker(Handoff(db), once=True)
    if not api_active(db):
        alerts.tick()
    return True


def main():
    with connect() as db:
        if not db.execute("SELECT pg_try_advisory_lock(7623703) AS free").fetchone()["free"]:
            return
        while True:
            try:
                cycle(db)
            except Exception as exc:
                logging.getLogger(__name__).warning("Scheduler error: %s", type(exc).__name__)
                if db.closed:
                    raise
            time.sleep(60)


if __name__ == "__main__":
    main()
