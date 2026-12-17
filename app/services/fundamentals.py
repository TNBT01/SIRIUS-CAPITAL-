import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select

from app.adapters.registry import create_adapter
from app.config import get_settings
from app.core.dates import IST
from app.core.errors import DataValidationError, Phase0Error
from app.models import CollectionJob, Company
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.financial_normalization import normalize_upstox_income_statement
from app.services.instruments import (
    _InstrumentJobLeaseLost,
    _insert_for_dialect,
    _lock_active_job_lease,
    verified_payload_bytes,
)


QUARTERLY_INCOME_STATEMENT_OPERATION = "collect_quarterly_income_statement"
ANNUAL_INCOME_STATEMENT_OPERATION = "collect_annual_income_statement"
COMPANY_PROFILE_OPERATION = "collect_company_profile"
CASH_FLOW_OPERATION = "collect_cash_flow"
BALANCE_SHEET_OPERATION = "collect_balance_sheet"
SHARE_HOLDINGS_OPERATION = "collect_share_holdings"
FUNDAMENTAL_FETCH_OPERATIONS = {
    QUARTERLY_INCOME_STATEMENT_OPERATION: "income_statement",
    ANNUAL_INCOME_STATEMENT_OPERATION: "income_statement",
    COMPANY_PROFILE_OPERATION: "company_profile",
    CASH_FLOW_OPERATION: "cash_flow",
    BALANCE_SHEET_OPERATION: "balance_sheet",
    SHARE_HOLDINGS_OPERATION: "share_holdings",
}


@dataclass(frozen=True)
class FundamentalRunResult:
    status: str
    job_id: str
    error_code: str | None = None


def enqueue_quarterly_income_statement(db, *, company_isin: str, accounting_basis: str, now=None) -> dict:
    return _enqueue_fundamental_job(
        db, company_isin=company_isin, accounting_basis=accounting_basis,
        operation=QUARTERLY_INCOME_STATEMENT_OPERATION, period_scope={"time_period": "quarterly"}, now=now,
    )


def enqueue_annual_income_statement(db, *, company_isin: str, accounting_basis: str, now=None) -> dict:
    return _enqueue_fundamental_job(
        db, company_isin=company_isin, accounting_basis=accounting_basis,
        operation=ANNUAL_INCOME_STATEMENT_OPERATION, period_scope={"time_period": "yearly"}, now=now,
    )


def enqueue_company_profile(db, *, company_isin: str, now=None) -> dict:
    return _enqueue_fundamental_job(
        db, company_isin=company_isin, accounting_basis=None,
        operation=COMPANY_PROFILE_OPERATION, period_scope={}, full_statement=False, now=now,
    )


def enqueue_cash_flow(db, *, company_isin: str, accounting_basis: str, now=None) -> dict:
    return _enqueue_fundamental_job(
        db, company_isin=company_isin, accounting_basis=accounting_basis,
        operation=CASH_FLOW_OPERATION, period_scope={}, now=now,
    )


def enqueue_balance_sheet(db, *, company_isin: str, accounting_basis: str, now=None) -> dict:
    return _enqueue_fundamental_job(
        db, company_isin=company_isin, accounting_basis=accounting_basis,
        operation=BALANCE_SHEET_OPERATION, period_scope={}, now=now,
    )


def enqueue_share_holdings(db, *, company_isin: str, now=None) -> dict:
    return _enqueue_fundamental_job(
        db, company_isin=company_isin, accounting_basis=None,
        operation=SHARE_HOLDINGS_OPERATION, period_scope={}, full_statement=False, now=now,
    )


def _enqueue_fundamental_job(
    db, *, company_isin: str, accounting_basis: str | None, operation: str,
    period_scope: dict, now, full_statement=True,
):
    company_isin = company_isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise DataValidationError("Company must exist before financial statement collection")
    if accounting_basis is not None and accounting_basis not in {"standalone", "consolidated"}:
        raise DataValidationError("Financial statement basis must be standalone or consolidated")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("enqueue timestamp must be timezone-aware")
    requested_on = now.astimezone(IST).date()
    scope = {
        "company_isin": company_isin,
        "full_statement": full_statement,
        "requested_on": requested_on.isoformat(),
        **period_scope,
    }
    if accounting_basis is not None:
        scope["accounting_basis"] = accounting_basis
    idempotency_key = digest_bytes(canonical_json_bytes({
        "source": "upstox", "adapter_family": "market_data",
        "operation": operation, **scope,
    }))
    db.execute(_insert_for_dialect(db, CollectionJob.__table__).values(
        id=str(uuid.uuid4()),
        idempotency_key=idempotency_key,
        company_isin=company_isin,
        source="upstox",
        adapter_family="market_data",
        operation=operation,
        scope=scope,
        requested_from_date=requested_on,
        requested_to_date=requested_on,
        status="queued",
        output_refs={},
        attempts=0,
    ).on_conflict_do_nothing(index_elements=[CollectionJob.__table__.c.idempotency_key]))
    db.commit()
    job = db.scalar(select(CollectionJob).where(CollectionJob.idempotency_key == idempotency_key))
    if job is None:
        raise DataValidationError("Financial statement job could not be read after insertion")
    return {"job_id": job.id, "status": job.status, "error_code": job.error_code}


