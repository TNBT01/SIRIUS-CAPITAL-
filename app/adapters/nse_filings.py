from __future__ import annotations

import random
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import httpx

from app.core.errors import DataValidationError


MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
CLASSIFIER_VERSION = "nse-filing-v1"
_SAFE_RESPONSE_HEADERS = {"date", "retry-after", "content-type", "content-length", "last-modified", "etag", "x-request-id", "x-reference-id"}


@dataclass(frozen=True)
class NSEListingEntry:
    company_isin: str
    company_name: str
    source_url: str
    reporting_period_label: str
    period_start: date | None
    period_end: date
    filing_date: date
    audited_status: str
    accounting_basis: str
    revision_identity: str


@dataclass(frozen=True)
class NSEFilingCandidate:
    company_isin: str
    company_name: str
    exchange: str
    source: str
    source_document_id: str
    source_url: str
    document_type: str
    reporting_period_label: str
    period_start: date | None
    period_end: date
    filing_date: date
    audited_status: str
    accounting_basis: str
    revision_identity: str


@dataclass(frozen=True)
class NSEDownload:
    status: int | None
    body: bytes
    content_type: str
    headers: dict[str, str]
    duration_ms: int
    error_code: str | None = None
    error_class: str | None = None
    classification: str | None = None


@dataclass(frozen=True)
class IXBRLFact:
    raw_label: str
    normalized_metric_name: str
    qname: str
    context_ref: str
    unit_ref: str | None
    dimensions: dict[str, str]
    value_raw: str
    numeric_value: Decimal | None
    text_value: str | None
    unit: str | None
    period_start: date | None
    period_end: date


class NSEFilingAdapter:
    source = "nse"
    adapter_family = "filing"

    def __init__(self, client_factory=None):
        self.client_factory = client_factory or (
            lambda: httpx.Client(timeout=30, follow_redirects=False, headers={"User-Agent": "SiriusCapital/0.1 local filing collector"})
        )

    def discover(self, entry: NSEListingEntry) -> NSEFilingCandidate:
        document_id = _approved_document_id(entry.source_url)
        isin = entry.company_isin.strip().upper()
        if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin) or not entry.company_name.strip():
            raise DataValidationError("NSE filing metadata has no valid issuer identity")
        if entry.period_start is not None and entry.period_start > entry.period_end:
            raise DataValidationError("NSE filing period starts after its end date")
        if entry.filing_date < entry.period_end:
            raise DataValidationError("NSE filing date precedes the reported period end")
        if entry.audited_status not in {"audited", "unaudited"}:
            raise DataValidationError("NSE listing must state whether the filing is audited")
        if entry.accounting_basis not in {"standalone", "consolidated"}:
            raise DataValidationError("NSE listing must state standalone or consolidated basis")
        if not entry.reporting_period_label.strip():
            raise DataValidationError("NSE listing has no reporting-period label")
        if not re.fullmatch(r"(?:original|revised:[A-Za-z0-9._-]+)", entry.revision_identity):
            raise DataValidationError("NSE listing has no valid original/revision identity")
        return NSEFilingCandidate(
            company_isin=isin,
            company_name=entry.company_name.strip(),
            exchange="NSE",
            source=self.source,
            source_document_id=document_id,
            source_url=entry.source_url,
            document_type=("annual_report_pdf" if "/annual_reports/" in entry.source_url else
                           "financial_results_pdf" if document_id.lower().endswith(".pdf") else
                           "financial_xbrl" if document_id.lower().endswith(".xml") else
                           "integrated_filing_financial_ixbrl"),
            reporting_period_label=entry.reporting_period_label.strip(),
            period_start=entry.period_start,
            period_end=entry.period_end,
            filing_date=entry.filing_date,
            audited_status=entry.audited_status,
            accounting_basis=entry.accounting_basis,
            revision_identity=entry.revision_identity,
        )

    def download(self, candidate: NSEFilingCandidate) -> NSEDownload:
        if candidate.source != self.source or candidate.exchange != "NSE":
            raise DataValidationError("NSE filing candidate has an unsupported source or exchange")
        if _approved_document_id(candidate.source_url) != candidate.source_document_id:
            raise DataValidationError("NSE filing candidate document identity does not match its source URL")
        started = time.monotonic()
        try:
            with self.client_factory() as client, client.stream("GET", candidate.source_url, follow_redirects=False) as response:
                headers = {key.lower(): value[:256] for key, value in response.headers.items() if key.lower() in _SAFE_RESPONSE_HEADERS}
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if response.status_code != 200:
                    body = _read_prefix(response, 2048)
                    classification = _classify(response.status_code, body)
                    return NSEDownload(
                        response.status_code, body, content_type, headers, _elapsed_ms(started),
                        error_code=f"nse_http_{response.status_code}",
                        error_class=classification,
                        classification=classification,
                    )
                if content_type not in {"text/html", "application/xhtml+xml", "application/xml",
                                        "text/xml", "application/xbrl+xml", "application/pdf", "application/octet-stream"}:
                    return NSEDownload(
                        response.status_code, _read_prefix(response, 2048), content_type, headers, _elapsed_ms(started),
                        error_code="unexpected_content_type", error_class="unexpected_200_body",
                        classification="unexpected_200_body",
                    )
                body = bytearray()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > MAX_DOCUMENT_BYTES:
                        return NSEDownload(
                            response.status_code, bytes(body[:2048]), content_type, headers, _elapsed_ms(started),
                            error_code="document_too_large", error_class="document_too_large",
                            classification="unexpected_200_body",
                        )
                    body.extend(chunk)
                if not body:
                    return NSEDownload(
                        response.status_code, b"", content_type, headers, _elapsed_ms(started),
                        error_code="empty_document", error_class="unexpected_200_body",
                        classification="unexpected_200_body",
                    )
                return NSEDownload(response.status_code, bytes(body), content_type, headers, _elapsed_ms(started))
        except httpx.TimeoutException:
            return NSEDownload(None, b"", "", {}, _elapsed_ms(started), "transient_timeout", "timeout", "transient_timeout")
        except httpx.RequestError:
            return NSEDownload(None, b"", "", {}, _elapsed_ms(started), "transient_transport_error", "transport_error", "transient_transport_error")


