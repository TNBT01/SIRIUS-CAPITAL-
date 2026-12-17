from pathlib import Path
from types import SimpleNamespace
import pymupdf
from app.adapters import financial_pdf


def test_ocr_cache_tracks_raster_and_language_model(tmp_path, monkeypatch):
    model = tmp_path / "tessdata" / "eng.traineddata"
    model.parent.mkdir()
    model.write_bytes(b"model-v1")
    monkeypatch.setattr("app.config.get_settings", lambda: SimpleNamespace(data_objects_dir=tmp_path / "objects"))
    calls = []
    with pymupdf.open() as output:
        output.new_page().insert_text((30,30), "Retained OCR result")
        body = output.tobytes()
    def ocr(pixels, **kwargs):
        calls.append(kwargs)
        return body
    monkeypatch.setattr(pymupdf.Pixmap, "pdfocr_tobytes", ocr)
    with pymupdf.open() as source:
        page = source.new_page()
        for _ in range(2):
            with financial_pdf.scanned_page(page) as result:
                assert "Retained OCR result" in result[0].get_text()
        assert len(calls) == 1
        model.write_bytes(b"model-v2")
        with financial_pdf.scanned_page(page):
            pass
        assert len(calls) == 2


def test_sparse_annexure_text_still_requests_ocr(monkeypatch):
    import pytest
    from datetime import date
    with pymupdf.open() as scan:
        image = scan.new_page().get_pixmap().tobytes("png")
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_image(page.rect, stream=image)
        page.insert_text((20,20), "Annexure 1")
        body = document.tobytes()
    def requested(page):
        raise RuntimeError("OCR requested for image with sparse native text")
    monkeypatch.setattr(financial_pdf, "scanned_page", requested)
    candidate = SimpleNamespace(company_name="Issuer", company_isin="TEST", accounting_basis="consolidated", period_end=date(2026,9,30))
    with pytest.raises(RuntimeError, match="OCR requested"):
        financial_pdf.parse_financial_pdf(body, candidate)


def test_ocr_table_crop_handles_compacted_heading():
    observed = []
    class Page:
        rect = pymupdf.Rect(0,0,600,800)
        def get_text(self, kind):
            return {"blocks":[{"lines":[{"bbox":(10,100,590,120), "spans":[{"text":"Statementoftheconsolidatedfinancialresults"}]}]}]}
        def find_tables(self, **kwargs):
            observed.append(kwargs)
            return SimpleNamespace(tables=[])
    financial_pdf._statement_tables(Page(), True)
    assert observed[0]["clip"].y0 == 120
