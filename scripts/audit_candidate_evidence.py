"""Export period coverage and the persisted decision evidence for a daily run."""
import argparse
import calendar
import json
from datetime import date, datetime

from sqlalchemy import select

from app.api.routes import get_company_shareholdings
from app.config import get_settings
from app.db import SessionLocal
from app.models import CollectionJob, Company, DailyCollectionRun, FundamentalEvaluation, NormalizedFinancialRecord, SourceDocument
from app.services.filing_discovery import DISCOVER, EXTRACT


def period_end(value):
    for fmt in ("%Y-%m-%d", "%b %Y", "%B %Y"):
        try:
            parsed = datetime.strptime(value, fmt).date()
            return parsed if fmt == "%Y-%m-%d" else parsed.replace(day=calendar.monthrange(parsed.year, parsed.month)[1])
        except ValueError:
            continue
    raise ValueError(f"Unknown ownership reporting period {value!r}")


def audit(db, day):
    run = db.scalars(select(DailyCollectionRun).where(DailyCollectionRun.session_date == day)).one()
    summaries = [a["summary"] for a in run.step_checkpoints.get("previous_attempts", [])] + [run.summary_json]
    summary = next(s["autonomous_research_screening"] for s in summaries if s.get("autonomous_research_screening"))
    output = {}
    for isin in sorted(summary["candidate_collection_jobs"]):
        evaluation = db.scalar(select(FundamentalEvaluation).where(
            FundamentalEvaluation.company_isin == isin,
            FundamentalEvaluation.result_json["as_of"].as_string().startswith(day.isoformat() + "T"),
        ).order_by(FundamentalEvaluation.created_at.desc(), FundamentalEvaluation.id.desc()))
        records = db.scalars(select(NormalizedFinancialRecord).where(
            NormalizedFinancialRecord.company_isin == isin, NormalizedFinancialRecord.period_end <= day,
            NormalizedFinancialRecord.canonical_value.is_not(None),
            NormalizedFinancialRecord.validation_state.in_(("normalized", "provider_reported_unverified")),
        )).all()
        periods = {}
        for basis in ("consolidated", "standalone"):
            groups = {}
            for family, concepts, types in [
                ("annual_income", ("revenue_from_operations", "net_profit"), ("annual",)),
                ("annual_balance", ("total_assets", "total_liabilities"), ("point_in_time", "annual")),
                ("annual_cash_flow", ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow"), ("annual",)),
                ("quarterly_income", ("revenue_from_operations", "net_profit"), ("quarterly",)),
            ]:
                dates = {concept: {r.period_end for r in records if r.financial_concept == concept
                         and r.accounting_basis == basis and r.period_type in types} for concept in concepts}
                groups[family] = {k: sorted(v) for k,v in dates.items()}
                groups[family]["common_periods"] = sorted(set.intersection(*dates.values()))
            periods[basis] = groups
        shares = get_company_shareholdings(isin, 500, 0, db)
        jobs = db.scalars(select(CollectionJob).where(CollectionJob.company_isin == isin,
            CollectionJob.requested_to_date == day, CollectionJob.operation.in_((DISCOVER, EXTRACT)))
            .order_by(CollectionJob.source, CollectionJob.created_at)).all()
        docs = db.scalars(select(SourceDocument).where(SourceDocument.company_isin == isin)).all()
        output[isin] = {"company": db.get(Company, isin).legal_name, "coverage": periods,
            "ownership_periods": sorted({period_end(r["period"]) for r in shares["items"] if r["value"] is not None
                                        and period_end(r["period"]) <= day}),
            "evaluation_id": evaluation.id if evaluation else None,
            "basis": evaluation.accounting_basis if evaluation else None,
            "policy": evaluation.result_json["research_policy"] if evaluation else None,
            "documents": [{"id": d.id, "sha256": d.content_sha256, "source": d.source,
                           "index": d.metadata_json.get("index_sha256"), "parse_status": d.parse_status} for d in docs],
            "filing_jobs": [{"id": j.id, "operation": j.operation, "source": j.source,
                "url": j.scope.get("url"), "status": j.status, "error": j.error_code,
                "reason": j.error_message, "objects": j.output_refs} for j in jobs]}
    return {"session": day, "run_id": run.id, "run_status": run.status, "candidates": output}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=date.fromisoformat)
    day = parser.parse_args().session
    with SessionLocal() as db:
        report = audit(db, day)
    path = get_settings().data_reports_dir / f"candidate_evidence_{day}.json"
    path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(path, len(report["candidates"]))
