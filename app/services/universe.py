import gzip
import json
import re
import shutil
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import func, select

from app.adapters.registry import market_data_candidates
from app.config import Settings, get_settings
from app.core.errors import DataValidationError
from app.models import (
    CollectionJob, Company, CompanyDatasetReadiness, Instrument, MarketCandleRaw,
    NSEReportImport, NSEReportRow,
)
from app.schemas import InstrumentRecord
from app.services.canonical import canonical_json_bytes
from app.services.instruments import enqueue_instrument_refresh, persist_instrument_mapping
from app.storage.object_store import LocalObjectStore
from app.services.market_history import _validate_candle_window, enqueue_daily_candle_collection
from app.services.listing_dates import latest_register, listed_since
from app.services.exchange_calendar import latest_completed_session, latest_sessions


MARKET_CAP_FLOOR_CRORE = Decimal("5000")
MARKET_CAP_CEILING_CRORE = Decimal("100000")
RUPEES_PER_CRORE = Decimal("10000000")
MARKET_CAP_FLOOR_INR = MARKET_CAP_FLOOR_CRORE * RUPEES_PER_CRORE
MARKET_CAP_CEILING_INR = MARKET_CAP_CEILING_CRORE * RUPEES_PER_CRORE
PROFILE_OPERATION = "collect_company_profile"


