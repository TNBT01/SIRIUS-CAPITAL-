from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, JSON_TYPE


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Company(Base):
    __tablename__ = "companies"

    isin: Mapped[str] = mapped_column(String(12), primary_key=True)
    legal_name: Mapped[str] = mapped_column(String(250), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class Instrument(Base):
    __tablename__ = "instruments"

    instrument_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    exchange: Mapped[str] = mapped_column(String(12), nullable=False)
    segment: Mapped[str] = mapped_column(String(24), nullable=False)
    instrument_type: Mapped[str] = mapped_column(String(16), nullable=False)
    trading_symbol: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(250), nullable=False)
    security_type: Mapped[str | None] = mapped_column(String(60))
    active_in_latest_master: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    symbol_history: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    instrument_master_object_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(40), nullable=False, default="upstox")
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class CollectionJob(Base):
    __tablename__ = "collection_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    adapter_family: Mapped[str] = mapped_column(String(30), nullable=False)
    operation: Mapped[str] = mapped_column(String(60), nullable=False)
    scope: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    requested_from_date: Mapped[date] = mapped_column(Date, nullable=False)
    requested_to_date: Mapped[date] = mapped_column(Date, nullable=False)
    latest_returned_candle_date: Mapped[date | None] = mapped_column(Date)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    lease_owner_id: Mapped[str | None] = mapped_column(String(36))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    output_refs: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    result_json: Mapped[dict | None] = mapped_column(JSON_TYPE)
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class FetchEvent(Base):
    __tablename__ = "fetch_events"
    __table_args__ = (Index("ix_fetch_source_attempted", "source", "attempted_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("collection_jobs.id"), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    adapter_family: Mapped[str] = mapped_column(String(30), nullable=False)
    operation: Mapped[str] = mapped_column(String(60), nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    requested_from_date: Mapped[date | None] = mapped_column(Date)
    requested_to_date: Mapped[date | None] = mapped_column(Date)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    http_status: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    response_sha256: Mapped[str | None] = mapped_column(String(64))
    body_snippet_sha256: Mapped[str | None] = mapped_column(String(64))
    response_object_hash: Mapped[str | None] = mapped_column(String(64))
    error_class: Mapped[str | None] = mapped_column(String(50))
    egress_profile_id: Mapped[str] = mapped_column(String(60), nullable=False)
    classification_evidence: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class SourceRateLock(Base):
    __tablename__ = "source_rate_locks"

    source: Mapped[str] = mapped_column(String(40), primary_key=True)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    transient_failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    failure_window_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    breaker_open_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    breaker_probe_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_lease_owner: Mapped[str | None] = mapped_column(String(36))
    request_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExchangeTradingCalendar(Base):
    __tablename__ = "exchange_trading_calendars"
    __table_args__ = (UniqueConstraint(
        "exchange", "segment", "calendar_year", "revision",
        name="uq_exchange_trading_calendar_revision",
    ),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    exchange: Mapped[str] = mapped_column(String(12), nullable=False)
    segment: Mapped[str] = mapped_column(String(24), nullable=False)
    calendar_year: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    calendar_type: Mapped[str] = mapped_column(String(16), nullable=False, default="trading")
    coverage_start: Mapped[date] = mapped_column(Date, nullable=False)
    coverage_end: Mapped[date] = mapped_column(Date, nullable=False)
    session_dates: Mapped[list] = mapped_column(JSON_TYPE, nullable=False)
    special_sessions: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    source_ref: Mapped[str] = mapped_column(Text, nullable=False)
    source_published_on: Mapped[date | None] = mapped_column(Date)
    schedule_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ResearchWatchlist(Base):
    __tablename__ = "research_watchlists"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    payload: Mapped[dict] = mapped_column(JSON_TYPE)


class DailyCollectionRun(Base):
    __tablename__ = "daily_collection_runs"
    __table_args__ = (UniqueConstraint("session_date", name="uq_daily_collection_session"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    step_checkpoints: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    summary_json: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    lease_owner_id: Mapped[str | None] = mapped_column(String(36))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class MarketCandleRaw(Base):
    __tablename__ = "market_candles_raw"
    __table_args__ = (
        UniqueConstraint("instrument_key", "timeframe", "candle_timestamp", "source", name="uq_raw_instrument_time_source"),
        Index("ix_raw_company_date", "company_isin", "candle_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False)
    instrument_key: Mapped[str] = mapped_column(ForeignKey("instruments.instrument_key"), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(12), nullable=False, default="1D")
    candle_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    candle_date: Mapped[date] = mapped_column(Date, nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric(30, 8), nullable=False)
    open_interest: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_response_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    instrument_master_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class CorporateAction(Base):
    __tablename__ = "corporate_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    event_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    raw_event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    event_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    ratio_raw: Mapped[str | None] = mapped_column(String(60))
    normalized_share_multiplier: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    ratio_convention: Mapped[str | None] = mapped_column(String(120))
    announcement_date: Mapped[date | None] = mapped_column(Date)
    ex_date: Mapped[date | None] = mapped_column(Date, index=True)
    record_date: Mapped[date | None] = mapped_column(Date)
    verification_state: Mapped[str] = mapped_column(String(24), nullable=False)
    raw_event: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    evidence_object_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    independent_evidence_object_hash: Mapped[str | None] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class CorporateActionReview(Base):
    __tablename__ = "corporate_action_reviews"
    __table_args__ = (
        UniqueConstraint("request_sha256", name="uq_corporate_action_review_request"),
        Index("ix_corporate_action_reviews_event_created", "corporate_action_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    corporate_action_id: Mapped[int] = mapped_column(ForeignKey("corporate_actions.id"), nullable=False)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    event_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(80), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    source_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    source_title: Mapped[str] = mapped_column(String(200), nullable=False)
    source_reference: Mapped[str] = mapped_column(String(500), nullable=False)
    published_date: Mapped[date | None] = mapped_column(Date)
    evidence_object_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_content_type: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    normalized_share_multiplier: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    ratio_convention: Mapped[str | None] = mapped_column(String(120))
    request_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class MarketCandleAdjusted(Base):
    __tablename__ = "market_candles_adjusted"
    __table_args__ = (
        UniqueConstraint(
            "instrument_key", "timeframe", "candle_timestamp", "source", "policy_version", "raw_series_input_hash",
            name="uq_adjusted_series_identity",
        ),
        Index("ix_adjusted_company_date", "company_isin", "candle_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False)
    instrument_key: Mapped[str] = mapped_column(ForeignKey("instruments.instrument_key"), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(12), nullable=False, default="1D")
    candle_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    candle_date: Mapped[date] = mapped_column(Date, nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric(30, 8), nullable=False)
    open_interest: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(60), nullable=False)
    policy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_series_input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    series_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    series_object_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    verification_state: Mapped[str] = mapped_column(String(24), nullable=False)
    corporate_actions_applied: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)


class CompanyDatasetReadiness(Base):
    __tablename__ = "company_dataset_readiness"
    __table_args__ = (UniqueConstraint("company_isin", "dataset_family", name="uq_company_dataset_readiness"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    dataset_family: Mapped[str] = mapped_column(String(48), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    missing_periods: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    requirement_policy_version: Mapped[str] = mapped_column(String(60), nullable=False)
    observed_coverage: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    calculated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class SourceDocument(Base):
    __tablename__ = "source_documents"
    __table_args__ = (
        UniqueConstraint("source", "source_document_id", "revision_identity", name="uq_source_document_revision"),
        Index("ix_source_documents_company_period", "company_isin", "period_end"),
        Index("ix_source_documents_content_hash", "content_sha256"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    collection_job_id: Mapped[str] = mapped_column(ForeignKey("collection_jobs.id"), nullable=False, index=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    exchange: Mapped[str] = mapped_column(String(12), nullable=False)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    source_document_id: Mapped[str] = mapped_column(String(240), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    document_type: Mapped[str] = mapped_column(String(60), nullable=False)
    reporting_period_label: Mapped[str] = mapped_column(String(40), nullable=False)
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    filing_date: Mapped[date] = mapped_column(Date, nullable=False)
    audited_status: Mapped[str] = mapped_column(String(24), nullable=False)
    accounting_basis: Mapped[str] = mapped_column(String(24), nullable=False)
    revision_identity: Mapped[str] = mapped_column(String(80), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(64), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    parse_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    parsed_object_hash: Mapped[str | None] = mapped_column(String(64))
    metadata_json: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class FinancialFact(Base):
    __tablename__ = "financial_facts"
    __table_args__ = (
        UniqueConstraint("fact_identity_hash", name="uq_financial_fact_identity"),
        Index("ix_financial_facts_company_period", "company_isin", "period_end"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_document_id: Mapped[str] = mapped_column(ForeignKey("source_documents.id"), nullable=False, index=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    fact_identity_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_label: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_metric_name: Mapped[str] = mapped_column(Text, nullable=False)
    xbrl_qname: Mapped[str] = mapped_column(String(250), nullable=False)
    context_ref: Mapped[str] = mapped_column(String(120), nullable=False)
    unit_ref: Mapped[str | None] = mapped_column(String(120))
    dimensions: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    value_raw: Mapped[str] = mapped_column(Text, nullable=False)
    numeric_value: Mapped[Decimal | None] = mapped_column(Numeric(50, 12))
    text_value: Mapped[str | None] = mapped_column(Text)
    unit: Mapped[str | None] = mapped_column(String(120))
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    accounting_basis: Mapped[str] = mapped_column(String(24), nullable=False)
    revision_identity: Mapped[str] = mapped_column(String(80), nullable=False)
    source_ref: Mapped[str] = mapped_column(Text, nullable=False)


class NormalizedFinancialRecord(Base):
    __tablename__ = "normalized_financial_records"
    __table_args__ = (
        Index("ix_normalized_financial_company_concept_period", "company_isin", "financial_concept", "period_end"),
        UniqueConstraint("source_identity_hash", name="uq_normalized_financial_source_identity"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_identity_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    financial_concept: Mapped[str] = mapped_column(String(120), nullable=False)
    original_concept: Mapped[str] = mapped_column(Text, nullable=False)
    original_value_raw: Mapped[str] = mapped_column(Text, nullable=False)
    original_numeric_value: Mapped[Decimal | None] = mapped_column(Numeric(50, 12))
    original_unit: Mapped[str | None] = mapped_column(String(120))
    scale_to_canonical: Mapped[Decimal | None] = mapped_column(Numeric(38, 12))
    canonical_value: Mapped[Decimal | None] = mapped_column(Numeric(50, 12))
    canonical_unit: Mapped[str | None] = mapped_column(String(32))
    currency: Mapped[str | None] = mapped_column(String(3))
    accounting_basis: Mapped[str] = mapped_column(String(24), nullable=False)
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    period_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_document_id: Mapped[str | None] = mapped_column(ForeignKey("source_documents.id"), index=True)
    source_fact_id: Mapped[int | None] = mapped_column(ForeignKey("financial_facts.id"), index=True)
    source_job_id: Mapped[str | None] = mapped_column(ForeignKey("collection_jobs.id"), index=True)
    source_evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_publication_date: Mapped[date | None] = mapped_column(Date)
    revision_identity: Mapped[str] = mapped_column(String(80), nullable=False)
    source_dimensions: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    validation_state: Mapped[str] = mapped_column(String(32), nullable=False)
    validation_issues: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    source_ref: Mapped[str] = mapped_column(Text, nullable=False)
    normalization_policy_version: Mapped[str] = mapped_column(String(60), nullable=False)


class FinancialReconciliation(Base):
    __tablename__ = "financial_reconciliations"
    __table_args__ = (
        UniqueConstraint("provider_record_id", "filing_record_id", "policy_version", name="uq_financial_reconciliation_pair"),
        Index("ix_financial_reconciliation_company", "company_isin", "comparison_status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    provider_record_id: Mapped[str] = mapped_column(ForeignKey("normalized_financial_records.id"), nullable=False)
    filing_record_id: Mapped[str] = mapped_column(ForeignKey("normalized_financial_records.id"), nullable=False)
    comparison_status: Mapped[str] = mapped_column(String(48), nullable=False)
    provider_value: Mapped[Decimal] = mapped_column(Numeric(50, 12), nullable=False)
    filing_value: Mapped[Decimal] = mapped_column(Numeric(50, 12), nullable=False)
    difference: Mapped[Decimal] = mapped_column(Numeric(50, 12), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(60), nullable=False)
    evidence_json: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    compared_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class NSEListingRegister(Base):
    __tablename__ = "nse_listing_registers"
    content_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)
    source_url: Mapped[str] = mapped_column(Text)
    listings: Mapped[dict] = mapped_column(JSON_TYPE)


class NSEReportImport(Base):
    __tablename__ = "nse_report_imports"

    archive_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    report_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(32), nullable=False)
    object_path: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    family_counts: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    member_inventory: Mapped[list] = mapped_column(JSON_TYPE, nullable=False)
    import_issues: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class NSEReportRow(Base):
    __tablename__ = "nse_report_rows"
    __table_args__ = (
        UniqueConstraint("archive_sha256", "family", "row_sha256", name="uq_nse_report_row_source_identity"),
        Index("ix_nse_report_row_company_family_date", "company_isin", "family", "report_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    archive_sha256: Mapped[str] = mapped_column(ForeignKey("nse_report_imports.archive_sha256"), nullable=False)
    report_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    family: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    row_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    company_isin: Mapped[str | None] = mapped_column(ForeignKey("companies.isin"), index=True)
    symbol: Mapped[str | None] = mapped_column(String(40))
    series: Mapped[str | None] = mapped_column(String(12))
    mapping_status: Mapped[str] = mapped_column(String(40), nullable=False)
    market_cap_inr: Mapped[Decimal | None] = mapped_column(Numeric(38, 4))
    market_cap_last_trade_date: Mapped[date | None] = mapped_column(Date)
    row_payload: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)


class TechnicalPatternResult(Base):
    __tablename__ = "technical_pattern_results"
    __table_args__ = (
        UniqueConstraint("identity_sha256", name="uq_technical_pattern_result_identity"),
        Index("ix_technical_pattern_company_asof", "company_isin", "as_of"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    identity_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False)
    pattern: Mapped[str] = mapped_column(String(24), nullable=False)
    variant: Mapped[str | None] = mapped_column(String(40))
    timeframe: Mapped[str] = mapped_column(String(12), nullable=False)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    state: Mapped[str] = mapped_column(String(40), nullable=False)
    rulebook_version: Mapped[str] = mapped_column(String(40), nullable=False)
    rulebook_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    input_series_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    pivot_known_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    evidence: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    production_qualification_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


RESEARCH_POLICY_INDEX = Index(
    "ix_technical_research_current",
    TechnicalPatternResult.company_isin, TechnicalPatternResult.pattern,
    TechnicalPatternResult.timeframe, TechnicalPatternResult.as_of.desc(),
    TechnicalPatternResult.detected_at.desc(), TechnicalPatternResult.identity_sha256.desc(),
    postgresql_where=TechnicalPatternResult.evidence["autonomous_research"]["policy_version"].as_string() == "autonomous_research_v1",
    postgresql_include=["id", "variant"],
).ddl_if(dialect="postgresql")


class DailyRunTechnicalDetection(Base):
    __tablename__ = "daily_run_technical_detections"

    daily_run_id: Mapped[str] = mapped_column(
        ForeignKey("daily_collection_runs.id"), primary_key=True,
    )
    detection_identity_sha256: Mapped[str] = mapped_column(
        ForeignKey("technical_pattern_results.identity_sha256"), primary_key=True,
    )
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ApprovalBatch(Base):
    __tablename__ = "approval_batches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)
    request_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(80), nullable=False)
    snapshot_json: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="prepared")
    decision: Mapped[str | None] = mapped_column(String(16))
    result_json: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalDecision(Base):
    __tablename__ = "approval_decisions"
    __table_args__ = (UniqueConstraint("batch_id", "company_isin", name="uq_approval_batch_company"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    batch_id: Mapped[str] = mapped_column(ForeignKey("approval_batches.id"), nullable=False, index=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(80), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    detection_refs: Mapped[list] = mapped_column(JSON_TYPE, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ApprovalDecisionDetection(Base):
    __tablename__ = "approval_decision_detections"

    detection_identity: Mapped[str] = mapped_column(
        ForeignKey("technical_pattern_results.identity_sha256"), primary_key=True,
    )
    decision_id: Mapped[str] = mapped_column(ForeignKey("approval_decisions.id"), nullable=False, index=True)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class FundamentalEvaluation(Base):
    __tablename__ = "fundamental_evaluations"
    __table_args__ = (
        UniqueConstraint("evaluation_key", name="uq_fundamental_evaluation_key"),
        Index("ix_fundamental_evaluations_company_created", "company_isin", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    evaluation_key: Mapped[str] = mapped_column(String(64), nullable=False)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    accounting_basis: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    calculation_policy_version: Mapped[str] = mapped_column(String(60), nullable=False)
    input_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    input_record_ids: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    approval_detection_ids: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    result_json: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ManagementGuidanceClaim(Base):
    __tablename__ = "management_guidance_claims"
    __table_args__ = (
        UniqueConstraint("claim_identity_sha256", name="uq_management_guidance_claim_identity"),
        Index("ix_management_guidance_claim_company_target", "company_isin", "target_period_end"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    claim_identity_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    source_document_id: Mapped[str] = mapped_column(ForeignKey("source_documents.id"), nullable=False, index=True)
    source_evidence_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_quote: Mapped[str] = mapped_column(Text, nullable=False)
    source_location: Mapped[str] = mapped_column(String(250), nullable=False)
    metric_concept: Mapped[str] = mapped_column(String(60), nullable=False)
    comparison_operator: Mapped[str] = mapped_column(String(16), nullable=False)
    target_value: Mapped[Decimal | None] = mapped_column(Numeric(50, 12))
    target_upper_value: Mapped[Decimal | None] = mapped_column(Numeric(50, 12))
    canonical_unit: Mapped[str] = mapped_column(String(24), nullable=False)
    accounting_basis: Mapped[str] = mapped_column(String(24), nullable=False)
    baseline_period_start: Mapped[date | None] = mapped_column(Date)
    baseline_period_end: Mapped[date | None] = mapped_column(Date)
    target_period_start: Mapped[date] = mapped_column(Date, nullable=False)
    target_period_end: Mapped[date] = mapped_column(Date, nullable=False)
    target_period_type: Mapped[str] = mapped_column(String(16), nullable=False)
    guidance_change: Mapped[str] = mapped_column(String(16), nullable=False)
    assumptions: Mapped[str | None] = mapped_column(Text)
    supersedes_claim_id: Mapped[str | None] = mapped_column(ForeignKey("management_guidance_claims.id"), index=True)
    actor_id: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ManagementGuidanceResolution(Base):
    __tablename__ = "management_guidance_resolutions"
    __table_args__ = (
        UniqueConstraint("resolution_key", name="uq_management_guidance_resolution_key"),
        Index("ix_management_guidance_resolution_claim_evaluated", "claim_id", "evaluated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    resolution_key: Mapped[str] = mapped_column(String(64), nullable=False)
    claim_id: Mapped[str] = mapped_column(ForeignKey("management_guidance_claims.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    actual_value: Mapped[Decimal | None] = mapped_column(Numeric(50, 12))
    actual_record_ids: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    actual_evidence: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    policy_version: Mapped[str] = mapped_column(String(60), nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class OutcomeObservation(Base):
    __tablename__ = "outcome_observations"
    __table_args__ = (
        UniqueConstraint("observation_key", name="uq_outcome_observation_key"),
        Index("ix_outcome_observations_company_decision", "company_isin", "decision_date"),
        Index("ix_outcome_observations_episode_policy", "episode_key", "policy_sha256"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    observation_key: Mapped[str] = mapped_column(String(64), nullable=False)
    episode_key: Mapped[str] = mapped_column(String(64), nullable=False)
    company_isin: Mapped[str] = mapped_column(ForeignKey("companies.isin"), nullable=False, index=True)
    anchor_detection_identity: Mapped[str] = mapped_column(
        ForeignKey("technical_pattern_results.identity_sha256"), nullable=False, index=True,
    )
    decision_date: Mapped[date] = mapped_column(Date, nullable=False)
    entry_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(60), nullable=False)
    policy_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    round_trip_cost_bps: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    round_trip_slippage_bps: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    input_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    input_candle_ids: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    detection_identities: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    pattern_tags: Mapped[list] = mapped_column(JSON_TYPE, nullable=False, default=list)
    result_json: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class OutcomeResearchRun(Base):
    __tablename__ = "outcome_research_runs"
    __table_args__ = (
        UniqueConstraint("run_key", name="uq_outcome_research_run_key"),
        Index("ix_outcome_research_runs_created", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_key: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    development_end: Mapped[date] = mapped_column(Date, nullable=False)
    calibration_end: Mapped[date] = mapped_column(Date, nullable=False)
    test_end: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    input_observation_keys: Mapped[list] = mapped_column(JSON_TYPE, nullable=False)
    partition_observation_keys: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    result_json: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    current_operation: Mapped[str | None] = mapped_column(String(80))
    last_completed_operation: Mapped[str | None] = mapped_column(String(80))
    last_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_class: Mapped[str | None] = mapped_column(String(80))
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
