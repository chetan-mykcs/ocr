"""Tests for native parsers (TXT, MD, CSV, XLSX, DOCX, PPTX, digital PDF, image), ExtractionRouter, and DocumentNormalizer."""

from __future__ import annotations

from pathlib import Path

import docx
import openpyxl
import pptx
import pymupdf
from PIL import Image, ImageDraw, ImageFont

from backend.app.services.extraction_router import ExtractionRouter
from backend.app.services.normalization import DocumentNormalizer, normalize_text


def _get_font(size: int = 24) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in ("arial.ttf", "DejaVuSans.ttf", "consola.ttf"):
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


class TestNativeParsersAndRouter:
    def setup_method(self) -> None:
        self.router = ExtractionRouter()
        self.normalizer = DocumentNormalizer()

    def test_txt_parser_via_router(self, tmp_path: Path) -> None:
        path = tmp_path / "sample.txt"
        path.write_text(
            "Invoice No: INV-00042\n"
            "GSTIN: 27AABCU9603R1ZM\n"
            "Vehicle: MH12AB1234\n"
            "Total: 15000.75\n",
            encoding="utf-8",
        )
        res = self.router.extract(path, document_id="doc_txt")
        text = res.full_text()
        assert "INV-00042" in text
        assert "27AABCU9603R1ZM" in text
        assert "MH12AB1234" in text
        assert "15000.75" in text

    def test_markdown_parser_via_router(self, tmp_path: Path) -> None:
        path = tmp_path / "notes.md"
        path.write_text(
            "# Quarterly Summary\n\n"
            "## Revenue\n"
            "Q1 total was 00450.25 Lakhs.\n",
            encoding="utf-8",
        )
        res = self.router.extract(path, document_id="doc_md")
        text = res.full_text()
        assert "Quarterly Summary" in text
        assert "00450.25" in text

    def test_csv_parser_via_router(self, tmp_path: Path) -> None:
        path = tmp_path / "ledger.csv"
        path.write_text(
            "invoice_id,gstin,amount\n"
            "00101,27AABCU9603R1ZM,1234.50\n"
            "00102,29ABCDE1234F1Z5,9876.00\n",
            encoding="utf-8",
        )
        res = self.router.extract(path, document_id="doc_csv")
        assert res.total_tables() >= 1
        text = res.full_text()
        assert "00101" in text
        assert "27AABCU9603R1ZM" in text
        assert "1234.50" in text

    def test_xlsx_parser_two_sheets_with_formulas(self, tmp_path: Path) -> None:
        path = tmp_path / "workbook.xlsx"
        wb = openpyxl.Workbook()
        ws1 = wb.active
        ws1.title = "Invoices"
        ws1["A1"] = "Item"
        ws1["B1"] = "Amount"
        ws1["A2"] = "Freight"
        ws1["B2"] = 1000
        ws1["A3"] = "Tax"
        ws1["B3"] = 180
        ws1["A4"] = "Total"
        ws1["B4"] = "=SUM(B2:B3)"

        ws2 = wb.create_sheet(title="Vendor")
        ws2["A1"] = "GSTIN"
        ws2["B1"] = "27AABCU9603R1ZM"
        ws2["A2"] = "Code"
        ws2["B2"] = "00789"
        wb.save(str(path))

        res = self.router.extract(path, document_id="doc_xlsx")
        assert len(res.units) == 2
        sheet_names = {u.sheet_name for u in res.units}
        assert sheet_names == {"Invoices", "Vendor"}

        # Check formula preserved on B4 in Invoices sheet
        inv_unit = next(u for u in res.units if u.sheet_name == "Invoices")
        all_cells = [c for t in inv_unit.tables for c in t.cells]
        formula_cells = [c for c in all_cells if c.formula]
        assert any("SUM(B2:B3)" in (c.formula or "") for c in formula_cells)

        vendor_text = next(u for u in res.units if u.sheet_name == "Vendor")
        vendor_vals = [c.text for t in vendor_text.tables for c in t.cells]
        assert "27AABCU9603R1ZM" in vendor_vals
        assert "00789" in vendor_vals

    def test_docx_parser_with_table(self, tmp_path: Path) -> None:
        path = tmp_path / "contract.docx"
        document = docx.Document()
        document.add_heading("Service Agreement", level=1)
        document.add_paragraph("Reference ID: AGR-00987")
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Field"
        table.cell(0, 1).text = "Value"
        table.cell(1, 0).text = "GSTIN"
        table.cell(1, 1).text = "27AABCU9603R1ZM"
        document.save(str(path))

        res = self.router.extract(path, document_id="doc_docx")
        text = res.full_text()
        assert "Service Agreement" in text
        assert "AGR-00987" in text
        assert res.total_tables() >= 1
        assert "27AABCU9603R1ZM" in text

    def test_pptx_parser_with_speaker_notes(self, tmp_path: Path) -> None:
        path = tmp_path / "deck.pptx"
        prs = pptx.Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = "Fleet Audit Q4"
        slide.placeholders[1].text = "Vehicle KA01CD5678 inspected."
        notes_slide = slide.notes_slide
        notes_slide.notes_text_frame.text = "Speaker note: Invoice INV-00555 verified."
        prs.save(str(path))

        res = self.router.extract(path, document_id="doc_pptx")
        text = res.full_text()
        assert "Fleet Audit Q4" in text
        assert "KA01CD5678" in text
        assert "INV-00555" in text

    def test_digital_pdf_parser_via_router(self, tmp_path: Path) -> None:
        path = tmp_path / "invoice_digital.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 80), "TAX INVOICE")
        page.insert_text((72, 110), "Invoice Number: INV-2026-00099")
        page.insert_text((72, 140), "GSTIN: 27AABCU9603R1ZM")
        page.insert_text((72, 170), "Total Payable: 45230.50")
        doc.save(str(path))
        doc.close()

        res = self.router.extract(path, document_id="doc_pdf")
        assert len(res.units) == 1
        assert res.units[0].source_method == "native_pdf"
        text = res.full_text()
        assert "INV-2026-00099" in text
        assert "27AABCU9603R1ZM" in text
        assert "45230.50" in text
        # Verify bounding boxes captured
        assert any(b.bbox is not None for b in res.units[0].blocks)

    def test_image_routing_extracts_text(self, tmp_path: Path) -> None:
        path = tmp_path / "receipt.png"
        img = Image.new("RGB", (800, 220), color="white")
        draw = ImageDraw.Draw(img)
        font = _get_font(28)
        draw.text((30, 30), "INVOICE INV-00321", fill="black", font=font)
        draw.text((30, 90), "GSTIN 27AABCU9603R1ZM", fill="black", font=font)
        draw.text((30, 150), "TOTAL 999.50", fill="black", font=font)
        img.save(str(path))

        res = self.router.extract(path, document_id="doc_img")
        assert len(res.units) == 1
        text = res.full_text().upper()
        assert "INVOICE" in text or "INV" in text
        assert "999" in text


