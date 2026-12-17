"""Extract explicitly labelled INR statement columns and their physical PDF locations."""

import calendar
import hashlib
import os
import tempfile
import re
from datetime import date, datetime
from decimal import Decimal

import pymupdf

from app.adapters.nse_filings import IXBRLFact
from app.core.errors import DataValidationError


def scanned_page(page):
    """Add a local OCR text layer while retaining the rendered page as evidence."""
    from app.config import get_settings
    tessdata = get_settings().data_objects_dir.parent / "tessdata"
    if not (tessdata / "eng.traineddata").is_file():
        raise DataValidationError("Scanned financial PDF requires the English OCR language model")
    pixels = page.get_pixmap(dpi=200, alpha=False)
    key = hashlib.sha256(pixels.tobytes("png") + (tessdata / "eng.traineddata").read_bytes() + b"ocr-200-v1").hexdigest()
    cache = get_settings().data_objects_dir.parent / "ocr"
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / (key + ".pdf")
    if not target.is_file():
        body = pixels.pdfocr_tobytes(tessdata=str(tessdata))
        with tempfile.NamedTemporaryFile(dir=cache, suffix=".tmp", delete=False) as pending:
            temporary = pending.name
            pending.write(body)
        os.replace(temporary, target)
    return pymupdf.open(target)


def _statement_tables(page, ocr):
    if not ocr:
        return page.find_tables().tables
    # Exclude letterhead, whose unrelated word positions distort text-based table columns.
    top = None
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            label = " ".join(span["text"] for span in line["spans"])
            compact = re.sub(r"\W", "", label).lower()
            if SECTION.search(label) or re.search(r"financialresults|balancesheet|statementofassetsandliabilities|statementofcashflows?", compact):
                top = line["bbox"][3]
                break
        if top is not None:
            break
    clip = pymupdf.Rect(0, top, page.rect.width, page.rect.height) if top is not None else page.rect
    return page.find_tables(strategy="text", clip=clip).tables


SECTION = re.compile(r"\b(?:balance sheet|statement of (?:profit and loss|cash flows?|assets and liabilities)|cash flow statement|financial results)\b", re.I)
BASIS = re.compile(r"\b(consolidated|standalone)\b", re.I)
UNIT = re.compile(r"(?:INR|Rs[.,]?|₹|rupees)\s*(?:amounts?\s*)?(?:in\s+)?(crores?|lakhs?|millions?|rupees)\b", re.I)
DAY = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[-./ ](?:\d{1,2}|[A-Za-z]{3,9})[-./ ,]+\d{4}|[A-Za-z]{3,9} \d{1,2},? \d{4})\b")
NUMBER = re.compile(r"^(?:-?\d[\d,]*(?:\.\d+)?|\(\d[\d,]*(?:\.\d+)?\))$")