def activate_eligible_universe(db, *, settings: Settings | None = None, report=None):
    """Resolve imported NSE EQ rows against a previously stored Upstox master; never fetches data."""
    settings = settings or get_settings()
    report = report or db.scalar(select(NSEReportImport).order_by(
        NSEReportImport.report_date.desc(), NSEReportImport.imported_at.desc(),
    ).limit(1))
    if report is None:
        raise DataValidationError("No imported NSE market-cap report is available")
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.source == "upstox",
        CollectionJob.operation == "refresh_instrument_mappings",
        CollectionJob.status.in_(("completed", "completed_with_issues")),
    ).order_by(CollectionJob.updated_at.desc(), CollectionJob.id.desc())).all()
    master_job = next((job for job in jobs if isinstance(
        ((job.result_json or {}).get("instrument_masters") or {}).get("NSE"), dict,
    )), None)
    if master_job is None:
        raise DataValidationError("No completed local Upstox NSE instrument-master evidence is available")
    master_info = master_job.result_json["instrument_masters"]["NSE"]
    master_hash = master_info.get("object_hash")
    collected_at = master_info.get("collected_at")
    if not isinstance(master_hash, str) or re.fullmatch(r"[0-9a-f]{64}", master_hash) is None:
        raise DataValidationError("Stored NSE instrument-master evidence has an invalid object hash")
    try:
        master_collected_at = datetime.fromisoformat(collected_at)
        body = LocalObjectStore(settings.data_objects_dir).read_bytes(master_hash)
        master_rows = json.loads(gzip.decompress(body))
    except (TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
        raise DataValidationError("Stored NSE instrument-master evidence is unreadable") from exc
    if master_collected_at.tzinfo is None or not isinstance(master_rows, list):
        raise DataValidationError("Stored NSE instrument-master evidence is missing its timestamp or row list")

    report_rows = db.scalars(select(NSEReportRow).where(
        NSEReportRow.archive_sha256 == report.archive_sha256,
        NSEReportRow.family == "market_cap",
        NSEReportRow.series == "EQ",
        NSEReportRow.market_cap_inr.is_not(None),
    )).all()
    listed_rows = [row for row in report_rows if (row.row_payload or {}).get("Category") == "Listed"]
    by_symbol = defaultdict(list)
    for raw in master_rows:
        if not isinstance(raw, dict) or (
            str(raw.get("exchange", "")).upper() != "NSE"
            or str(raw.get("segment", "")).upper() != "NSE_EQ"
            or str(raw.get("instrument_type", "")).upper() != "EQ"
        ):
            continue
        try:
            instrument = InstrumentRecord.model_validate(raw)
        except (TypeError, ValueError):
            continue
        if (re.fullmatch(r"INE[A-Z0-9]{9}", instrument.isin.upper())
                and instrument.instrument_key.startswith("NSE_EQ|")
                and instrument.trading_symbol.strip() and instrument.name.strip()):
            by_symbol[instrument.trading_symbol.strip().upper()].append(instrument)

    symbol_counts = Counter(row.symbol.upper() for row in listed_rows if row.symbol)
    proposals = []
    for row in listed_rows:
        matches = by_symbol.get((row.symbol or "").upper(), [])
        if (not row.symbol or symbol_counts[row.symbol.upper()] != 1 or len(matches) != 1
                or matches[0].name.strip().casefold() != str((row.row_payload or {}).get("Security Name", "")).strip().casefold()
                or (row.company_isin and row.company_isin != matches[0].isin.upper())):
            continue
        proposals.append((row, matches[0]))
    isin_counts = Counter(instrument.isin.upper() for _, instrument in proposals)
    resolved = [(row, instrument) for row, instrument in proposals if isin_counts[instrument.isin.upper()] == 1]
    safe = []
    for row, instrument in resolved:
        existing = db.get(Instrument, instrument.instrument_key)
        if existing is not None and (
            existing.company_isin != instrument.isin.upper()
            or existing.exchange != "NSE" or existing.segment != "NSE_EQ"
            or existing.instrument_type != "EQ"
            or existing.trading_symbol.upper() != instrument.trading_symbol.strip().upper()
        ):
            continue
        safe.append((row, instrument))

    created_companies = created_mappings = eligible_security_count = eligible_mapped_count = 0
    try:
        for row, instrument in safe:
            isin = instrument.isin.upper()
            company = db.get(Company, isin)
            if company is None:
                company = Company(isin=isin, legal_name=instrument.name.strip())
                db.add(company)
                db.flush()
                created_companies += 1
            existed = db.get(Instrument, instrument.instrument_key) is not None
            persist_instrument_mapping(db, company, instrument, master_hash, master_collected_at)
            created_mappings += int(not existed)
            row.company_isin = isin
            row.mapping_status = "mapped"
            if row.market_cap_last_trade_date is None:
                raw_date = (row.row_payload or {}).get("Last Trade Date")
                if raw_date and str(raw_date).casefold() != "not traded":
                    row.market_cap_last_trade_date = datetime.strptime(raw_date, "%d %b %Y").date()
            if MARKET_CAP_FLOOR_INR < row.market_cap_inr < MARKET_CAP_CEILING_INR:
                eligible_mapped_count += 1
        eligible_security_count = sum(
            MARKET_CAP_FLOOR_INR < row.market_cap_inr < MARKET_CAP_CEILING_INR
            for row in listed_rows
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    eligible_isins = {
        row.company_isin for row, _ in safe
        if MARKET_CAP_FLOOR_INR < row.market_cap_inr < MARKET_CAP_CEILING_INR
    }
    safe_row_ids = {row.id for row, _ in safe}
    return {
        "report_date": report.report_date.isoformat(),
        "report_sha256": report.archive_sha256,
        "instrument_master_sha256": master_hash,
        "instrument_master_collected_at": master_collected_at.isoformat(),
        "listed_eq_security_count": len(listed_rows),
        "mapped_listed_eq_security_count": len(safe),
        "mapped_listed_eq_company_count": len({instrument.isin.upper() for _, instrument in safe}),
        "unresolved_listed_eq_identity_count": len(listed_rows) - len(safe),
        "unresolved_listed_eq_symbols": [row.symbol for row in listed_rows if row.id not in safe_row_ids],
        "eligible_security_count": eligible_security_count,
        "eligible_company_count": len(eligible_isins),
        "eligible_unresolved_identity_count": eligible_security_count - eligible_mapped_count,
        "registered_company_count": db.scalar(select(func.count()).select_from(Company)) or 0,
        "active_nse_instrument_count": db.scalar(select(func.count()).select_from(Instrument).where(
            Instrument.exchange == "NSE", Instrument.active_in_latest_master.is_(True),
        )) or 0,
        "created_company_count": created_companies,
        "created_instrument_mapping_count": created_mappings,
    }


def eligible_company_directory(db, *, limit=50, offset=0, search="", settings: Settings | None = None,
                               now=None):
    """Paginated strict-cap directory with coverage and readiness kept separate."""
    settings = settings or get_settings()
    now = now or datetime.now(timezone.utc)
    report = db.scalar(select(NSEReportImport).order_by(
        NSEReportImport.report_date.desc(), NSEReportImport.imported_at.desc(),
    ).limit(1))
    if report is None:
        return {"source_report_date": None, "eligible_company_count": 0,
                "registered_mapped_company_count": 0, "unresolved_identity_count": 0,
                "eligible_registered_mapped_company_count": 0,
                "eligible_unresolved_identity_count": 0,
                "market_cap_coverage_count": 0, "listed_eq_security_count": 0,
                "eligible_security_count": 0, "offset": offset, "limit": limit,
                "total": 0, "items": []}
    source_rows = db.scalars(select(NSEReportRow).where(
        NSEReportRow.archive_sha256 == report.archive_sha256,
        NSEReportRow.family == "market_cap", NSEReportRow.series == "EQ",
        NSEReportRow.market_cap_inr.is_not(None),
    )).all()
    range_rows = [row for row in source_rows
                  if (row.row_payload or {}).get("Category") == "Listed"
                  and MARKET_CAP_FLOOR_INR < row.market_cap_inr < MARKET_CAP_CEILING_INR]
    by_isin = defaultdict(list)
    mapped_by_isin = defaultdict(list)
    for row in source_rows:
        if row.company_isin and row.mapping_status == "mapped":
            mapped_by_isin[row.company_isin].append(row)
    for row in range_rows:
        if row.company_isin and row.mapping_status == "mapped":
            by_isin[row.company_isin].append(row)
    mapped_isins = list(mapped_by_isin)
    companies = {company.isin: company for company in db.scalars(select(Company).where(
        Company.isin.in_(mapped_isins),
    )).all()} if mapped_isins else {}
    instruments = db.scalars(select(Instrument).where(
        Instrument.company_isin.in_(mapped_isins), Instrument.exchange == "NSE",
        Instrument.segment == "NSE_EQ", Instrument.instrument_type == "EQ",
        Instrument.active_in_latest_master.is_(True),
    )).all() if mapped_isins else []
    instruments_by_isin = defaultdict(list)
    for instrument in instruments:
        instruments_by_isin[instrument.company_isin].append(instrument)
    safe_all = {
        isin: (rows[0], instruments_by_isin[isin][0])
        for isin, rows in mapped_by_isin.items()
        if len(rows) == 1 and isin in companies and len(instruments_by_isin[isin]) == 1
    }
    safe = [safe_all[isin] for isin, rows in by_isin.items() if isin in safe_all and len(rows) == 1]
    safe.sort(key=lambda pair: (-pair[0].market_cap_inr, pair[1].trading_symbol))
    needle = search.strip().casefold()
    matched = [(row, instrument) for row, instrument in safe if not needle or needle in " ".join((
        companies[instrument.company_isin].legal_name, instrument.trading_symbol, instrument.company_isin,
    )).casefold()]
    page = matched[offset:offset + limit]
    page_isins = [instrument.company_isin for _, instrument in page]
    details = universe_snapshot(
        db, limit=max(1, len(page_isins)), isins=page_isins, exchange="NSE",
        now=now, settings=settings, market_cap_report_date=report.report_date,
    ) if page_isins else {"items": []}
    detail_by_isin = {item["company_isin"]: item for item in details["items"]}
    profiles, _ = _profile_jobs(db, page_isins)
    readiness = {row.company_isin: row.state for row in db.scalars(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin.in_(page_isins),
        CompanyDatasetReadiness.dataset_family == "market_candles_adjusted",
    )).all()} if page_isins else {}
    items = []
    for row, instrument in page:
        detail = detail_by_isin[instrument.company_isin]
        series = [item for listing in detail["listings"] for item in listing["candle_series"]]
        candle_count = sum(item["raw_candle_count"] for item in series)
        latest_candle = max((item["latest_candle_date"] for item in series if item["latest_candle_date"]), default=None)
        last_trade = row.market_cap_last_trade_date
        if last_trade is None:
            raw_date = (row.row_payload or {}).get("Last Trade Date")
            if raw_date and str(raw_date).casefold() != "not traded":
                last_trade = datetime.strptime(raw_date, "%d %b %Y").date()
        profile = profiles.get(instrument.company_isin)
        items.append({
            "company_isin": instrument.company_isin,
            "company_name": companies[instrument.company_isin].legal_name,
            "symbol": instrument.trading_symbol,
            "sector": (profile.result_json or {}).get("sector") if profile else None,
            "market_cap_inr": str(row.market_cap_inr),
            "market_cap_report_date": report.report_date.isoformat(),
            "market_cap_last_trade_date": last_trade.isoformat() if last_trade else None,
            "market_cap_status": detail["market_cap_status"],
            "historical_data_status": "available" if candle_count else "not_collected",
            "raw_candle_count": candle_count,
            "latest_candle_date": latest_candle,
            "screening_readiness": readiness.get(instrument.company_isin, "not_verified"),
            "technical_screening_ready": readiness.get(instrument.company_isin) == "ready",
        })
    return {
        "source_report_date": report.report_date.isoformat(),
        "source_report_sha256": report.archive_sha256,
        "listed_eq_security_count": (report.family_counts or {}).get("market_cap", {}).get("listed_eq_rows", 0),
        "market_cap_coverage_count": len(source_rows),
        "eligible_security_count": len(range_rows),
        "eligible_company_count": len(safe),
        "registered_mapped_company_count": len(safe_all),
        "eligible_registered_mapped_company_count": len(safe),
        "unresolved_identity_count": len(source_rows) - len(safe_all),
        "eligible_unresolved_identity_count": len(range_rows) - len(safe),
        "registered_company_count": db.scalar(select(func.count()).select_from(Company)) or 0,
        "offset": offset, "limit": limit, "total": len(matched),
        "search": search, "items": items,
    }


def universe_snapshot(db, *, limit=20, offset=0, exchange=None, isins=None, now=None,
                      settings: Settings | None = None, market_cap_report_date: date | None = None):
    settings = settings or get_settings()
    now = now or datetime.now(timezone.utc)
    statement = select(Company).order_by(Company.isin)
    if isins is not None:
        statement = statement.where(Company.isin.in_(isins))
        total = len(isins)
    else:
        total = db.scalar(select(func.count()).select_from(Company)) or 0
    companies = db.scalars(statement.offset(offset).limit(limit)).all()
    company_isins = [company.isin for company in companies]
    profiles, latest_attempts = _profile_jobs(db, company_isins)
    nse_caps, nse_report = _latest_nse_market_caps(
        db, company_isins, now.date(), settings.nse_market_cap_max_age_days,
        required_report_date=market_cap_report_date,
    )
    required_report_missing = market_cap_report_date is not None and nse_report is None
    instruments = db.scalars(select(Instrument).where(
        Instrument.company_isin.in_(company_isins), Instrument.active_in_latest_master.is_(True),
        Instrument.exchange.in_(("NSE", "BSE")),
    ).order_by(Instrument.company_isin, Instrument.exchange, Instrument.instrument_key)).all() if company_isins else []
    by_company = defaultdict(list)
    for instrument in instruments:
        if exchange is None or instrument.exchange == exchange:
            by_company[instrument.company_isin].append(instrument)
    candle_stats = {}
    incompatible = set()
    instrument_keys = [item.instrument_key for item in instruments]
    if instrument_keys:
        rows = db.execute(select(
            MarketCandleRaw.instrument_key, MarketCandleRaw.source,
            func.count(MarketCandleRaw.id), func.max(MarketCandleRaw.candle_date),
        ).where(MarketCandleRaw.instrument_key.in_(instrument_keys)).group_by(
            MarketCandleRaw.instrument_key, MarketCandleRaw.source,
        )).all()
        for key, source, count, latest in rows:
            candle_stats.setdefault(key, []).append((source, count, latest))
        from app.services.vcp_screening import _research_candle_admitted
        incompatible = set(db.scalars(select(MarketCandleRaw.instrument_key).distinct().where(
            MarketCandleRaw.instrument_key.in_(instrument_keys), MarketCandleRaw.timeframe == "1D",
            MarketCandleRaw.source != "nse_udiff",
            ~_research_candle_admitted(),
        )))
    selected_providers = market_data_candidates("daily_candles")
    selected_provider = selected_providers[0] if selected_providers else None
    screening_rows = db.scalars(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin.in_(company_isins),
        CompanyDatasetReadiness.dataset_family == "market_candles_adjusted",
    )).all() if company_isins else []
    screening_states = {row.company_isin: row.state for row in screening_rows}
    items = []
    for company in companies:
        if nse_report is not None:
            cap = nse_caps.get(company.isin) or {
                "value_inr": None, "status": "unavailable", "reason_code": "company_not_in_latest_nse_market_cap_report",
                "reason": "No uniquely mapped listed EQ market-cap row exists in the latest NSE report.",
                "source": "nse_pr_market_cap", "job_id": None,
                "evidence_sha256": nse_report.archive_sha256, "report_date": nse_report.report_date.isoformat(),
            }
        elif required_report_missing:
            cap = {
                "value_inr": None, "status": "unavailable", "reason_code": "required_market_cap_report_missing",
                "reason": f"No authorized NSE market-cap report exists for {market_cap_report_date.isoformat()}.",
                "source": "nse_pr_market_cap", "job_id": None, "evidence_sha256": None,
            }
        else:
            cap = _company_market_cap(profiles.get(company.isin), latest_attempts.get(company.isin))
        mappings = by_company[company.isin]
        reasons = []
        if selected_provider != "upstox":
            reasons.append("selected_daily_candle_provider_not_supported_by_batch_worker")
        if selected_provider is None:
            reasons.append("no_registered_daily_candle_provider")
        if cap["status"] != "available":
            reasons.append(cap["reason_code"])
        elif cap["value_inr"] <= MARKET_CAP_FLOOR_INR:
            reasons.append("below_inr_5000_crore_market_cap_floor")
        elif cap["value_inr"] >= MARKET_CAP_CEILING_INR:
            reasons.append("at_or_above_inr_100000_crore_market_cap_ceiling")
        if not mappings:
            reasons.append("no_active_exchange_mapping")
        elif len(mappings) > 1:
            reasons.append("multiple_active_exchange_mappings_select_one_exchange")
        if any(i.instrument_key in incompatible and len(candle_stats.get(i.instrument_key, [])) > 1
               for i in mappings):
            reasons.append("ambiguous_market_data_source_series")
        if any(i.instrument_key in incompatible for i in mappings):
            reasons.append("existing_provider_series_does_not_match_upstox_selection")
        listings = []
        for instrument in mappings:
            series = candle_stats.get(instrument.instrument_key, [])
            listings.append({
                "exchange": instrument.exchange, "instrument_key": instrument.instrument_key,
                "trading_symbol": instrument.trading_symbol,
                "instrument_master_sha256": instrument.instrument_master_object_hash,
                "source": instrument.source,
                "candle_series": [{
                    "provider": source, "raw_candle_count": count,
                    "latest_candle_date": latest.isoformat() if latest else None,
                    "latest_candle_age_days": (now.date() - latest).days if latest else None,
                    "freshness_status": "unavailable" if latest is None else "calendar_unverified",
                } for source, count, latest in series],
                "series_selection_status": ("ambiguous" if instrument.instrument_key in incompatible else
                                            "compatible_series") if len(series) > 1 else "single_series" if series else "unavailable",
            })
        capitalization_eligible = (
            cap["status"] == "available"
            and MARKET_CAP_FLOOR_INR < cap["value_inr"] < MARKET_CAP_CEILING_INR
        ) if cap["value_inr"] is not None else False
        items.append({
            "company_isin": company.isin, "legal_name": company.legal_name,
            "market_cap_inr": str(cap["value_inr"]) if cap["value_inr"] is not None else None,
            "market_cap_status": cap["status"], "market_cap_reason": cap["reason"],
            "market_cap_source": cap["source"], "market_cap_job_id": cap["job_id"],
            "market_cap_evidence_sha256": cap["evidence_sha256"],
            "market_cap_report_date": cap.get("report_date"),
            "market_cap_last_trade_date": cap.get("last_trade_date"),
            "eligible": capitalization_eligible, "capitalization_eligible": capitalization_eligible,
            "collection_ready": not reasons, "collection_blockers": reasons,
            "rejection_reasons": reasons, "listings": listings,
            "screening_readiness": screening_states.get(company.isin, "not_verified"),
            "technical_screening_ready": screening_states.get(company.isin) == "ready",
        })
    disk = shutil.disk_usage(settings.data_objects_dir if settings.data_objects_dir.exists() else Path.cwd())
    return {
        "market_cap_floor_crore": str(MARKET_CAP_FLOOR_CRORE),
        "market_cap_ceiling_crore": str(MARKET_CAP_CEILING_CRORE),
        "market_cap_floor_inr": str(MARKET_CAP_FLOOR_INR),
        "market_cap_ceiling_inr": str(MARKET_CAP_CEILING_INR),
        "exchange_filter": exchange, "selected_market_data_provider": selected_provider, "total_company_count": total,
        "offset": offset, "limit": limit, "returned_company_count": len(items),
        "page_eligible_count": sum(item["eligible"] for item in items),
        "page_market_cap_unavailable_count": sum(item["market_cap_status"] != "available" for item in items),
        "storage_capacity": {"total_bytes": disk.total, "used_bytes": disk.used, "free_bytes": disk.free},
        "items": items,
    }


