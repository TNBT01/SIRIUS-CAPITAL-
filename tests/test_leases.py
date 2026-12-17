from datetime import datetime, timedelta, timezone
from app.models import CollectionJob, Company
from app.services.leases import renew_owned_lease


def test_lease_renewal_requires_live_original_owner(db):
    now = datetime.now(timezone.utc)
    db.add(Company(isin="TEST", legal_name="Test"))
    db.flush()
    job = CollectionJob(id="lease-test", idempotency_key="lease-test", company_isin="TEST",
        source="issuer", adapter_family="filing", operation="extract_discovered_filing", scope={}, requested_from_date=now.date(), requested_to_date=now.date(),
        status="running", attempts=1, output_refs={}, lease_owner_id="owner",
        lease_expires_at=now + timedelta(seconds=60))
    db.add(job)
    db.commit()
    assert not renew_owned_lease(db, CollectionJob, job.id, "other", 300)
    assert renew_owned_lease(db, CollectionJob, job.id, "owner", 300)
    job.lease_expires_at = now - timedelta(seconds=1)
    db.commit()
    assert not renew_owned_lease(db, CollectionJob, job.id, "owner", 300)
    job.lease_expires_at = now + timedelta(seconds=60)
    job.status = "completed"
    db.commit()
    assert not renew_owned_lease(db, CollectionJob, job.id, "owner", 300)