async def process_claimed_fundamental_collection(db, store, job, adapter=None) -> FundamentalRunResult:
    owner_id = job.lease_owner_id
    try:
        scope = job.scope if isinstance(job.scope, dict) else {}
        basis = scope.get("accounting_basis")
        kind = FUNDAMENTAL_FETCH_OPERATIONS.get(job.operation)
        basis_required = job.operation in {
            QUARTERLY_INCOME_STATEMENT_OPERATION, ANNUAL_INCOME_STATEMENT_OPERATION,
            CASH_FLOW_OPERATION, BALANCE_SHEET_OPERATION,
        }
        statement_required = basis_required
        income_period = {
            QUARTERLY_INCOME_STATEMENT_OPERATION: "quarterly",
            ANNUAL_INCOME_STATEMENT_OPERATION: "yearly",
        }.get(job.operation)
        if ((job.adapter_family, job.source) != ("market_data", "upstox") or kind is None
                or scope.get("company_isin") != job.company_isin
                or scope.get("full_statement") is not statement_required
                or (basis_required and basis not in {"standalone", "consolidated"})
                or (not basis_required and "accounting_basis" in scope)
                or (income_period is not None and scope.get("time_period") != income_period)
                or (income_period is None and "time_period" in scope)):
            raise DataValidationError("Financial statement job identity or scope is invalid")
        if db.get(Company, job.company_isin) is None:
            raise DataValidationError("Financial statement company no longer exists")
        _lock_active_job_lease(db, job.id, owner_id)
        db.commit()
        adapter = adapter or create_adapter("market_data", "upstox", store=store, settings=get_settings())
        fetch = getattr(adapter, f"fetch_{kind}")
        if income_period is not None:
            payload = await fetch(db, job.id, job.company_isin,
                                  accounting_basis=basis, time_period=income_period)
        elif basis_required:
            payload = await fetch(db, job.id, job.company_isin, accounting_basis=basis)
        else:
            payload = await fetch(db, job.id, job.company_isin)
        body = verified_payload_bytes(payload, store)

        job = _lock_active_job_lease(db, job.id, owner_id)
        raw_key = f"{kind}_raw"
        job.output_refs = {**(job.output_refs or {}), raw_key: payload.object_ref.sha256}
        db.commit()

        if kind == "income_statement":
            periods, annual_periods, issues = _summarize_income_statement(body, basis, income_period)
            period_data = {
                "time_period": income_period,
                ("quarterly_periods" if income_period == "quarterly" else "annual_periods"): periods,
                "full_statement_period_basis": "annual",
                "annual_full_statement_periods": annual_periods,
            }
        elif kind == "company_profile":
            profile, issues = _summarize_company_profile(body)
            period_data = {
                **profile,
                "company_market_cap_inr": None,
                "company_market_cap_status": "unavailable_from_profile_endpoint",
                "company_market_cap_reason": "The provider profile reports sector market capitalization only.",
            }
        elif kind == "cash_flow":
            time_period, periods, annual_periods, issues = _summarize_cash_flow(body, basis)
            period_data = {
                "time_period": time_period,
                "category_periods": periods,
                "full_statement_period_basis": "annual",
                "annual_full_statement_periods": annual_periods,
            }
        elif kind == "balance_sheet":
            time_period, periods, annual_periods, issues = _summarize_balance_sheet(body, basis)
            period_data = {
                "time_period": time_period,
                "summary_periods": periods,
                "full_statement_period_basis": "annual",
                "annual_full_statement_periods": annual_periods,
            }
        else:
            periods, issues = _summarize_share_holdings(body)
            period_data = {
                "time_period": "quarterly", "category_periods": periods,
                "category_values": _shareholding_values(body),
            }
        collected_at = datetime.now(timezone.utc)
        result = {
            "company_isin": job.company_isin,
            "source": "upstox",
            "source_url": payload.endpoint,
            "collected_at": collected_at.isoformat(),
            "raw_response_sha256": payload.object_ref.sha256,
            "statement_kind": kind,
            **period_data,
            "response_validation_status": "needs_review" if issues else "passed",
            "response_validation_scope": (
                "response shape, completeness, and percentage range only" if kind == "share_holdings"
                else "response shape and completeness only" if not basis_required
                else "response shape, request metadata, and completeness only"
            ),
            "response_validation_issues": issues,
            "data_readiness": "needs_review",
        }
        if basis_required:
            result["accounting_basis"] = basis
            result["units_in"] = "crore"
        elif kind == "share_holdings":
            result["value_unit"] = "percent_of_total_shares"
        job = _lock_active_job_lease(db, job.id, owner_id)
        job.result_json = result
        job.status = "completed_with_issues" if issues else "completed"
        job.error_code = f"{kind}_incomplete" if issues else None
        job.error_message = "Financial statement response needs review for completeness." if issues else None
        if kind == "income_statement":
            normalize_upstox_income_statement(db, job, body)
        job.lease_owner_id = None
        job.lease_expires_at = None
        job.updated_at = collected_at
        db.commit()
        return FundamentalRunResult(job.status, job.id, job.error_code)
    except Exception as exc:
        db.rollback()
        try:
            job = _lock_active_job_lease(db, job.id, owner_id)
        except _InstrumentJobLeaseLost:
            db.rollback()
            return FundamentalRunResult("lease_lost", job.id)
        job.status = "failed"
        job.error_code = getattr(exc, "code", type(exc).__name__[:80])
        job.error_message = str(exc)[:500] if isinstance(exc, Phase0Error) else "Financial statement collection failed during validation or persistence."
        job.lease_owner_id = None
        job.lease_expires_at = None
        job.updated_at = datetime.now(timezone.utc)
        db.commit()
        return FundamentalRunResult("failed", job.id, job.error_code)