def enqueue_universe_candle_batch(db, *, company_isins, exchange, from_date, to_date,
                                  max_batch_size, settings: Settings | None = None, now=None,
                                  market_cap_report_date: date | None = None):
    settings = settings or get_settings()
    if from_date is not None:
        _validate_candle_window(from_date, to_date)
    elif to_date < date(2000, 1, 1):
        raise DataValidationError("Upstox daily candle history begins in January 2000")
    if not 1 <= max_batch_size <= 500:
        raise ValueError("max_batch_size must be between 1 and 500")
    normalized = [isin.strip().upper() for isin in company_isins]
    if any(not isin for isin in normalized):
        raise ValueError("company ISINs cannot be empty")
    duplicates = sorted({isin for isin in normalized if normalized.count(isin) > 1})
    unique_isins = list(dict.fromkeys(normalized))
    if len(unique_isins) > max_batch_size:
        raise ValueError(f"batch exceeds configured maximum of {max_batch_size} companies")
    snapshot = universe_snapshot(
        db, limit=max(1, len(unique_isins)), offset=0, exchange=exchange,
        isins=unique_isins, settings=settings, now=now, market_cap_report_date=market_cap_report_date,
    )
    by_isin = {item["company_isin"]: item for item in snapshot["items"]}
    register = latest_register(db) if from_date is None and exchange.upper() == "NSE" else None
    results = []
    for isin in unique_isins:
        item = by_isin.get(isin)
        if item is None:
            results.append({"company_isin": isin, "status": "rejected", "reasons": ["company_not_found"]})
            continue
        if not item["collection_ready"]:
            results.append({"company_isin": isin, "status": "rejected", "reasons": item["collection_blockers"],
                            "market_cap_status": item["market_cap_status"]})
            continue
        listing = item["listings"][0]
        if from_date is None:
            windows, issue = _incremental_candle_windows(
                db, instrument_key=listing["instrument_key"], exchange=exchange,
                to_date=to_date, now=now, required_sessions=settings.daily_initial_candle_sessions, register=register,
            )
            if issue:
                results.append({"company_isin": isin, "status": "unavailable", "reasons": [issue]})
                continue
            if not windows:
                results.append({"company_isin": isin, "status": "up_to_date",
                                "latest_candle_date": listing["candle_series"][0]["latest_candle_date"]
                                if listing["candle_series"] else None})
                continue
        else:
            windows = [(from_date, to_date)]
        jobs = []
        try:
            for start_date, end_date in windows:
                _validate_candle_window(start_date, end_date)
                job = enqueue_daily_candle_collection(
                    db, company_isin=isin, exchange=exchange, from_date=start_date, to_date=end_date, now=now,
                )
                jobs.append({"job_id": job["job_id"], "status": job["status"], "reused_existing": job["reused_existing"],
                             "requested_window": {"from_date": start_date.isoformat(), "to_date": end_date.isoformat()}})
            active = any(j["status"] in {"queued", "running"} for j in jobs)
            results.append({"company_isin": isin, "status": "queued" if active else "previously_requested",
                            "job_id": jobs[0]["job_id"] if len(jobs) == 1 else None,
                            "jobs": jobs, "source": "upstox", "exchange": exchange,
                            "requested_window": {"from_date": windows[0][0].isoformat(),
                                                 "to_date": windows[-1][1].isoformat()}})
        except DataValidationError as exc:
            results.append({"company_isin": isin, "status": "unavailable", "reasons": [str(exc)]})
    disk = shutil.disk_usage(settings.data_objects_dir if settings.data_objects_dir.exists() else Path.cwd())
    return {
        "exchange": exchange, "selected_provider": (market_data_candidates("daily_candles") or [None])[0],
        "requested_window": {"from_date": from_date.isoformat() if from_date else "incremental", "to_date": to_date.isoformat()},
        "configured_max_batch_size": max_batch_size, "submitted_company_count": len(unique_isins),
        "duplicate_isins_deduplicated": duplicates,
        "collection_job_count": sum(len(item.get("jobs", [])) if item.get("jobs") else int("job_id" in item and bool(item["job_id"])) for item in results),
        "queued_job_count": sum(job.get("status") == "queued" for item in results for job in item.get("jobs", []))
        + sum(item.get("status") == "queued" and not item.get("jobs") for item in results),
        "rejected_or_unavailable_count": sum(item.get("status") in {"rejected", "unavailable"} for item in results),
        "storage_capacity": {"total_bytes": disk.total, "used_bytes": disk.used, "free_bytes": disk.free},
        "resume_contract": "Per-company idempotent collection job IDs and resolved date windows are returned; resubmit an explicit window to recover the same jobs. Failed transient jobs use the existing bounded scheduler retry.",
        "items": results,
    }


