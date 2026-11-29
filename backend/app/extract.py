"""تجهيز الملفات للقراءة.

- PDF والصور: نحوّل كل صفحة لصورة، وOpenAI يقرأ النص منها (الملف reader.py).
- Word وExcel: نقرأ النص مباشرة بمكتبات بايثون، لأن نصها سليم ما يحتاج OpenAI.
"""
import io
from datetime import date, datetime

MAX_XLSX_ROWS = 20000
MAX_IMAGE_SIDE = 3000  # بالبكسل، أكبر من كذا نصغّر الصورة


class ExtractError(Exception):
    """خطأ معروف في الملف. code هو اللي ينحفظ في عمود error."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- PDF
def open_pdf(data: bytes):
    """يفتح الـPDF بمكتبة pypdfium2 (ترخيصها Apache/BSD، يصلح للمنتجات التجارية)."""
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
    """صفحة PDF (رقمها من 0) إلى صورة JPEG."""
    page = doc[index]
    try:
        width, height = page.get_size()  # بالنقاط (72 نقطة = إنش)
        long_side_px = max(width, height) * dpi / 72
        if long_side_px > MAX_IMAGE_SIDE:  # صفحة ضخمة: نخفّض الدقة
            dpi = max(50, int(dpi * MAX_IMAGE_SIDE / long_side_px))
        image = page.render(scale=dpi / 72).to_pil().convert("RGB")
    finally:
        page.close()
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()


# ---------------------------------------------------------------- الصور
def normalize_image(data: bytes) -> bytes:
    """أي صورة (PNG/JPG...) إلى JPEG معتدل الحجم ومعدول الاتجاه."""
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
    """نص ملف Word بنفس ترتيبه (الفقرات والجداول). الجدول: كل صف سطر، والخلايا يفصلها |"""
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
                    if cell._tc is prev:  # الخلية المدموجة تتكرر، نتخطاها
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
    """[(اسم الورقة، نصها)] لكل ورقة في ملف Excel. القيم المحسوبة (مو المعادلات)."""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ExtractError("invalid_xlsx")

    sheets = []
    for ws in wb.worksheets:
        try:
            ws.reset_dimensions()  # بعض الملفات تعلن حجم غلط للورقة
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
