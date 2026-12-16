"""Prepare files for reading.

- PDF and images: each page is rendered to an image and transcribed by OpenAI (reader.py).
- Word and Excel: text is read directly with Python libraries; it is already clean.
"""
import io
from datetime import date, datetime

MAX_XLSX_ROWS = 20000
MAX_IMAGE_SIDE = 3000  # Pixels; larger images are downscaled


class ExtractError(Exception):
    """Known file error. code is stored in the error column."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- PDF
def open_pdf(data: bytes):
    """Open a PDF with pypdfium2 (Apache/BSD license)."""
    import pypdfium2 as pdfium

    if b"%PDF-" not in data[:1024]:
        raise ExtractError("invalid_pdf")
    try:
        return pdfium.PdfDocument(data)
    except Exception as e:
        if "password" in str(e).lower():
            raise ExtractError("encrypted_pdf")
        raise ExtractError("invalid_pdf")


def render_pdf_page(doc, index: int, dpi: int) -> bytes:
    """Render a PDF page (0-based) to JPEG."""
    page = doc[index]
    try:
        width, height = page.get_size()  # Points (72 points = 1 inch)
        long_side_px = max(width, height) * dpi / 72
        if long_side_px > MAX_IMAGE_SIDE:  # Very large page: lower the resolution
            dpi = max(50, int(dpi * MAX_IMAGE_SIDE / long_side_px))
        image = page.render(scale=dpi / 72).to_pil().convert("RGB")
    finally:
        page.close()
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()


# ---------------------------------------------------------------- images
def normalize_image(data: bytes) -> bytes:
    """Any image (PNG/JPG...) to a moderately sized, upright JPEG."""
    from PIL import Image, ImageOps

    try:
        im = Image.open(io.BytesIO(data))
        im = ImageOps.exif_transpose(im).convert("RGB")
    except Exception:
        raise ExtractError("invalid_image")
    im.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


# ---------------------------------------------------------------- Word
def docx_text(data: bytes) -> str:
    """Word text in document order (paragraphs and tables). Tables: one line per row, cells separated by |"""
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        doc = Document(io.BytesIO(data))
    except Exception:
        raise ExtractError("invalid_docx")

    lines: list[str] = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = Paragraph(child, doc).text.strip()
            if text:
                lines.append(text)
        elif tag == "tbl":
            for row in Table(child, doc).rows:
                cells, prev = [], None
                for cell in row.cells:
                    if cell._tc is prev:  # Merged cells repeat; skip them
                        continue
                    prev = cell._tc
                    cells.append(cell.text.strip().replace("\n", " "))
                if any(cells):
                    lines.append(" | ".join(cells))
    return "\n".join(lines)


# ---------------------------------------------------------------- Excel
def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v).strip().replace("\n", " ")


def xlsx_sheets(data: bytes) -> list[tuple[str, str]]:
    """[(sheet name, text)] for every sheet of an Excel file. Computed values, not formulas."""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ExtractError("invalid_xlsx")

    sheets = []
    for ws in wb.worksheets:
        try:
            ws.reset_dimensions()  # Some files declare a wrong sheet size
        except Exception:
            pass
        lines = []
        for i, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if i > MAX_XLSX_ROWS:
                lines.append("[تم قطع الجدول لطوله]")
                break
            cells = [_cell(v) for v in row]
            while cells and cells[-1] == "":
                cells.pop()
            if cells:
                lines.append(" | ".join(cells))
        sheets.append((ws.title, "\n".join(lines)))
    wb.close()
    return sheets
