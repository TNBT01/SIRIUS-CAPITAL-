from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class InstrumentRecord(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    isin: str
    exchange: str
    segment: str
    instrument_type: str
    instrument_key: str
    trading_symbol: str
    name: str
    security_type: str | None = None


class Candle(BaseModel):
    timestamp: datetime
    candle_date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    open_interest: Decimal | None = None

    @model_validator(mode="after")
    def validate_ohlcv(self):
        prices = (self.open, self.high, self.low, self.close)
        if any(not value.is_finite() or value <= 0 for value in prices):
            raise ValueError("OHLC prices must be finite and positive")
        if self.high < max(self.open, self.close, self.low) or self.low > min(self.open, self.close, self.high):
            raise ValueError("OHLC values are inconsistent")
        if not self.volume.is_finite() or self.volume < 0:
            raise ValueError("volume must be finite and non-negative")
        if self.open_interest is not None and (not self.open_interest.is_finite() or self.open_interest < 0):
            raise ValueError("open interest must be finite and non-negative")
        return self


class CandleRequest(BaseModel):
    instrument_key: str
    from_date: date
    to_date: date
    unit: Literal["days"] = "days"
    interval: Literal[1] = 1


class InstrumentRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exchanges: list[Literal["NSE", "BSE"]] = Field(default_factory=lambda: ["NSE", "BSE"], min_length=1)


class DailyCandleCollectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exchange: Literal["NSE", "BSE"]
    from_date: date
    to_date: date


class UniverseCandleBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    company_isins: list[str] = Field(min_length=1, max_length=500)
    exchange: Literal["NSE", "BSE"]
    from_date: date | None = None
    to_date: date


class UniverseSeedCompany(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    company_isin: str = Field(min_length=12, max_length=12, pattern=r"^[A-Za-z]{2}[A-Za-z0-9]{10}$")
    legal_name: str = Field(min_length=1, max_length=250)


class UniverseSeedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["nse", "bse", "upstox", "caller_supplied"]
    source_url: HttpUrl
    exchanges: list[Literal["NSE", "BSE"]] = Field(default_factory=lambda: ["NSE", "BSE"], min_length=1)
    companies: list[UniverseSeedCompany] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_source_url(self):
        parsed = urlsplit(str(self.source_url))
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("source_url must be a public HTTPS URL without credentials, query, or fragment")
        return self


class FinancialBasisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accounting_basis: Literal["standalone", "consolidated"] = "consolidated"


class FundamentalEvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accounting_basis: Literal["standalone", "consolidated"] = "consolidated"


class GuidanceClaimCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_document_id: str = Field(min_length=36, max_length=36)
    source_quote: str = Field(min_length=12, max_length=2000)
    source_location: str = Field(min_length=1, max_length=250)
    metric_concept: Literal[
        "revenue_growth_pct", "profit_growth_pct", "eps_growth_pct",
        "revenue_amount_inr", "profit_attributable_to_parent_inr", "eps_basic",
    ]
    comparison_operator: Literal["minimum", "maximum", "range", "exact"]
    target_value: Decimal | None = None
    target_upper_value: Decimal | None = None
    accounting_basis: Literal["standalone", "consolidated"]
    baseline_period_start: date | None = None
    baseline_period_end: date | None = None
    target_period_start: date
    target_period_end: date
    target_period_type: Literal["quarterly", "annual"]
    guidance_change: Literal["new", "maintained", "raised", "reduced", "withdrawn"]
    assumptions: str | None = Field(default=None, max_length=2000)
    supersedes_claim_id: str | None = Field(default=None, min_length=36, max_length=36)

    @model_validator(mode="after")
    def validate_claim(self):
        if self.target_period_end < self.target_period_start:
            raise ValueError("target period end must not precede its start")
        is_growth = self.metric_concept in {"revenue_growth_pct", "profit_growth_pct", "eps_growth_pct"}
        if is_growth:
            if self.baseline_period_start is None or self.baseline_period_end is None:
                raise ValueError("growth claims require an explicit baseline period")
            if self.baseline_period_end < self.baseline_period_start:
                raise ValueError("baseline period end must not precede its start")
            if self.baseline_period_end >= self.target_period_start:
                raise ValueError("growth baseline must end before the target period begins")
        elif self.baseline_period_start is not None or self.baseline_period_end is not None:
            raise ValueError("baseline periods apply only to growth claims")
        if self.guidance_change == "withdrawn":
            if not self.supersedes_claim_id or self.target_value is not None or self.target_upper_value is not None:
                raise ValueError("withdrawn guidance must reference a prior claim and have no target values")
            return self
        if self.target_value is None or not self.target_value.is_finite():
            raise ValueError("guidance claim requires a finite target value")
        if self.comparison_operator == "range":
            if self.target_upper_value is None or not self.target_upper_value.is_finite() or self.target_upper_value <= self.target_value:
                raise ValueError("range guidance requires an upper target greater than its lower target")
        elif self.target_upper_value is not None:
            raise ValueError("upper target is supported only for range guidance")
        if self.guidance_change == "new" and self.supersedes_claim_id:
            raise ValueError("new guidance cannot supersede an earlier claim")
        if self.guidance_change != "new" and not self.supersedes_claim_id:
            raise ValueError("revised or maintained guidance must identify its earlier claim")
        return self


class OutcomeObservationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    round_trip_cost_bps: Decimal = Field(ge=0)
    round_trip_slippage_bps: Decimal = Field(ge=0)

    @model_validator(mode="after")
    def validate_costs(self):
        if not self.round_trip_cost_bps.is_finite() or not self.round_trip_slippage_bps.is_finite():
            raise ValueError("round-trip cost and slippage must be finite")
        if any(value.as_tuple().exponent < -8 for value in (
            self.round_trip_cost_bps, self.round_trip_slippage_bps,
        )):
            raise ValueError("round-trip assumptions support at most 8 decimal places")
        return self


class OutcomeResearchRunRequest(OutcomeObservationRequest):
    development_end: date
    calibration_end: date
    test_end: date

    @model_validator(mode="after")
    def validate_chronological_cutoffs(self):
        if not self.development_end < self.calibration_end < self.test_end:
            raise ValueError("development_end, calibration_end and test_end must be strictly chronological")
        if self.test_end > date.today():
            raise ValueError("test_end cannot be in the future")
        return self


class ReadinessCalculateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_version: Literal["readiness_v2"] = "readiness_v2"
    exchange: Literal["NSE", "BSE"] | None = None
    timeframe: Literal["1D", "1W"] = "1D"
    lookback_bars: int | None = Field(default=None, ge=1, le=300)
    max_age_days: int | None = Field(default=None, ge=0, le=3650)
    profile_max_age_days: int | None = Field(default=None, ge=0, le=3650)
    expected_periods: dict[str, list[str]] = Field(default_factory=dict)


class ApprovalSnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: UUID
    as_of: date | None = None
    selected_company_isins: list[str] | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def normalize_selection(self):
        if self.selected_company_isins is not None:
            normalized = [value.strip().upper() for value in self.selected_company_isins]
            if any(not value.isascii() or len(value) != 12 or not value[:2].isalpha()
                   or not value[2:].isalnum() for value in normalized):
                raise ValueError("selected company ISINs must be 12-character alphanumeric identifiers")
            self.selected_company_isins = sorted(set(normalized))
        return self


class ApprovalCommitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected", "deferred"]
    confirmed: bool = False
    expected_company_count: int = Field(ge=0, le=500)
    reason: str | None = Field(default=None, max_length=1000)


class NSEFilingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    company_isin: str
    company_name: str
    source_url: str
    reporting_period_label: str
    period_start: date | None = None
    period_end: date
    filing_date: date
    audited_status: Literal["audited", "unaudited"]
    accounting_basis: Literal["standalone", "consolidated"]
    revision_identity: str = "original"


class CorporateActionEvent(BaseModel):
    event_fingerprint: str
    raw_event_type: str
    event_type: str
    ratio_raw: str | None = None
    share_multiplier: Decimal | None = None
    ratio_convention: str | None = None
    announcement_date: date | None = None
    ex_date: date | None = None
    record_date: date | None = None
    verification_state: Literal["verified", "not_applicable", "needs_review"]
    raw_event: dict[str, Any]


class CorporateActionReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Literal["verify", "reject", "defer"]
    confirmed: bool = False
    source_kind: Literal["nse", "bse", "issuer", "other_official"]
    source_title: str = Field(min_length=1, max_length=200)
    source_reference: str = Field(min_length=1, max_length=500)
    published_date: date | None = None
    reason: str | None = Field(default=None, max_length=1000)
    share_multiplier: Decimal | None = None
    ratio_convention: str | None = Field(default=None, max_length=120)


class ValidationCheck(BaseModel):
    name: str
    status: Literal["passed", "failed", "not_verifiable", "needs_review"]
    blocking: bool
    details: dict[str, Any] = Field(default_factory=dict)


class ValidationOutput(BaseModel):
    status: Literal["passed", "failed", "needs_review"]
    checks: list[ValidationCheck]


class Stage0Report(BaseModel):
    run_id: str
    job_id: str
    status: Literal["completed", "completed_with_issues", "failed"]
    live_upstox_run: bool
    company: dict[str, Any]
    requested_window: dict[str, str]
    latest_returned_candle_date: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    objects: dict[str, Any] = Field(default_factory=dict)
    corporate_actions: list[dict[str, Any]] = Field(default_factory=list)
    validation: ValidationOutput
    readiness: list[dict[str, Any]] = Field(default_factory=list)
    blocker: dict[str, str] | None = None
    created_at: datetime
    test_evidence: dict[str, Any] = Field(default_factory=lambda: {"fixture_tests": "See docs/PHASE0_RUN_REPORT.md; fixtures do not satisfy live validation."})


