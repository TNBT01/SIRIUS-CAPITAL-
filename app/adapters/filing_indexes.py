"""Read public exchange feeds and verified investor-relations directories."""
import calendar
import json
import re
from datetime import date, datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from app.adapters.nse_filings import secure_xml
from app.core.errors import DataValidationError

BSE_REGISTRY = "https://api.bseindia.com/BseIndiaAPI/api/Result_Arch_ng/w"
BSE_INTEGRATED = "https://api.bseindia.com/BseIndiaAPI/api/Integratedfinancedata/w"
BSE_SHAREHOLDINGS = "https://api.bseindia.com/BseIndiaAPI/api/SHPQNewFormat/w"
BSE_JSON_INDEXES = {BSE_REGISTRY: ("scrip_cd", "financial"), BSE_INTEGRATED: ("scripcode", "financial"),
                    BSE_SHAREHOLDINGS: ("scripcode", "shareholding")}

NSE_JSON_INDEXES = {
    "https://www.nseindia.com/api/corporates-financial-results?index=equities&period=Quarterly": "financial",
    "https://www.nseindia.com/api/corporates-financial-results?index=equities&period=Annual": "financial",
    "https://www.nseindia.com/api/corporate-share-holdings-master?index=equities": "shareholding",
}

EXCHANGE_INDEXES = {
    "bse": ("https://www.bseindia.com/data/xml/announcements.xml",
            "https://www.bseindia.com/Data/XML/FinancialResultsFeed.aspx",
            "https://www.bseindia.com/Data/XML/ShareholdingPattern_Feed.aspx", *BSE_JSON_INDEXES),
    "nse": ("https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml", *NSE_JSON_INDEXES),
}
# Roots identify the issuer. The reporting-period URLs are discovered on each refresh.
ISSUER_DIRECTORIES = {
    "INE001B01026": ("https://krblrice.com/investor-relations/", "KRBL Limited"),
    "INE239C01020": ("https://stylam.com/investors-relation", "Stylam Industries Limited"),
    "INE489L01022": ("https://www.iiflcapital.com/investor-relations/financials", "IIFL Capital Services Limited"),
    "INE528G01035": ("https://www.yes.bank.in/about-us/investor-relations/financial-information/financial-results", "YES Bank Limited"),
    "INE691A01018": ("https://uco.bank.in/financial-results", "UCO Bank"),
    "INE732I01021": ("https://www.angelone.in/investor-relations/financials", "Angel One Limited"),
    "INE842C01021": ("https://sparkminda.com/investor-relations/financial-results", "Minda Corporation Limited"),
    "INE901L01018": ("https://alembicpharmaceuticals.com/financial-information", "Alembic Pharmaceuticals Limited"),
    "INE017A01032": ("https://greatship.com/investors.html", "The Great Eastern Shipping Company Limited"),
    "INE258A01024": ("https://www.bemlindia.in/", "BEML Limited"),
    "INE552Z01027": ("https://www.abdindia.com/", "Allied Blenders and Distillers Limited"),
    "INE660A01013": ("https://sundaramfinance.in/", "Sundaram Finance Limited"),
}
FINANCIAL = re.compile(r"financial results?|financial statements?|annual report|share\s*holding pattern|integrated filing.{0,15}financial", re.I)
DATE = r"(?:[A-Za-z]{3,9}\s+\d{1,2},?\s*\d{4}|\d{1,2}[- ./][A-Za-z]{3,9}[- ,./]+\d{4}|\d{1,2}[-./]\d{1,2}[-./]\d{4}|\d{4}-\d{2}-\d{2})"


def filing_date(value):
    value = re.sub(r"(?<=\d)(st|nd|rd|th)\b", "", value or "", flags=re.I)
    match = re.search(DATE, value)
    if match:
        value = " ".join(re.split(r"[-./, ]+", match[0].strip()))
        for fmt in ("%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y", "%d %m %Y", "%Y %m %d"):
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue
    return None


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.href = None
        self.label = []
        self.row = None
        self.cell = 0

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row, self.cell = [], 0
        elif tag == "td" and self.row is not None:
            self.cell += 1
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = []

    def handle_data(self, text):
        if self.row is not None and self.cell == 1:
            self.row.append(text)
        if self.href:
            self.label.append(text)

    def handle_endtag(self, tag):
        if tag == "tr":
            self.row = None
        if tag == "a" and self.href:
            label = " ".join(" ".join(self.label).split())
            if self.row and re.fullmatch(r"(?:view\s+)?(?:XBRL|XML)", label, re.I):
                label = " ".join(self.row).strip() + " Financial Results " + label
            if not label and self.row and self.cell == 2 and self.href.startswith("https://w3assets.angelone.in/"):
                period = "".join(self.row).strip()
                if re.fullmatch(r"FY\d{4}\s*-\s*Q[1-4]", period, re.I):
                    label = period + " Quarterly Result"
            self.links.append((self.href, label))
            self.href = None