def _incremental_candle_windows(db, *, instrument_key, exchange, to_date, now, required_sessions, register=None):
    instrument = db.get(Instrument, instrument_key)
    if instrument is None:
        return [], "active_instrument_mapping_missing"
    completed = latest_completed_session(db, exchange=exchange, segment=instrument.segment, now=now)
    if completed["status"] != "verified":
        return [], "exchange_trading_calendar_unavailable"
    target = min(to_date, date.fromisoformat(completed["session_date"]))
    sessions_text = latest_sessions(
        db, exchange=exchange, segment=instrument.segment, to_date=target, count=required_sessions,
    )
    if len(sessions_text) < required_sessions and not db.scalar(select(MarketCandleRaw.id).where(
        MarketCandleRaw.instrument_key == instrument_key, MarketCandleRaw.source == "upstox",
        MarketCandleRaw.timeframe == "1D", MarketCandleRaw.candle_date <= target,
    ).limit(1)):
        return [], "exchange_calendar_has_insufficient_history_for_initial_lookback"
    from app.services.vcp_screening import _research_candle_admitted
    listed = listed_since(register, instrument.company_isin, instrument.trading_symbol)
    if listed and listed <= target.isoformat():
        sessions_text = [s for s in sessions_text if s >= listed]
    existing = set(db.scalars(select(MarketCandleRaw.candle_date).where(
        MarketCandleRaw.instrument_key == instrument_key,
        MarketCandleRaw.timeframe == "1D", _research_candle_admitted(),
        MarketCandleRaw.candle_date.in_([date.fromisoformat(value) for value in sessions_text]),
    )).all())
    missing = [date.fromisoformat(value) for value in sessions_text if date.fromisoformat(value) not in existing]
    if not missing:
        return [], None
    # Build one request per contiguous missing block so filled sessions are not redownloaded.
    indices = {value: index for index, value in enumerate(sessions_text)}
    windows = []
    start = previous = missing[0]
    for day in missing[1:]:
        if indices[day.isoformat()] != indices[previous.isoformat()] + 1:
            windows.append((start, previous))
            start = day
        previous = day
    windows.append((start, previous))
    return windows, None