def parse_ixbrl(body: bytes, candidate: NSEFilingCandidate) -> list[IXBRLFact]:
    try:
        parser = _InlineXBRLParser()
        parser.feed(body.decode("utf-8-sig"))
        parser.close()
    except (UnicodeDecodeError, ValueError) as exc:
        raise DataValidationError("NSE iXBRL document could not be decoded") from exc
    if not parser.facts:
        raise DataValidationError("NSE iXBRL document contains no inline XBRL facts")
    if candidate.company_isin.casefold() not in " ".join(parser.visible_text).casefold():
        raise DataValidationError("NSE iXBRL document does not identify the expected issuer")

    facts = []
    seen = {}
    for raw in parser.facts:
        context_ref = raw["context_ref"]
        context = parser.contexts.get(context_ref)
        if context is None or context.get("period_end") is None:
            raise DataValidationError("NSE iXBRL fact references a missing or periodless context")
        period_start = context.get("period_start")
        period_end = context["period_end"]
        if (period_start and period_start > period_end) or period_end > candidate.period_end:
            raise DataValidationError("NSE iXBRL fact period is inconsistent with the filing metadata")
        unit_ref = raw.get("unit_ref")
        unit = parser.units.get(unit_ref) if unit_ref else None
        numeric_value = raw["numeric_value"]
        if raw["tag"] == "ix:nonfraction" and not unit:
            raise DataValidationError("NSE numeric fact references a missing unit")
        label = raw["raw_label"].strip()
        qname = raw["qname"].strip()
        if not label or not qname:
            raise DataValidationError("NSE iXBRL fact is missing its source label or QName")
        fact = IXBRLFact(
            raw_label=label,
            normalized_metric_name=" ".join(unicodedata.normalize("NFKC", label).casefold().split()),
            qname=qname,
            context_ref=context_ref,
            unit_ref=unit_ref,
            dimensions=context["dimensions"],
            value_raw=raw["value_raw"],
            numeric_value=numeric_value,
            text_value=raw["value_raw"] if raw["tag"] == "ix:nonnumeric" else None,
            unit=unit,
            period_start=period_start,
            period_end=period_end,
        )
        key = (fact.qname, fact.context_ref, fact.unit_ref, tuple(sorted(fact.dimensions.items())))
        if key in seen and seen[key] != fact:
            raise DataValidationError("NSE iXBRL contains conflicting values for one fact identity")
        if key not in seen:
            seen[key] = fact
            facts.append(fact)
    if not any(fact.period_end == candidate.period_end for fact in facts):
        raise DataValidationError("NSE iXBRL facts do not contain the filing's reported period end")
    return facts