def permitted_url(source, isin, url):
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443) or parts.fragment:
        return False
    if source == "issuer":
        entry = ISSUER_DIRECTORIES.get(isin)
        if isin == "INE732I01021" and parts.hostname == "w3assets.angelone.in":
            return parts.path.startswith("/wp-content/uploads/pdf/")
        return bool(entry and parts.hostname == urlsplit(entry[0]).hostname)
    if source == "bse":
        return parts.hostname == "www.bseindia.com" and parts.path.lower().startswith(("/xml-data/corpfiling/", "/xbrlfiles/"))
    return source == "nse" and parts.hostname in {"nsearchives.nseindia.com", "archives.nseindia.com"} and parts.path.startswith(("/corporate/", "/annual_reports/"))


def issuer_index_links(body, isin, url):
    parser = Links()
    parser.feed(body.decode("utf-8-sig"))
    links = []
    for href, label in parser.links:
        target = urljoin(url, href).split("#", 1)[0]
        if isin == "INE691A01018" and re.fullmatch(r"FY\s+20\d\d-\d\d", label) and re.fullmatch(
                r"/financial-results?-20\d\d-\d\d", urlsplit(target).path) and permitted_url("issuer", isin, target):
            links.append(target)
            continue
        if (target != url and permitted_url("issuer", isin, target)
                and not urlsplit(target).path.lower().endswith((".pdf", ".xml", ".zip"))
                and re.fullmatch(r"(?:investors?(?: relations| information| centre)?|financial(?:s| results| statements| performance)|annual reports?|quarterly results?|share\s*holding patterns?)", label, re.I)):
            links.append(target)
    return list(dict.fromkeys(links))[:8]


def directory_entries(body, isin, as_of, url=None):
    url = url or ISSUER_DIRECTORIES[isin][0]
    parser = Links()
    parser.feed(body.decode("utf-8-sig"))
    found = []
    for href, label in parser.links:
        target = urljoin(url, href)
        path = urlsplit(target).path
        uco_document = isin == "INE691A01018" and path.startswith("/documents/")
        if not permitted_url("issuer", isin, target) or not (uco_document or path.lower().endswith((".pdf", ".xml"))):
            continue
        quarter = re.search(r"Q([1-4])\s*[-_ ]?FY\s*(\d{4}|\d{2})\b", label, re.I)
        reverse = re.search(r"FY\s*(\d{4}|\d{2})\s*[-_]?\s*Q([1-4])\b", label, re.I)
        fiscal = None
        if re.search(r"results?", label, re.I):
            if quarter:
                fiscal = int(quarter[1]), int(quarter[2][-2:]) + 2000
            elif reverse:
                fiscal = int(reverse[2]), int(reverse[1][-2:]) + 2000
        if uco_document:
            years = re.fullmatch(r"/financial-results?-(20\d\d)-(\d\d)", urlsplit(url).path)
            quarter = re.fullmatch(r"Quarter\s+([1-4])", label, re.I)
            if years and quarter and int(years[2]) == (int(years[1]) + 1) % 100:
                fiscal = int(quarter[1]), int(years[1]) + 1
            elif urlsplit(url).path == "/annual-reports" and re.fullmatch(r"FY 20\d\d-\d\d", label):
                label = "Annual Report " + label
        if not label and isin == "INE901L01018" and "/quaterly-results/" in path.lower():
            label = path.rsplit("/", 1)[-1].replace("-", " ").replace("_", " ")
        if isin == "INE239C01020" and re.match(r"^Q[1-4]\b", label):
            years = re.search(r"/(\d{2})-(\d{2})/", path)
            if years and int(years[2]) == (int(years[1]) + 1) % 100:
                fiscal = int(label[1]), 2000 + int(years[2])
        if isin == "INE842C01021" and not label:
            result = re.search(r"MCL(?:Standalone|Consol)Results[_-]Q([1-4])FY(\d{2})\.pdf$", path, re.I)
            if result:
                fiscal = int(result[1]), 2000 + int(result[2])
        annual = re.fullmatch(r"(?:\d+(?:st|nd|rd|th)\s+)?Annual Report\s*:?\s*(?:FY)?\s*(\d{4})-(\d{2}|\d{4})", label, re.I)
        if fiscal:
            q, year = fiscal
            month = (6, 9, 12, 3)[q - 1]
            year -= int(q < 4)
            end, kind = date(year, month, calendar.monthrange(year, month)[1]), "quarterly"
        elif annual and int(annual[2][-2:]) == (int(annual[1]) + 1) % 100:
            end, kind = date(int(annual[1]) + 1, 3, 31), "annual"
        elif re.search(r"share\s*holding pattern", label, re.I):
            end, kind = filing_date(label), "shareholding"
        elif FINANCIAL.search(label):
            end = filing_date(label)
            kind = "annual" if re.search("annual report", label, re.I) else "quarterly"
            if not end:
                fy = re.search(r"\b(20\d{2})\s*[-–/]\s*(\d{2}|20\d{2})\b", label)
                if kind == "annual" and fy and int(fy[2][-2:]) == (int(fy[1]) + 1) % 100:
                    end = date(int(fy[1]) + 1, 3, 31)
        else:
            continue
        if end and end <= as_of:
            found.append({"url": target, "label": label, "period_end": end.isoformat(), "kind": kind})
    selected = []
    for kind, limit in (("quarterly", 8), ("annual", 5), ("shareholding", 8)):
        rows = [row for row in found if row["kind"] == kind]
        dates = sorted({row["period_end"] for row in rows}, reverse=True)[:limit]
        selected.extend(row for day in dates for row in rows if row["period_end"] == day)
    return selected