def _profile_jobs(db, company_isins):
    if not company_isins:
        return {}, {}
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin.in_(company_isins), CollectionJob.operation == PROFILE_OPERATION,
    ).order_by(CollectionJob.updated_at.desc(), CollectionJob.id.desc())).all()
    latest_success, latest_attempt = {}, {}
    for job in jobs:
        latest_attempt.setdefault(job.company_isin, job)
        if job.status in {"completed", "completed_with_issues"}:
            latest_success.setdefault(job.company_isin, job)
    return latest_success, latest_attempt


def _company_market_cap(job, latest_attempt):
    if job is None:
        return {"value_inr": None, "status": "unavailable",
                "reason_code": "company_market_cap_not_collected" if latest_attempt is None else "latest_profile_collection_failed",
                "reason": latest_attempt.error_code if latest_attempt is not None else "No successful company-profile collection is available.",
                "source": None, "job_id": latest_attempt.id if latest_attempt else None, "evidence_sha256": None}
    result = job.result_json if isinstance(job.result_json, dict) else {}
    value = result.get("company_market_cap_inr")
    status = result.get("company_market_cap_status")
    if value is None:
        return {"value_inr": None, "status": "unavailable", "reason_code": "company_market_cap_unavailable",
                "reason": result.get("company_market_cap_reason") or "Company market capitalization was not reported.",
                "source": job.source, "job_id": job.id,
                "evidence_sha256": (job.output_refs or {}).get("company_profile_raw")}
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        amount = Decimal("NaN")
    evidence = (job.output_refs or {}).get("company_profile_raw")
    if (status != "available" or not amount.is_finite() or amount < 0
            or result.get("response_validation_status") != "passed"
            or not isinstance(evidence, str) or re.fullmatch(r"[0-9a-f]{64}", evidence) is None):
        return {"value_inr": None, "status": "needs_review", "reason_code": "market_cap_evidence_unvalidated",
                "reason": "Market capitalization lacks a validated company-level value and immutable source reference.",
                "source": job.source, "job_id": job.id, "evidence_sha256": evidence}
    return {"value_inr": amount, "status": "available", "reason_code": None, "reason": None,
            "source": job.source, "job_id": job.id, "evidence_sha256": evidence}