def _period(header, instant):
    dates = DAY.findall(header)
    if len(dates) != 1:
        return None
    value = re.sub(r"[-./, ]+", " ", dates[0])
    for fmt in ("%Y %m %d", "%d %m %Y", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
        try:
            end = datetime.strptime(value, fmt).date()
            break
        except ValueError:
            continue
    else:
        return None
    if instant:
        return None, end, "point_in_time"
    months = 3 if re.search(r"quarter|three months", header, re.I) else 12 if re.search(r"\byear ended\b|\btwelve months", header, re.I) else None
    if not months or end.day != calendar.monthrange(end.year, end.month)[1]:
        return None
    year, month = divmod(end.year * 12 + end.month - months, 12)
    return date(year, month + 1, 1), end, "quarterly" if months == 3 else "annual"


def _aligned_statement_rows(page, table, table_index, unit, instant, end_date):
    """Recover source rows when a PDF merges multiple labels into a single vertical cell."""
    raw_rows = table.extract()
    if len(raw_rows) < 3 or not any((c or "").count("\n") >= 3 for row in raw_rows[2:] for c in row[:2]):
        return []
    columns = []
    for col, cell in enumerate(table.rows[1].cells):
        if not cell:
            continue
        x = (cell[0] + cell[2]) / 2
        heading = next((label for label, span in zip(raw_rows[0], table.rows[0].cells)
                        if span and span[0] <= x < span[2]), "")
        period = _period((heading or "") + " " + (raw_rows[1][col] or ""), instant)
        if period and period[1] <= end_date:
            columns.append((col, cell, period))
    if not columns:
        return []
    allowed = {"revenue from operations", "finance costs", "depreciation and amortisation expense",
               "total assets", "current liabilities", "total current liabilities", "cash and cash equivalents"}
    left = columns[0][1][0]
    lines = {}
    for x, y, right, bottom, word, *_ in page.get_text("words", clip=pymupdf.Rect(table.bbox)):
        if y >= columns[0][1][3]:
            lines.setdefault(round((y + bottom) / 2), []).append((x, right, word))
    facts = []
    for height, words in lines.items():
        label = " ".join(word for x, right, word in sorted(words) if right < left)
        label = re.sub(r"^(?:\d+\.|\([a-z]\))\s*", "", label, flags=re.I)
        if label.casefold() not in allowed:
            continue
        for col, cell, (start, end, kind) in columns:
            values = [word for x, right, word in words if cell[0] <= x and right <= cell[2]]
            if len(values) != 1 or not NUMBER.fullmatch(values[0]):
                continue
            raw = values[0]
            locator = f"pdf_p{page.number+1}_t{table_index+1}_y{height}_c{col+1}"
            measure = {"crore":"INR_crores", "lakh":"INR_lakhs", "rupee":"INR", "million":"INR_millions"}[unit]
            value = Decimal(raw.strip("()").replace(",", "")) * (-1 if raw.startswith("(") else 1)
            facts.append(IXBRLFact(label, label.casefold(), "pdf:" + label, locator, measure,
                {"period_type": kind, "pdf_page": str(page.number+1), "pdf_cell": locator},
                raw, value, None, measure, start, end))
    return facts


def parse_financial_pdf(body, candidate):
    facts = []
    with pymupdf.open(stream=body, filetype="pdf") as document:
        if document.needs_pass or len(document) > 1500:
            raise DataValidationError("PDF is encrypted or exceeds the page limit")
        toc = {page - 1 for _, title, page in document.get_toc() if SECTION.search(title)}
        identity = False
        previous = None
        for page in document:
            original_page_number = page.number
            ocr_document = None
            text = page.get_text()
            if not text.strip() or (len(re.sub(r"\W", "", text)) < 40 and page.get_images()):
                ocr_document = scanned_page(page)
                page = ocr_document[0]
                text = page.get_text()
            if not text.strip() and page.number in toc:
                try:
                    text = page.get_text(textpage=page.get_textpage_ocr())
                except RuntimeError:
                    continue
            flat = " ".join(text.split())
            issuer = re.sub(r"\s+(?:Limited|Ltd\.?)$", "", candidate.company_name, flags=re.I)
            identity |= candidate.company_isin in flat or bool(re.search(
                r"(?<!\w)" + re.escape(issuer) + r"\s+(?:Limited|Ltd)\b", flat, re.I)) or bool(re.search(
                r"(?<!\w)" + re.escape(candidate.company_name) + r"(?!\w)", flat, re.I))
            if candidate.accounting_basis == "ownership":
                if not re.search(r"share\s*holding pattern", flat, re.I):
                    continue
                from app.adapters.filing_indexes import DATE, filing_date
                as_at = re.search(r"(?:as (?:on|at)|quarter ended)\s*[:\-]?\s*(" + DATE + ")", flat, re.I)
                if not as_at or filing_date(as_at[1]) != candidate.period_end:
                    continue
                for t, table in enumerate(page.find_tables().tables):
                    rows = [[" ".join((c or "").split()) for c in row] for row in table.extract()]
                    if not rows:
                        continue
                    pct = [i for i, h in enumerate(rows[0]) if re.search(r"shareholding as a % of total", h, re.I)]
                    category = [i for i, h in enumerate(rows[0]) if re.fullmatch(r"category of shareholder[s]?", h, re.I)]
                    if len(pct) != 1 or len(category) != 1:
                        continue
                    for n, row in enumerate(rows[1:], 2):
                        label, raw = row[category[0]], row[pct[0]].rstrip("%").strip()
                        if not label or not NUMBER.fullmatch(raw):
                            continue
                        value = Decimal(raw.strip("()").replace(",", "")) * (-1 if raw.startswith("(") else 1)
                        if not 0 <= value <= 100:
                            raise DataValidationError("Shareholding percentage outside 0 to 100")
                        cell = f"pdf_p{original_page_number+1}_t{t+1}_r{n}_c{pct[0]+1}"
                        facts.append(IXBRLFact(label, label.casefold(), "pdf:shareholding", cell, "percent",
                            {"pdf_page":str(original_page_number+1), "pdf_cell":cell}, raw, value, None,
                            "percent", None, candidate.period_end))
                continue
            section = SECTION.search(flat)
            # Continue only with the preceding page's exact column layout and explicit continuation label.
            continued = previous and previous[0] == original_page_number - 1 and re.search(r"\bcont(?:inued|d)\b", flat, re.I)
            if not section and not continued:
                continue
            basis = {v.lower() for v in BASIS.findall(flat)}
            units = {v.lower().rstrip("s") for v in UNIT.findall(flat)}
            if (basis and basis != {candidate.accounting_basis}) or len(units) > 1:
                previous = None
                continue
            if not continued and (basis != {candidate.accounting_basis} or len(units) != 1):
                continue
            unit = next(iter(units)) if units else previous[1]
            instant = bool(section and re.search("balance sheet|assets and liabilities", section[0], re.I))
            tables = _statement_tables(page, bool(ocr_document))
            for table_index, table in enumerate(tables):
                recovered = [] if ocr_document else _aligned_statement_rows(page, table, table_index, unit, instant, candidate.period_end)
                if recovered:
                    facts.extend(recovered)
                    continue
                rows = [[" ".join((cell or "").split()) for cell in row] for row in table.extract()]
                if not rows:
                    continue
                columns = tuple(round(col[0]) if col else None for col in table.rows[0].cells)
                periods = {}
                for row_index, row in enumerate(rows):
                    if any(DAY.search(cell) for cell in row):
                        periods = {}
                        for j in range(1, len(row)):
                            cell = table.rows[row_index].cells[j]
                            if not cell:
                                continue
                            center = (cell[0] + cell[2]) / 2
                            headers = []
                            for prior in range(max(0, row_index - 2), row_index):
                                for value, span in zip(rows[prior], table.rows[prior].cells):
                                    if span and span[0] <= center < span[2]:
                                        headers.append(value)
                            header = " ".join(headers + [row[j]])
                            period = _period(header, instant)
                            if period and period[1] <= candidate.period_end:
                                periods[j] = period
                        continue
                    if not periods and continued and previous and previous[2] == columns and previous[1] == unit:
                        periods = previous[3]
                    if not periods:
                        continue
                    label = next((cell for cell in row[:min(periods)] if re.search(r"[a-z]{3}", cell, re.I)
                                  and cell.casefold() not in {"particulars", "note", "notes"}), "")
                    if not label:
                        continue
                    for column, (start, end, period_type) in periods.items():
                        raw = row[column] if column < len(row) else ""
                        if not NUMBER.fullmatch(raw):
                            continue
                        value = Decimal(raw.strip("()").replace(",", "")) * (-1 if raw.startswith("(") else 1)
                        per_share = re.search(r"per (?:equity )?share|\bEPS\b", label, re.I)
                        measure = "INR_per_share" if per_share else {
                            "crore": "INR_crores", "lakh": "INR_lakhs", "rupee": "INR", "million": "INR_millions",
                        }[unit]
                        locator = f"pdf_p{original_page_number+1}_t{table_index+1}_r{row_index+1}_c{column+1}"
                        facts.append(IXBRLFact(label, label.casefold(), "pdf:" + label[:180], locator, measure,
                                               {"period_type": period_type, "pdf_page": str(original_page_number+1),
                                                "pdf_cell": locator, "ocr": str(bool(ocr_document))}, raw, value, None, measure, start, end))
                if periods:
                    previous = (original_page_number, unit, columns, periods)
    if not identity or not any(f.period_end == candidate.period_end for f in facts):
        raise DataValidationError("No issuer-matched financial PDF table with explicit basis, units and filing period")
    return facts
