"""Audit every eligible report row against the verified calendar and optionally queue gaps."""
import argparse
import json
from collections import Counter, defaultdict
from datetime import date

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import CollectionJob, DailyCollectionRun, Instrument, MarketCandleRaw, NSEReportImport, NSEReportRow
from app.services.exchange_calendar import latest_completed_session, latest_sessions
from app.services.universe import MARKET_CAP_CEILING_INR, MARKET_CAP_FLOOR_INR, enqueue_universe_candle_batch
from app.services.vcp_screening import _research_candle_admitted
from app.services.listing_dates import latest_register, listed_since


def audit(db, queue=False, as_of=None):
    settings = get_settings()
    session = latest_completed_session(db, exchange="NSE", segment="NSE_EQ")
    if session["status"] != "verified":
        raise ValueError("No verified completed session")
    latest = date.fromisoformat(session["session_date"])
    day = as_of or latest
    if day > latest or (queue and day != latest):
        raise ValueError("Recovery requires the latest verified session and audits cannot use future sessions")
    report = db.scalar(select(NSEReportImport).where(NSEReportImport.report_date == day)
                       .order_by(NSEReportImport.imported_at.desc()).limit(1))
    if not report:
        raise ValueError("No capitalization report for the completed session")
    dates = set(latest_sessions(db, exchange="NSE", segment="NSE_EQ", to_date=day,
                                count=settings.daily_initial_candle_sessions))
    if day.isoformat() not in dates:
        raise ValueError("Audit date is outside the verified NSE session calendar")
    members = db.scalars(select(NSEReportRow).where(
        NSEReportRow.archive_sha256 == report.archive_sha256, NSEReportRow.family == "market_cap",
        NSEReportRow.series == "EQ", NSEReportRow.row_payload["Category"].as_string() == "Listed",
        NSEReportRow.market_cap_inr > MARKET_CAP_FLOOR_INR, NSEReportRow.market_cap_inr < MARKET_CAP_CEILING_INR,
    ).order_by(NSEReportRow.symbol)).all()
    observations = []
    counts = Counter()
    register = latest_register(db)
    run = db.scalar(select(DailyCollectionRun).where(DailyCollectionRun.session_date == day))
    bhavcopy = (run.step_checkpoints or {}).get("bhavcopy", {}) if run else {}
    evidence = defaultdict(list)
    for job in db.scalars(select(CollectionJob).where(
        CollectionJob.operation == "collect_daily_candles", CollectionJob.source == "upstox",
        CollectionJob.requested_to_date >= date.fromisoformat(min(dates)), CollectionJob.requested_from_date <= day,
    ).order_by(CollectionJob.updated_at.desc())):
        evidence[job.company_isin].append(job)
    for offset in range(0, len(members), 50):
        batch = members[offset:offset+50]
        rows = db.execute(select(MarketCandleRaw.company_isin, Instrument.trading_symbol, MarketCandleRaw.candle_date)
            .join(Instrument, Instrument.instrument_key == MarketCandleRaw.instrument_key)
            .where(MarketCandleRaw.company_isin.in_([r.company_isin for r in batch if r.company_isin]),
                   Instrument.company_isin == MarketCandleRaw.company_isin, Instrument.exchange == "NSE",
                   Instrument.active_in_latest_master.is_(True), MarketCandleRaw.timeframe == "1D",
                   MarketCandleRaw.candle_date.between(date.fromisoformat(min(dates)), day),
                   _research_candle_admitted()))
        observed = defaultdict(set)
        for isin, symbol, observed_day in rows:
            observed[(isin, symbol)].add(observed_day.isoformat())
        pending = []
        for row in batch:
            days = observed[row.company_isin, row.symbol] & dates
            gaps = sorted(dates - days)
            listed = listed_since(register, row.company_isin, row.symbol)
            due = [s for s in gaps if not listed or listed > day.isoformat() or s >= listed]
            item = {"symbol": row.symbol, "isin": row.company_isin, "mapping_status": row.mapping_status,
                    "present_sessions": len(days), "current": day.isoformat() in days, "missing_sessions": due,
                    "verified_listing_date": listed, "pre_listing_sessions": len(gaps) - len(due)}
            if due:
                item["reason"] = ("verified_mapping_unavailable" if row.mapping_status != "mapped" else
                                  "no_admitted_candle_for_expected_session")
                reasons = defaultdict(list)
                for missing_day in due:
                    why = next((reason for reason, sessions in bhavcopy.get("historical_company_rejections", {})
                                .get(row.company_isin, {}).items() if missing_day in sessions), None)
                    job = next((j for j in evidence[row.company_isin] if j.scope.get("trading_symbol") == row.symbol
                                and j.requested_from_date.isoformat() <= missing_day <= j.requested_to_date.isoformat()), None)
                    if job:
                        why = (why + "; " if why else "") + f"upstox:{job.status}:{job.error_code or 'gap_after_request'}:{job.id}"
                    reasons[why or item["reason"]].append(missing_day)
                item["gap_evidence"] = dict(reasons)
                if row.company_isin and row.mapping_status == "mapped":
                    pending.append(row.company_isin)
            counts["eligible_listed_rows"] += 1
            counts["current"] += item["current"]
            counts["full_calendar_window"] += not gaps and len(dates) == settings.daily_initial_candle_sessions
            counts["complete_since_listing_or_window_start"] += not due and len(dates) == settings.daily_initial_candle_sessions
            observations.append(item)
        if queue and pending:
            result = enqueue_universe_candle_batch(db, company_isins=pending, exchange="NSE", from_date=None,
                to_date=day, max_batch_size=len(pending), market_cap_report_date=day, settings=settings)
            by_isin = {r["company_isin"]: r for r in result["items"]}
            for item in observations[-len(batch):]:
                if item["isin"] in by_isin:
                    item["collection"] = by_isin[item["isin"]]
    return {"session": day.isoformat(), "report_sha256": report.archive_sha256,
            "listing_register_sha256": register.content_sha256 if register else None,
            "required_sessions": settings.daily_initial_candle_sessions, "calendar_sessions": len(dates),
            "counts": dict(counts), "rows": observations}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", action="store_true")
    parser.add_argument("--session", type=date.fromisoformat)
    args = parser.parse_args()
    with SessionLocal() as db:
        report = audit(db, args.queue, args.session)
    path = get_settings().data_reports_dir / ("price_coverage_" + report["session"] + ".json")
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(report["counts"], path)