def _latest_nse_market_caps(db, company_isins, today, max_age_days, *, required_report_date=None):
    if not company_isins:
        return {}, None
    reports = db.scalars(select(NSEReportImport).order_by(
        NSEReportImport.report_date.desc(), NSEReportImport.imported_at.desc(), NSEReportImport.archive_sha256.desc(),
    )).all()
    report = next((item for item in reports
                   if (required_report_date is None or item.report_date == required_report_date)
                   and (item.family_counts or {}).get("market_cap", {}).get("security_rows", 0)), None)
    if report is None:
        return {}, None
    rows = db.scalars(select(NSEReportRow).where(
        NSEReportRow.archive_sha256 == report.archive_sha256,
        NSEReportRow.family == "market_cap",
        NSEReportRow.company_isin.in_(company_isins),
        NSEReportRow.market_cap_inr.is_not(None),
    )).all()
    age_days = (today - report.report_date).days
    grouped = defaultdict(list)
    for row in rows:
        category = (row.row_payload or {}).get("Category")
        if row.mapping_status != "mapped" or category != "Listed" or row.series != "EQ":
            continue
        grouped[row.company_isin].append(row)
    values = {}
    for company_isin, observations in grouped.items():
        if len(observations) != 1:
            values[company_isin] = {
                "value_inr": None, "status": "needs_review", "reason_code": "ambiguous_nse_market_cap_rows",
                "reason": "Multiple listed EQ capitalization rows map to this company; no listing is selected or summed.",
                "source": "nse_pr_market_cap", "job_id": None,
                "evidence_sha256": report.archive_sha256, "report_date": report.report_date.isoformat(),
            }
            continue
        row = observations[0]
        last_trade_raw = (row.row_payload or {}).get("Last Trade Date", "")
        last_trade_date = row.market_cap_last_trade_date
        if last_trade_date is None and last_trade_raw and last_trade_raw.casefold() != "not traded":
            last_trade_date = datetime.strptime(last_trade_raw, "%d %b %Y").date()
        if age_days < 0:
            state, reason, reason_code = "needs_review", "The NSE report date is in the future.", "future_market_cap_report"
        elif age_days > max_age_days:
            state, reason, reason_code = "stale", "The latest NSE market-cap report is outside the configured freshness window.", "stale_market_cap_report"
        elif last_trade_date != report.report_date:
            state, reason, reason_code = "stale", "The capitalization is based on a price not traded on the report date.", "stale_market_cap_trade_date"
        else:
            state, reason, reason_code = "available", None, None
        values[company_isin] = {
            "value_inr": row.market_cap_inr, "status": state, "reason_code": reason_code,
            "reason": reason, "source": "nse_pr_market_cap", "job_id": None,
            "evidence_sha256": report.archive_sha256, "report_date": report.report_date.isoformat(),
            "last_trade_date": last_trade_date.isoformat() if last_trade_date else None,
        }
    return values, report