class TestDocumentNormalizer:
    def test_normalize_preserves_identifiers_and_leading_zeros(self) -> None:
        raw = "  GSTIN:\u200b  27AABCU9603R1ZM\r\n\r\n\r\nInvoice:  INV-2026-00042  \t\tCode: 00123\nAmount: 1,234.50  "
        cleaned = normalize_text(raw)
        assert "27AABCU9603R1ZM" in cleaned
        assert "INV-2026-00042" in cleaned
        assert "00123" in cleaned
        assert "1,234.50" in cleaned
        assert "\u200b" not in cleaned
        assert "\r" not in cleaned
        assert "\n\n\n" not in cleaned

    def test_normalize_and_chunk_preserves_provenance(self, tmp_path: Path) -> None:
        path = tmp_path / "long.txt"
        content = "\n\n".join(
            [f"Paragraph {i}: Invoice INV-{i:05d} GSTIN 27AABCU9603R1ZM Amount {i * 100}.50" for i in range(1, 50)]
        )
        path.write_text(content, encoding="utf-8")

        router = ExtractionRouter()
        normalizer = DocumentNormalizer(max_chunk_chars=400, chunk_overlap_chars=50)
        parsed = router.extract(path, document_id="doc_long")
        norm_res, chunks = normalizer.normalize_and_chunk(parsed)

        assert norm_res.document_id == "doc_long"
        assert len(chunks) >= 2
        for chk in chunks:
            assert chk.document_id == "doc_long"
            assert chk.unit_id
            assert chk.block_id
            assert chk.source_method
            assert chk.text
