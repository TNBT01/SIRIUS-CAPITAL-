import json
from datetime import date
from app.adapters.filing_indexes import registry_entries


def test_registry_preserves_both_bases_and_rejects_future_or_untrusted_links():
    body = json.dumps({"Table":[{"scrip_cd":"543235", "Filing_Date_Time":"2026-10-15T17:30:00",
        "stand_xbrl_link":"/XBRLFILES/a.xml", "conso_xbrl_link":"/XBRLFILES/b.xml"},
        {"Filing_Date_Time":"2027-01-01", "stand_xbrl_link":"/XBRLFILES/future.xml"},
        {"Filing_Date_Time":"2026-10-15", "stand_xbrl_link":"https://other.test/a.xml"},
        {"scrip_cd":"111111", "Filing_Date_Time":"2026-10-15", "stand_xbrl_link":"/XBRLFILES/wrong.xml"}]}).encode()
    rows = registry_entries(body,"INE732I01021","543235",date(2026,12,4))
    assert len(rows) == 2
    assert {row["registry_basis"] for row in rows} == {"standalone","consolidated"}
    assert all(row["published"] == "2026-10-15" for row in rows)


def test_queue_prefers_catalogs_and_xml_before_pdf(db):
    from app.models import Company
    from app.services.filing_discovery import _queue, DISCOVER, EXTRACT
    from app.services.scheduler import claim_next_job
    isin = "INE732I01021"
    db.add(Company(isin=isin, legal_name="Issuer"))
    db.flush()
    day = date(2026,12,3)
    pdf = _queue(db, isin, "issuer", EXTRACT, day, {"url":"https://issuer.test/a.pdf"}, ["pdf"])
    xml = _queue(db, isin, "issuer", EXTRACT, day, {"url":"https://issuer.test/a.xml"}, ["xml"])
    catalog = _queue(db, isin, "issuer", DISCOVER, day, {"url":"https://issuer.test/"}, ["catalog"])
    db.commit()
    assert claim_next_job(db).id == catalog["job_id"]
    assert claim_next_job(db).id == xml["job_id"]
    assert claim_next_job(db).id == pdf["job_id"]


def test_issuer_xml_link_inherits_reporting_period_from_row():
    from app.adapters.filing_indexes import directory_entries
    body = b'<tr><td>Q2FY27</td><td><a href="/quarter.xml">XBRL</a></td></tr>'
    row, = directory_entries(body, "INE017A01032", date(2026,12,4))
    assert row["period_end"] == "2026-09-30" and row["url"].endswith(".xml")


def test_shareholding_registry_keeps_publication_and_ownership_identity():
    body=json.dumps({"Table":[{"XbrlFile":"report.xml", "filing_date_time":"2026-10-15T12:00:00"},
        {"XbrlFile":"future.xml", "filing_date_time":"2026-10-15", "revised_date_time":"2027-01-01"}]}).encode()
    row, = registry_entries(body,"INE732I01021","543235",date(2026,12,4),"shareholding")
    assert row["kind"] == "shareholding" and row["registry_basis"] == "ownership"
    assert row["url"] == "https://www.bseindia.com/XBRLFILES/SHPXBRLDataXML/report.xml"


def test_nse_json_catalog_validates_symbol_host_and_availability():
    from app.adapters.filing_indexes import nse_registry_entries
    body=json.dumps([{"symbol":"ISSUER","xbrl":"https://nsearchives.nseindia.com/corporate/result.xml","broadcastDate":"15-Oct-2026"},
        {"symbol":"OTHER","xbrl":"https://nsearchives.nseindia.com/corporate/wrong.xml"},
        {"symbol":"ISSUER","xbrl":"https://other.test/wrong.xml"},
        {"symbol":"ISSUER","xbrl":"https://nsearchives.nseindia.com/corporate/future.xml","broadcastDate":"01-Jan-2027"}]).encode()
    row, = nse_registry_entries(body,"INE732I01021","ISSUER",date(2026,12,4),"financial")
    assert row["url"].endswith("/result.xml") and row["published"] == "2026-10-15"
