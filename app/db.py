from collections.abc import Generator

from sqlalchemy import JSON, inspect, create_engine, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


def make_engine(database_url: str | None = None):
    return create_engine(database_url or get_settings().database_url, pool_pre_ping=True)


def make_session_factory(engine=None):
    return sessionmaker(bind=engine or make_engine(), autoflush=False, expire_on_commit=False)


engine = make_engine()
SessionLocal = make_session_factory(engine)


def init_db() -> None:
    _initialize_database(engine, SessionLocal)


def _initialize_database(bind, session_factory) -> None:
    from app import models  # noqa: F401

    def initialize():
        Base.metadata.create_all(bind=bind)
        ensure_research_policy_index(bind)
        ensure_job_lease_columns(bind)
        ensure_source_circuit_columns(bind)
        ensure_nse_report_row_columns(bind)
        ensure_corporate_action_review_columns(bind)
        from app.services.exchange_calendar import seed_nse_calendars

        with session_factory() as session:
            seed_nse_calendars(session)
            session.commit()

    if bind.dialect.name != "postgresql":
        initialize()
        return

    # API and worker startup both run DDL; serialize their complete initialization sequence.
    lock_id = 0x534952495553
    with bind.connect() as lock_connection:
        lock_connection.execute(text("SELECT pg_advisory_lock(:lock_id)"), {"lock_id": lock_id})
        lock_connection.commit()
        try:
            initialize()
        finally:
            lock_connection.execute(text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": lock_id})
            lock_connection.commit()


def ensure_research_policy_index(bind):
    if bind.dialect.name != "postgresql":
        return
    from app.models import RESEARCH_POLICY_INDEX
    RESEARCH_POLICY_INDEX.create(bind, checkfirst=True)


def ensure_source_circuit_columns(bind) -> None:
    columns = {
        "transient_failure_count": "INTEGER NOT NULL DEFAULT 0",
        "failure_window_started_at": "TIMESTAMP WITH TIME ZONE" if bind.dialect.name == "postgresql" else "DATETIME",
        "breaker_open_until": "TIMESTAMP WITH TIME ZONE" if bind.dialect.name == "postgresql" else "DATETIME",
        "breaker_probe_until": "TIMESTAMP WITH TIME ZONE" if bind.dialect.name == "postgresql" else "DATETIME",
        "request_lease_owner": "VARCHAR(36)",
        "request_lease_until": "TIMESTAMP WITH TIME ZONE" if bind.dialect.name == "postgresql" else "DATETIME",
    }
    if bind.dialect.name == "postgresql":
        with bind.begin() as connection:
            for name, type_sql in columns.items():
                connection.exec_driver_sql(
                    f"ALTER TABLE source_rate_locks ADD COLUMN IF NOT EXISTS {name} {type_sql}"
                )
        return

    with bind.begin() as connection:
        existing = {column["name"] for column in inspect(connection).get_columns("source_rate_locks")}
        for name, type_sql in columns.items():
            if name not in existing:
                connection.exec_driver_sql(f"ALTER TABLE source_rate_locks ADD COLUMN {name} {type_sql}")


def ensure_job_lease_columns(bind) -> None:
    columns = {
        "lease_owner_id": "VARCHAR(36)",
        "lease_expires_at": "TIMESTAMP WITH TIME ZONE" if bind.dialect.name == "postgresql" else "DATETIME",
    }
    if bind.dialect.name == "postgresql":
        with bind.begin() as connection:
            for name, type_sql in columns.items():
                connection.exec_driver_sql(
                    f"ALTER TABLE collection_jobs ADD COLUMN IF NOT EXISTS {name} {type_sql}"
                )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_collection_jobs_lease_expires_at "
                "ON collection_jobs (lease_expires_at)"
            )
        return

    with bind.begin() as connection:
        existing = {column["name"] for column in inspect(connection).get_columns("collection_jobs")}
        for name, type_sql in columns.items():
            if name not in existing:
                connection.exec_driver_sql(f"ALTER TABLE collection_jobs ADD COLUMN {name} {type_sql}")
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_collection_jobs_lease_expires_at "
            "ON collection_jobs (lease_expires_at)"
        )


def ensure_nse_report_row_columns(bind) -> None:
    if bind.dialect.name == "postgresql":
        with bind.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE nse_report_rows ADD COLUMN IF NOT EXISTS market_cap_last_trade_date DATE"
            )
        return
    with bind.begin() as connection:
        existing = {column["name"] for column in inspect(connection).get_columns("nse_report_rows")}
        if "market_cap_last_trade_date" not in existing:
            connection.exec_driver_sql("ALTER TABLE nse_report_rows ADD COLUMN market_cap_last_trade_date DATE")


def ensure_corporate_action_review_columns(bind) -> None:
    if bind.dialect.name == "postgresql":
        with bind.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE corporate_actions ADD COLUMN IF NOT EXISTS independent_evidence_object_hash VARCHAR(64)"
            )
        return
    with bind.begin() as connection:
        existing = {column["name"] for column in inspect(connection).get_columns("corporate_actions")}
        if "independent_evidence_object_hash" not in existing:
            connection.exec_driver_sql(
                "ALTER TABLE corporate_actions ADD COLUMN independent_evidence_object_hash VARCHAR(64)"
            )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