def feed_entries(body, source, isin, symbol, bse_code, as_of, index_url=""):
    root = secure_xml(body)
    if root.tag.rsplit("}", 1)[-1].lower() != "rss":
        raise ValueError("Exchange response is not an RSS filing index")
    rows = []
    for item in root.findall(".//item"):
        title = item.findtext("title") or ""
        label = title + " " + (item.findtext("description") or "")
        if source == "bse":
            code = item.findtext("scripcode")
            if not code:
                suffix = re.search(r"\((\d{6})\)\s*$", title)
                code = suffix[1] if suffix else None
            if not bse_code or code != bse_code:
                continue
        elif isin not in label and not re.search(r"(?<![\w-])" + re.escape(symbol) + r"(?![\w-])", label, re.I):
            continue
        dedicated = index_url in EXCHANGE_INDEXES["bse"][1:]
        if not dedicated and not FINANCIAL.search(label):
            continue
        url = urljoin(index_url, (item.findtext("link") or "").strip())
        if not permitted_url(source, isin, url):
            continue
        published = filing_date(item.findtext("pubDate"))
        if dedicated:
            fields = {k.strip().lower(): v.strip() for part in (item.findtext("description") or "").split("|")
                      for k, sep, v in [part.partition(":")] if sep}
            end = filing_date(fields.get("as on date") or fields.get("period end date"))
            published = filing_date(fields.get("revised filing date")) or filing_date(fields.get("submission_dt")) or published
            if not end or end > as_of or (published and published > as_of):
                continue
            entry = {"url": url, "label": label[:500], "period_end": end.isoformat(),
                     "kind": "shareholding" if "as on date" in fields else "financial"}
            if published:
                entry["published"] = published.isoformat()
            if entry["kind"] == "shareholding" and published:
                percentages = {}
                for field, category in (("pr_and_prgrp", "promoter and promoter group"),
                                        ("public_val", "public"), ("emptr", "employee trusts")):
                    raw = fields.get(field, "")
                    if re.fullmatch(r"\d+(?:\.\d+)?", raw) and 0 <= float(raw) <= 100:
                        percentages[category] = raw
                if percentages:
                    entry.update({"ownership_percentages": percentages, "scrip_code": code})
            rows.append(entry)
        elif published and published <= as_of:
            rows.append({"url": url, "label": label[:500], "published": published.isoformat(),
                         "kind": "shareholding" if re.search(r"share\s*holding", label, re.I) else "financial"})
    return rows



def registry_entries(body, isin, code, as_of, kind="financial"):
    """Interpret the official BSE registry without conflating standalone and consolidated links."""
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise DataValidationError("BSE registry is not valid JSON") from exc
    rows = payload.get("Table") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise DataValidationError("BSE registry has no filing table")
    entries = {}
    for row in rows:
        if not isinstance(row, dict):
            raise DataValidationError("BSE registry row is malformed")
        if row.get("scrip_cd") is not None and str(row["scrip_cd"]) != code:
            continue
        published = (filing_date(row.get("revised_date_time")) or filing_date(row.get("Filing_Date_Time"))
                     or filing_date(row.get("filing_date_time")))
        if not published or published > as_of or published.year < as_of.year - 6:
            continue
        links = [(row.get("stand_xbrl_link"), "standalone"), (row.get("conso_xbrl_link"), "consolidated")]
        if kind == "shareholding":
            file = row.get("XbrlFile") or ""
            if file and "/" not in file and "\\" not in file:
                file = "/XBRLFILES/SHPXBRLDataXML/" + file
            links = [(file, "ownership")]
        elif row.get("xbrlurl"):
            links.append((row["xbrlurl"], None))
        for file, basis in links:
            url = urljoin("https://www.bseindia.com/", file or "")
            if not permitted_url("bse", isin, url):
                continue
            entries[url] = {"url": url, "label": str(row.get("Quarter") or "Financial results")[:500],
                            "published": published.isoformat(), "kind": kind, "registry_basis": basis}
    return sorted(entries.values(), key=lambda entry: (entry["published"], entry["url"]), reverse=True)


def nse_registry_entries(body, isin, symbol, as_of, kind):
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise DataValidationError("NSE registry is not valid JSON") from exc
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise DataValidationError("NSE registry has no filing rows")
    found = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("symbol") != symbol:
            continue
        url = row.get("xbrl")
        if not isinstance(url, str) or not permitted_url("nse", isin, url):
            continue
        published = filing_date(row.get("broadcastDate") or row.get("filingDate"))
        if published and (published > as_of or published.year < as_of.year - 6):
            continue
        entry = {"url": url, "kind": kind, "label": str(row.get("companyName") or symbol)[:500]}
        if published:
            entry["published"] = published.isoformat()
        found[url] = entry
    return list(found.values())
