"""Keep long operations leased only while their original ownership remains valid."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from sqlalchemy import update
from sqlalchemy.orm import Session


def renew_owned_lease(db, model, identity, owner, seconds):
    now = datetime.now(timezone.utc)
    result = db.execute(update(model).where(
        model.id == identity, model.status == "running",
        model.lease_owner_id == owner, model.lease_expires_at > now,
    ).values(lease_expires_at=now + timedelta(seconds=seconds)).execution_options(synchronize_session=False))
    db.commit()
    return result.rowcount == 1


@contextmanager
def maintain_lease(db, model, identity, owner, seconds):
    stop = Event()
    engine = db.get_bind()
    def renew():
        while not stop.wait(min(30, seconds / 3)):
            try:
                with Session(engine) as session:
                    if not renew_owned_lease(session, model, identity, owner, seconds):
                        return
            except Exception:
                # Database outages never authorize revival; normal lease checks still guard writes.
                return
    thread = Thread(target=renew, daemon=True, name="owned-job-lease")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)