def parse_financial_document(body: bytes, candidate: NSEFilingCandidate) -> list[IXBRLFact]:
    """Choose the filing parser from document contents, not its listing filename."""
    if len(body) > MAX_DOCUMENT_BYTES:
        raise DataValidationError("Filing exceeds document size limit")
    if body.startswith(b"%PDF-"):
        from app.adapters.financial_pdf import parse_financial_pdf
        return parse_financial_pdf(body, candidate)
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DataValidationError("NSE financial document is not UTF-8 text") from exc
    if re.search(r"<\s*[\w.-]+:ix:(?:nonfraction|nonnumeric)\b|<\s*ix:(?:nonfraction|nonnumeric)\b", text, re.I):
        return parse_ixbrl(body, candidate)
    if re.search(r"<\s*(?:[\w.-]+:)?xbrl\b", text, re.I):
        return _parse_xbrl(body, candidate)
    if re.search(r"<\s*table\b", text, re.I):
        return _parse_indas_html(text, candidate)
    raise DataValidationError("NSE financial document is neither XBRL nor a supported financial-table HTML filing")


class _NoDoctype(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise DataValidationError("Document type declarations are prohibited in financial XML")


def secure_xml(body):
    try:
        return ET.fromstring(body, parser=ET.XMLParser(target=_NoDoctype()))
    except ET.ParseError as exc:
        raise DataValidationError("Malformed financial XML") from exc


def _parse_xbrl(body: bytes, candidate: NSEFilingCandidate) -> list[IXBRLFact]:
    root = secure_xml(body)
    if root.tag != "{http://www.xbrl.org/2003/instance}xbrl":
        raise DataValidationError("Financial XML has no XBRL instance root")
    contexts = {}
    units = {}
    identifiers = []
    for element in root.iter():
        name = _xml_local_name(element.tag)
        if name == "context":
            period = next((child for child in element.iter() if _xml_local_name(child.tag) == "period"), None)
            dates = {_xml_local_name(child.tag): (child.text or "").strip() for child in (period if period is not None else ())}
            try:
                end = date.fromisoformat(dates.get("endDate") or dates.get("instant") or "")
                start = date.fromisoformat(dates["startDate"]) if dates.get("startDate") else None
            except ValueError as exc:
                raise DataValidationError("NSE XBRL context contains an invalid reporting date") from exc
            dimensions = {}
            for member in element.iter():
                member_name = _xml_local_name(member.tag)
                if member_name in {"explicitMember", "typedMember"}:
                    dimension = member.attrib.get("dimension", "")
                    dimensions[dimension] = " ".join("".join(member.itertext()).split())
            context_id = element.attrib.get("id", "")
            if not context_id or (start and start > end):
                raise DataValidationError("NSE XBRL context has invalid identity or period")
            if context_id in contexts:
                raise DataValidationError("Duplicate XBRL context identifier")
            issuer = next((node.text for node in element.iter() if _xml_local_name(node.tag) == "identifier"), "")
            if re.fullmatch(r"IN[A-Z0-9]{10}", (issuer or "").strip()) and issuer.strip() != candidate.company_isin:
                raise DataValidationError("XBRL context belongs to another issuer")
            contexts[context_id] = (start, end, dimensions)
        elif name == "unit":
            unit_id = element.attrib.get("id", "")
            measures = ["".join(item.itertext()).strip() for item in element.iter() if _xml_local_name(item.tag) == "measure"]
            if unit_id and measures:
                if unit_id in units:
                    raise DataValidationError("Duplicate XBRL unit identifier")
                denominator = next((node for node in element.iter() if _xml_local_name(node.tag) == "unitDenominator"), None)
                units[unit_id] = ("INR/share" if denominator is not None and measures == ["iso4217:INR", "xbrli:shares"]
                                  else "/".join(measures) if denominator is not None else "*".join(measures))
        elif name == "identifier" and element.text:
            identifiers.append(element.text.strip())
    if candidate.company_isin.casefold() not in " ".join(identifiers + list(root.itertext())).casefold():
        raise DataValidationError("NSE XBRL document does not identify the expected issuer")
    facts = []
    for element in root.iter():
        context_ref = element.attrib.get("contextRef")
        if not context_ref or _xml_local_name(element.tag) in {"context", "unit"}:
            continue
        if list(element):
            continue
        context = contexts.get(context_ref)
        if context is None:
            raise DataValidationError("NSE XBRL fact references a missing context")
        start, end, dimensions = context
        if end > candidate.period_end:
            raise DataValidationError("NSE XBRL fact period is after the filing period")
        raw = (element.text or "").strip()
        unit_ref = element.attrib.get("unitRef")
        unit = units.get(unit_ref) if unit_ref else None
        if unit_ref and unit is None:
            raise DataValidationError("NSE XBRL fact references a missing unit")
        nil = element.attrib.get("{http://www.w3.org/2001/XMLSchema-instance}nil", "false").casefold() in {"true", "1"}
        numeric = _decimal_or_none(raw) if unit_ref and not nil else None
        if unit_ref and not nil and (numeric is None or not numeric.is_finite()):
            raise DataValidationError("Invalid numeric financial XBRL fact")
        qname = _xml_qname(element.tag)
        label = qname.rsplit(":", 1)[-1]
        facts.append(IXBRLFact(
            raw_label=label,
            normalized_metric_name=" ".join(unicodedata.normalize("NFKC", label).casefold().split()),
            qname=qname,
            context_ref=context_ref,
            unit_ref=unit_ref,
            dimensions=dimensions,
            value_raw=raw,
            numeric_value=numeric,
            text_value=None if numeric is not None or nil else raw,
            unit=unit,
            period_start=start,
            period_end=end,
        ))
    if not facts or not any(fact.period_end == candidate.period_end for fact in facts):
        raise DataValidationError("NSE XBRL document has no facts for the filing period")
    unique = {}
    for fact in facts:
        key = (fact.qname, fact.context_ref, fact.unit_ref)
        if key in unique and (unique[key].numeric_value, unique[key].text_value) != (fact.numeric_value, fact.text_value):
            raise DataValidationError("Conflicting duplicate financial XBRL fact")
        unique[key] = fact
    return list(unique.values())


class _FinancialHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.depth = 0
        self.rows = []
        self.cells = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        tag = tag.casefold()
        if tag == "table":
            if self.depth == 0:
                self.rows = []
            self.depth += 1
        elif self.depth == 1 and tag == "tr":
            self.cells = []
        elif self.depth == 1 and tag in {"td", "th"}:
            self.cell = []

    def handle_data(self, data):
        if self.depth == 1 and self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        tag = tag.casefold()
        if self.depth == 1 and tag in {"td", "th"} and self.cell is not None:
            self.cells.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif self.depth == 1 and tag == "tr" and self.cells:
            self.rows.append(self.cells)
        elif tag == "table" and self.depth:
            self.depth -= 1
            if self.depth == 0:
                self.tables.append(self.rows)


def indas_tables(text):
    parser = _FinancialHTMLParser()
    try:
        parser.feed(text)
        parser.close()
    except ValueError as exc:
        raise DataValidationError("NSE financial-table HTML could not be parsed") from exc
    metadata = {}
    for table in parser.tables:
        for row in table:
            if len(row) >= 2:
                metadata[_normalize_html(row[0])] = " ".join(row[1:]).strip()
        if metadata.get("isin"):
            break
    return parser.tables, metadata


def _parse_indas_html(text: str, candidate: NSEFilingCandidate) -> list[IXBRLFact]:
    tables, metadata = indas_tables(text)
    if metadata.get("isin", "").upper() != candidate.company_isin:
        raise DataValidationError("NSE financial-table HTML does not identify the expected ISIN")
    if "inr" not in metadata.get("description of presentation currency", "").casefold():
        raise DataValidationError("NSE financial-table filing has an unsupported presentation currency")
    basis = _basis(metadata.get("nature of report standalone or consolidated", ""))
    audited = _audit(metadata.get("whether results are audited or unaudited for the quarter ended", ""))
    if basis != candidate.accounting_basis or audited != candidate.audited_status:
        raise DataValidationError("NSE financial-table filing basis or audit status conflicts with listing metadata")
    rounding = metadata.get("level of rounding used in financial results", "")
    rounding_match = re.search(r"\b(lakhs?|crores?|rupees?|millions?)\b", rounding, re.I)
    if not rounding_match:
        raise DataValidationError("NSE financial-table filing has no supported amount unit")
    amount_unit = _money_unit(rounding_match.group(1))
    report_type = metadata.get("reporting type", "").casefold()
    facts = []
    seen_period = False
    for table_index, table in enumerate(tables):
        header_index = next((i for i, row in enumerate(table) if _period_headers(row)), None)
        if header_index is None:
            continue
        header = table[header_index]
        columns = _period_columns(header, report_type)
        if not columns:
            continue
        row_metadata = {}
        for row_index in range(header_index + 1, len(table)):
            row = table[row_index]
            label, code = _row_label(row)
            key = _normalize_html(label)
            if key.startswith("date of start of reporting period"):
                row_metadata["start"] = _column_values(row, header, columns)
            elif key.startswith("date of end of reporting period"):
                row_metadata["end"] = _column_values(row, header, columns)
            elif key.startswith("whether results are audited or unaudited"):
                row_metadata["audit"] = _column_values(row, header, columns)
            elif key.startswith("nature of report standalone or consolidated"):
                row_metadata["basis"] = _column_values(row, header, columns)
        if "start" not in row_metadata or "end" not in row_metadata:
            raise DataValidationError(f"NSE financial table {table_index} is missing reporting-period dates")
        current = next((column for column in columns if column["type"] not in {"year_to_date", "comparative"}), columns[0])
        current_key = str(current["index"])
        starts = row_metadata["start"].get(current_key)
        ends = row_metadata["end"].get(current_key)
        try:
            current_start = _report_date(starts)
            current_end = _report_date(ends)
        except ValueError as exc:
            raise DataValidationError(f"NSE financial table {table_index} has invalid current-period dates") from exc
        if current_end != candidate.period_end or (candidate.period_start and current_start != candidate.period_start):
            raise DataValidationError("NSE financial-table reporting dates conflict with the filing metadata")
        seen_period = True
        for column in columns:
            column_key = str(column["index"])
            end_raw = row_metadata["end"].get(column_key)
            start_raw = row_metadata["start"].get(column_key)
            if not end_raw:
                continue
            try:
                period_end = _report_date(end_raw)
                period_start = _report_date(start_raw) if start_raw else candidate.period_start
            except ValueError as exc:
                raise DataValidationError(f"NSE financial table {table_index} has invalid period dates") from exc
            if period_end > candidate.period_end or (period_start and period_start > period_end):
                raise DataValidationError("NSE financial-table column has an invalid or future reporting period")
            if row_metadata.get("basis", {}).get(column_key):
                if _basis(row_metadata["basis"][column_key]) != candidate.accounting_basis:
                    raise DataValidationError("NSE financial-table accounting basis changes between columns")
            if row_metadata.get("audit", {}).get(column_key):
                _audit(row_metadata["audit"][column_key])
        section_path = []
        for row_index in range(header_index + 1, len(table)):
            row = table[row_index]
            label, code = _row_label(row)
            normalized_label = _normalize_html(label)
            if not label or normalized_label.startswith(("date of start of reporting period", "date of end of reporting period", "whether results are audited", "nature of report standalone or consolidated")):
                continue
            values = _column_values(row, header, columns)
            parsed_values = {}
            invalid = []
            for key, raw in values.items():
                try:
                    parsed_values[key] = _parse_indian_decimal(raw)
                except InvalidOperation:
                    invalid.append(raw)
            has_number = any(value is not None for value in parsed_values.values())
            if invalid:
                if has_number:
                    raise DataValidationError(f"NSE financial table {table_index}, row {row_index} mixes numeric and nonnumeric period values")
                if code and not _looks_like_metric(label):
                    section_path = _update_section(section_path, code, label)
                continue
            if not has_number and all(not value.strip() for value in values.values()):
                if code and not _looks_like_metric(label):
                    section_path = _update_section(section_path, code, label)
                    continue
            for column in columns:
                column_key = str(column["index"])
                if column_key not in values:
                    continue
                raw = values[column_key]
                share_unit = bool(re.search(r"\b(per share|face value|earnings per share|eps)\b", label, re.I))
                unit = "INR_per_share" if share_unit else amount_unit
                unit_ref = "html_" + unit
                qname = "nse-html:" + re.sub(r"[^a-z0-9]+", "_", normalized_label).strip("_")[:200]
                dimensions = {
                    "html_table": str(table_index),
                    "html_row": str(row_index),
                    "section_path": " > ".join(section_path),
                    "period_type": column["type"],
                    "period_label": column["label"],
                }
                facts.append(IXBRLFact(
                    raw_label=label,
                    normalized_metric_name=normalized_label,
                    qname=qname,
                    context_ref=f"nsehtml_t{table_index}_r{row_index}_c{column_key}",
                    unit_ref=unit_ref,
                    dimensions=dimensions,
                    value_raw=raw,
                    numeric_value=parsed_values.get(column_key),
                    text_value=None,
                    unit=unit,
                    period_start=_report_date(row_metadata["start"][column_key]) if row_metadata["start"].get(column_key) else candidate.period_start,
                    period_end=_report_date(row_metadata["end"][column_key]),
                ))
    if not seen_period or not facts:
        raise DataValidationError("NSE IndAS HTML has no supported dated financial-result tables")
    return facts


def _period_headers(row):
    values = [_normalize_html(cell) for cell in row]
    return any("particular" in value for value in values) and any("ended" in value or "year to date" in value for value in values)


def _period_columns(header, report_type):
    result = []
    for index, label in enumerate(header):
        normalized = _normalize_html(label)
        if index == 0 or "particular" in normalized or not any(word in normalized for word in ("ended", "year to date", "current period", "previous period")):
            continue
        if "year to date" in normalized:
            kind = "year_to_date"
        elif any(word in normalized for word in ("previous", "comparative", "prior")):
            kind = "comparative"
        elif "annual" in report_type or "yearly" in report_type or "year ended" in normalized:
            kind = "annual"
        elif "quarter" in report_type:
            kind = "quarterly"
        else:
            kind = "interim"
        result.append({"index": index, "type": kind, "label": label})
    return result


def _column_values(row, header, columns):
    offset = max(0, len(row) - len(header))
    return {str(column["index"]): row[column["index"] + offset].strip() if column["index"] + offset < len(row) else ""
            for column in columns}


def _row_label(row):
    if len(row) > 1 and row[0].strip() and _normalize_html(row[0]) in {"a", "b", "c", "d"}:
        return row[1].strip(), row[0].strip()
    if len(row) > 1 and row[0].strip() and (re.fullmatch(r"\d+|\([a-z]\)|[ivx]+", row[0].strip(), re.I)):
        return row[1].strip(), row[0].strip()
    for index, value in enumerate(row):
        if value.strip() and _parse_indian_decimal_or_none(value) is ...:
            return value.strip(), row[0].strip() if index > 0 else ""
    return "", row[0].strip() if row else ""


def _parse_indian_decimal_or_none(value):
    try:
        return _parse_indian_decimal(value)
    except InvalidOperation:
        return ...


def _parse_indian_decimal(value):
    raw = " ".join((value or "").replace("\xa0", " ").split())
    if not raw or raw.casefold() in {"-", "—", "–", "na", "n/a"}:
        return None
    negative = raw.startswith("(") and raw.endswith(")")
    token = raw[1:-1].strip() if negative else raw
    grouped = r"(?:\d{1,2}(?:,\d{2})*,\d{3}|\d{1,3}(?:,\d{3})+)"
    if not re.fullmatch(rf"[+-]?(?:\d+|{grouped})(?:\.\d+)?", token):
        raise InvalidOperation
    number = Decimal(token.replace(",", ""))
    return -number if negative else number


def _normalize_html(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def _report_date(value):
    value = (value or "").strip()
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    raise ValueError(value)


def _money_unit(value):
    normalized = value.casefold().rstrip("s")
    return {"lakh": "INR_lakhs", "crore": "INR_crores", "rupee": "INR", "million": "INR_millions"}[normalized]


def _basis(value):
    normalized = value.casefold()
    if "consolidated" in normalized:
        return "consolidated"
    if "standalone" in normalized:
        return "standalone"
    raise DataValidationError("NSE financial table has an ambiguous accounting basis")


def _audit(value):
    normalized = value.casefold()
    if "unaudited" in normalized:
        return "unaudited"
    if "audited" in normalized:
        return "audited"
    raise DataValidationError("NSE financial table has an ambiguous audit status")


def _looks_like_metric(label):
    return bool(re.search(r"\b(revenue|income|profit|loss|expense|capital|ratio|share|eps|asset|liabilit|cash flow|tax)\b", label, re.I))


def _update_section(path, code, label):
    if re.fullmatch(r"\d+", code.strip()):
        return [label]
    if path:
        return path[:-1] + [label]
    return [label]


def _xml_local_name(tag):
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def _xml_qname(tag):
    if tag.startswith("{"):
        namespace, local = tag[1:].split("}", 1)
        return f"{namespace}:{local}"
    return tag


class _InlineXBRLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.contexts = {}
        self.units = {}
        self.facts = []
        self.visible_text = []
        self.row_cells = []
        self.cell_text = []
        self.context = None
        self.unit = None
        self.context_field = None
        self.dimension = None
        self.fact = None

    def handle_starttag(self, tag, attrs):
        attrs = {key.casefold(): value or "" for key, value in attrs}
        tag = tag.casefold()
        if tag == "tr":
            self.row_cells = []
        elif tag in {"td", "th"}:
            self.cell_text = []
        if tag in {"xbrli:context", "context"}:
            self.context = {"id": attrs.get("id"), "dimensions": {}}
        elif self.context is not None and tag in {"xbrli:startdate", "startdate", "xbrli:instant", "instant", "xbrli:enddate", "enddate"}:
            self.context_field = tag.rsplit(":", 1)[-1]
            self.context["_field_text"] = []
        elif self.context is not None and tag in {"xbrldi:explicitmember", "explicitmember", "xbrldi:typedmember", "typedmember"}:
            self.dimension = {"name": attrs.get("dimension", ""), "text": []}
        if tag in {"xbrli:unit", "unit"}:
            self.unit = {"id": attrs.get("id"), "text": []}
        if tag in {"ix:nonfraction", "ix:nonnumeric"}:
            label_cells = [" ".join(item.split()) for item in self.row_cells + ["".join(self.cell_text)]]
            labels = [item for item in label_cells if item and _decimal_or_none(item) is None]
            self.fact = {
                "tag": tag,
                "attrs": attrs,
                "raw_label": labels[-1] if labels else "",
                "text": [],
            }

    def handle_data(self, data):
        self.visible_text.append(data)
        if self.cell_text is not None:
            self.cell_text.append(data)
        if self.fact is not None:
            self.fact["text"].append(data)
        if self.context_field is not None and self.context is not None:
            self.context["_field_text"].append(data)
        if self.dimension is not None:
            self.dimension["text"].append(data)
        if self.unit is not None:
            self.unit["text"].append(data)

    def handle_endtag(self, tag):
        tag = tag.casefold()
        if tag in {"ix:nonfraction", "ix:nonnumeric"} and self.fact is not None:
            self._finish_fact()
        if self.context_field is not None and tag.rsplit(":", 1)[-1] == self.context_field:
            value = "".join(self.context.pop("_field_text", [])).strip()
            field = "period_start" if self.context_field == "startdate" else "period_end"
            self.context[field] = date.fromisoformat(value)
            self.context_field = None
        if self.dimension is not None and tag.endswith(("explicitmember", "typedmember")):
            self.context["dimensions"][self.dimension["name"]] = "".join(self.dimension["text"]).strip()
            self.dimension = None
        if tag in {"xbrli:context", "context"} and self.context is not None:
            if self.context.get("id"):
                self.contexts[self.context["id"]] = self.context
            self.context = None
        if tag in {"xbrli:unit", "unit"} and self.unit is not None:
            value = " ".join("".join(self.unit["text"]).split())
            if self.unit.get("id"):
                self.units[self.unit["id"]] = value
            self.unit = None
        if tag in {"td", "th"}:
            self.row_cells.append("".join(self.cell_text))
            self.cell_text = []

    def _finish_fact(self):
        attrs = self.fact["attrs"]
        raw_value = "".join(self.fact["text"]).strip()
        numeric = None
        if self.fact["tag"] == "ix:nonfraction" and attrs.get("xsi:nil", attrs.get("nil", "false")).casefold() not in {"true", "1"}:
            numeric = _parse_ixbrl_decimal(raw_value, attrs)
        self.facts.append({
            "tag": self.fact["tag"],
            "qname": attrs.get("name", ""),
            "context_ref": attrs.get("contextref", ""),
            "unit_ref": attrs.get("unitref") or None,
            "raw_label": self.fact["raw_label"],
            "value_raw": raw_value,
            "numeric_value": numeric,
        })
        self.fact = None


def _read_prefix(response, maximum: int) -> bytes:
    result = bytearray()
    for chunk in response.iter_bytes(chunk_size=1024):
        result.extend(chunk[:maximum - len(result)])
        if len(result) >= maximum:
            break
    return bytes(result)


def _parse_ixbrl_decimal(value: str, attrs: dict[str, str]) -> Decimal:
    normalized = value.strip().replace(",", "").replace(" ", "")
    negative = normalized.startswith("(") and normalized.endswith(")")
    if negative:
        normalized = normalized[1:-1]
    try:
        number = Decimal(normalized)
        scale = int(attrs.get("scale", "0") or "0")
    except (InvalidOperation, ValueError) as exc:
        raise DataValidationError("NSE iXBRL contains a malformed numeric value") from exc
    if not number.is_finite() or abs(scale) > 30:
        raise DataValidationError("Invalid inline XBRL number or scale")
    number *= Decimal(10) ** scale
    if negative or attrs.get("sign") == "-":
        number = -abs(number)
    return number


def _decimal_or_none(value: str) -> Decimal | None:
    normalized = value.strip().replace(",", "").replace(" ", "")
    if normalized.startswith("(") and normalized.endswith(")"):
        normalized = normalized[1:-1]
    try:
        return Decimal(normalized)
    except InvalidOperation:
        return None


def _classify(status: int, body: bytes) -> str:
    if status != 403:
        return "429" if status == 429 else "transient_5xx" if status >= 500 else f"http_{status}"
    text = body[:2048].decode("utf-8", errors="ignore").casefold()
    if any(marker in text for marker in ("captcha", "challenge", "akamai", "bot detection")):
        return "403-challenge"
    if "ip reputation" in text or "ip address reputation" in text:
        return "403-IP-reputation"
    if "autonomous system number" in text or re.search(r"\basn\b", text):
        return "403-ASN"
    return "403-unclassified"


def retry_delay(download: NSEDownload, attempt: int) -> float | None:
    if download.classification == "429":
        value = download.headers.get("retry-after", "")
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(1.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            try:
                return max(1.0, float(value))
            except ValueError:
                return 1.0
    if download.classification in {"transient_5xx", "transient_timeout", "transient_transport_error"}:
        ceiling = min(0.5 * (2 ** max(0, attempt - 1)), 5.0)
        return random.uniform(ceiling / 2, ceiling)
    return None


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _approved_document_id(source_url: str) -> str:
    parsed = urlsplit(source_url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise DataValidationError("NSE filing URL has an invalid port") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname != "nsearchives.nseindia.com"
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"/(?:corporate/ixbrl/[\w.-]+_ixbrl_web\.html|corporate/(?:xbrl/|ixbrl/)?[\w.-]+\.xml|(?:corporate|annual_reports)/[\w.-]+\.pdf)", parsed.path, re.I)
    ):
        raise DataValidationError("NSE filing URL is outside the approved static iXBRL archive")
    return PurePosixPath(parsed.path).name