def _summarize_income_statement(body: bytes, expected_basis: str, expected_period: str = "quarterly"):
    data = _response_data(body, expected_basis)
    if data.get("time_period") != expected_period:
        raise DataValidationError("Upstox income statement response period does not match the request")
    periods, issues = _summarize_categories(data.get("income_statement"), {"revenue", "operating_profit", "net_profit"})
    annual_periods, statement_issues = _summarize_full_statement(data.get("full_statement"))
    return periods, annual_periods, issues + statement_issues


def _summarize_company_profile(body: bytes):
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataValidationError("Upstox company profile response is not valid JSON") from exc
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise DataValidationError("Upstox company profile response did not report success")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise DataValidationError("Upstox company profile data is malformed")
    description, sector = data.get("company_profile"), data.get("sector")
    if not isinstance(description, str) or not description.strip() or not isinstance(sector, str) or not sector.strip():
        raise DataValidationError("Upstox company profile is missing its description or sector")
    inr = _profile_market_cap(data.get("sector_market_cap_inr"), "crore")
    usd = _profile_market_cap(data.get("sector_market_cap_usd"), {"billion", "million"})
    return {
        "company_profile": description.strip(),
        "sector": sector.strip(),
        "sector_market_cap_inr": inr,
        "sector_market_cap_usd": usd,
    }, []


def _profile_market_cap(value, expected_units):
    if not isinstance(value, dict) or isinstance(value.get("value"), bool):
        raise DataValidationError("Upstox sector market capitalization is malformed")
    amount, unit, formatted = value.get("value"), value.get("unit"), value.get("formatted")
    units = {expected_units} if isinstance(expected_units, str) else expected_units
    if (not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount < 0
            or unit not in units or not isinstance(formatted, str)):
        raise DataValidationError("Upstox sector market capitalization has invalid value or units")
    return {"value": amount, "unit": unit, "formatted": formatted}


def _summarize_cash_flow(body: bytes, expected_basis: str):
    data = _response_data(body, expected_basis)
    time_period = data.get("time_period")
    if time_period not in {"yearly", "quarterly"}:
        raise DataValidationError("Upstox cash flow response has an unsupported reporting period")
    periods, issues = _summarize_categories(data.get("cash_flow"), {"operating", "investing", "financing"})
    annual_periods, statement_issues = _summarize_full_statement(data.get("full_statement"))
    return time_period, periods, annual_periods, issues + statement_issues