def seed_universe_companies(db, *, companies, source, source_url, exchanges,
                            max_batch_size, store: LocalObjectStore, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("seed timestamp must be timezone-aware")
    if not 1 <= max_batch_size <= 500:
        raise ValueError("max_batch_size must be between 1 and 500")
    if len(companies) > max_batch_size:
        raise ValueError(f"seed exceeds configured maximum of {max_batch_size} companies")
    if source not in {"nse", "bse", "upstox", "caller_supplied"}:
        raise ValueError("unsupported universe seed source")
    exchanges = sorted(set(exchanges))
    if not exchanges or set(exchanges) - {"NSE", "BSE"}:
        raise ValueError("universe seed requires NSE or BSE exchanges")

    by_isin = {}
    duplicates = set()
    for entry in companies:
        isin = entry["company_isin"].strip().upper()
        legal_name = entry["legal_name"].strip()
        if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin) or not legal_name:
            raise DataValidationError("Universe seed requires a valid ISIN and company name")
        if isin in by_isin and by_isin[isin] != legal_name:
            raise DataValidationError(f"Conflicting duplicate company names were supplied for {isin}")
        if isin in by_isin:
            duplicates.add(isin)
        by_isin[isin] = legal_name
    if len(by_isin) > max_batch_size:
        raise ValueError(f"seed exceeds configured maximum of {max_batch_size} companies")

    snapshot = canonical_json_bytes({
        "record_type": "caller_supplied_universe_seed_v1", "source": source,
        "source_url": str(source_url), "captured_at": now.isoformat(),
        "companies": [{"company_isin": isin, "legal_name": name}
                      for isin, name in sorted(by_isin.items())],
    })
    snapshot_ref = store.put_bytes(snapshot)
    created, jobs = [], []
    for isin, legal_name in sorted(by_isin.items()):
        company = db.get(Company, isin)
        if company is None:
            company = Company(isin=isin, legal_name=legal_name)
            db.add(company)
            db.commit()
            created.append(isin)
        name_status = "preserved_existing_name" if company.legal_name != legal_name else "matched"
        job_result = enqueue_instrument_refresh(db, company_isin=isin, exchanges=exchanges, now=now)
        job = db.get(CollectionJob, job_result["job_id"])
        refs = list((job.output_refs or {}).get("universe_seed_snapshots", []))
        reference = {"sha256": snapshot_ref.sha256, "source": source, "source_url": str(source_url)}
        if reference not in refs:
            refs.append(reference)
        job.output_refs = {**(job.output_refs or {}), "universe_seed_snapshots": refs}
        db.commit()
        jobs.append({
            "company_isin": isin, "company_name_status": name_status,
            "job_id": job.id, "status": job.status, "error_code": job.error_code,
        })
    return {
        "status": "queued", "source": source, "source_url": str(source_url),
        "source_verification_status": "caller_provided_not_independently_verified",
        "seed_snapshot_sha256": snapshot_ref.sha256,
        "companies_submitted": len(by_isin), "companies_created": len(created),
        "created_company_isins": created, "duplicate_isins_deduplicated": sorted(duplicates),
        "exchanges": exchanges, "refresh_job_count": len(jobs), "jobs": jobs,
    }