def _summarize_balance_sheet(body: bytes, expected_basis: str):
    data = _response_data(body, expected_basis)
    time_period = data.get("time_period")
    if time_period not in {"yearly", "quarterly"}:
        raise DataValidationError("Upstox balance sheet response has an unsupported reporting period")
    history = data.get("history")
    if not isinstance(history, list):
        raise DataValidationError("Upstox balance sheet history is malformed")
    periods = []
    for item in history:
        if not isinstance(item, dict) or not isinstance(item.get("period"), str):
            raise DataValidationError("Upstox balance sheet history has an invalid period")
        for field in ("total_asset", "total_liability"):
            value = item.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise DataValidationError(f"Upstox balance sheet history has an invalid {field}")
        periods.append(item["period"])
    annual_periods, issues = _summarize_full_statement(data.get("full_statement"))
    if not periods:
        issues.append("empty_balance_sheet_history")
    return time_period, periods, annual_periods, issues


def _summarize_share_holdings(body: bytes):
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataValidationError("Upstox share holdings response is not valid JSON") from exc
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise DataValidationError("Upstox share holdings response did not report success")
    categories = payload.get("data")
    if not isinstance(categories, list):
        raise DataValidationError("Upstox share holdings categories are malformed")
    expected_categories = {"promoters", "fii", "other_dii", "mutual_funds", "retail_and_other"}
    found_categories = set()
    periods_by_category = []
    issues = []
    for item in categories:
        if not isinstance(item, dict) or not isinstance(item.get("category"), str) or not isinstance(item.get("history"), list):
            raise DataValidationError("Upstox share holdings category has an invalid shape")
        category = item["category"]
        if category in found_categories:
            issues.append(f"duplicate_category:{category}")
        found_categories.add(category)
        if category not in expected_categories:
            issues.append(f"unknown_category:{category}")
        periods = _history_periods(item["history"])
        if not periods:
            issues.append(f"empty_history:{category}")
        for entry in item["history"]:
            if not 0 <= entry["value"] <= 100:
                raise DataValidationError("Upstox share holdings percentage is outside 0 to 100")
        periods_by_category.append({"category": category, "periods": periods})
    issues.extend(f"missing_category:{category}" for category in sorted(expected_categories - found_categories))
    if not categories:
        issues.append("empty_share_holdings")
    return periods_by_category, issues


def _shareholding_values(body: bytes) -> list[dict]:
    payload = json.loads(body)
    return [{
        "category": item["category"],
        "periods": [{"period": entry["period"], "value": entry["value"]} for entry in item["history"]],
    } for item in payload["data"]]


def _response_data(body: bytes, expected_basis: str) -> dict:
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataValidationError("Upstox financial statement response is not valid JSON") from exc
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise DataValidationError("Upstox financial statement response did not report success")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("type") != expected_basis or data.get("units_in") != "crore":
        raise DataValidationError("Upstox financial statement response basis or units do not match the request")
    return data


def _summarize_categories(categories, expected_categories: set[str]):
    if not isinstance(categories, list):
        raise DataValidationError("Upstox financial statement categories are malformed")
    issues = []
    found_categories = set()
    periods_by_category = []
    for item in categories:
        if not isinstance(item, dict) or not isinstance(item.get("category"), str) or not isinstance(item.get("history"), list):
            raise DataValidationError("Upstox financial statement category has an invalid shape")
        category = item["category"]
        if category in found_categories:
            issues.append(f"duplicate_category:{category}")
        found_categories.add(category)
        if category not in expected_categories:
            issues.append(f"unknown_category:{category}")
        periods = _history_periods(item["history"])
        if not periods:
            issues.append(f"empty_history:{category}")
        periods_by_category.append({"category": category, "periods": periods})
    issues.extend(f"missing_category:{category}" for category in sorted(expected_categories - found_categories))
    return periods_by_category, issues


def _summarize_full_statement(full_statement):
    if not isinstance(full_statement, list):
        return [], ["missing_annual_full_statement"]
    annual_periods = []
    issues = ["empty_annual_full_statement"] if not full_statement else []
    for item in full_statement:
        if not isinstance(item, dict) or not isinstance(item.get("particular"), str) or not isinstance(item.get("history"), list):
            raise DataValidationError("Upstox full statement line item has an invalid shape")
        periods = _history_periods(item["history"])
        if not periods:
            issues.append(f"empty_annual_history:{item['particular']}")
        annual_periods.append({"particular": item["particular"], "periods": periods})
    return annual_periods, issues


def _history_periods(history) -> list[str]:
    periods = []
    for entry in history:
        if not isinstance(entry, dict) or not isinstance(entry.get("period"), str):
            raise DataValidationError("Upstox income statement history has an invalid period")
        value = entry.get("value")
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise DataValidationError("Upstox income statement history has a non-numeric value")
        periods.append(entry["period"])
    return periods
