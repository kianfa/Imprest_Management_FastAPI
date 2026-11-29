import io
import os
import time
from pathlib import Path
from typing import List, Any, Optional, Dict
import httpx
from PIL import Image as PILImage

# ReportLab Core Imports
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, Image as RLImage
)
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# Persian Shaping & BiDi
import arabic_reshaper
from bidi.algorithm import get_display

from app.models.record import ExpenseRecord
from app.utils.solar_date import get_current_jalali_date
from concurrent.futures import ThreadPoolExecutor


class ReceiptImageFetchError(Exception):
    """Raised when a receipt image cannot be downloaded or decoded for PDF export."""
    pass


def _is_permanent_http_error(exc: Exception) -> bool:
    """True for 4xx errors like 404 Not Found (no point retrying)."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return False
    code = exc.response.status_code
    return code < 500 and code != 429


def _fetch_image_bytes(
    client: httpx.Client,
    url: str,
    max_attempts: int = 10,
) -> bytes:
    """Downloads an image, retrying temporary failures up to `max_attempts` times."""
    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.content
        except Exception as exc:
            if _is_permanent_http_error(exc) or attempt == max_attempts:
                raise ReceiptImageFetchError(
                    f"Failed to download image after {attempt} attempt(s) ({url}): {exc}"
                ) from exc
            time.sleep(min(0.2 * (2 ** (attempt - 1)), 2.0))

    raise ReceiptImageFetchError(f"Invalid max_attempts: {max_attempts}")

def _download_images_concurrently(
    urls: List[str],
    max_workers: int = 4,
) -> Dict[str, bytes]:
    """Deduplicates URLs and downloads them in parallel using a shared HTTP pool."""
    unique_urls = list(dict.fromkeys(urls))
    if not unique_urls:
        return {}

    with httpx.Client(timeout=15.0) as client:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            results = executor.map(lambda url: _fetch_image_bytes(client, url), unique_urls)
            return dict(zip(unique_urls, results))

def _build_fitted_pdf_image(
    raw_bytes: bytes,
    max_w: int = 700,
    max_h: int = 450,
) -> RLImage:
    """Decodes raw image bytes and scales them proportionally to fit an A4 Landscape page."""
    img_bytes = io.BytesIO(raw_bytes)
    with PILImage.open(img_bytes) as pil_img:
        w, h = pil_img.size
        if w == 0 or h == 0:
            raise ValueError("Image has zero width or height.")
        aspect = h / float(w)

    display_width = max_w
    display_height = max_w * aspect
    if display_height > max_h:
        display_height = max_h
        display_width = max_h / aspect

    img_bytes.seek(0)  # Rewind stream back to byte 0 for ReportLab
    rl_img = RLImage(img_bytes, width=display_width, height=display_height)
    rl_img.hAlign = "CENTER"
    return rl_img


def _add_single_receipt_page(
    story: list,
    record: ExpenseRecord,
    img_obj: Any,
    raw_bytes: Optional[bytes],
    title_style: ParagraphStyle,
) -> None:
    """Validates, resizes, and appends one receipt page to the PDF story."""
    if not raw_bytes:
        raise ReceiptImageFetchError(
            f"Missing image data for receipt '{img_obj.file_name}' (Invoice: {record.invoice_no}). Please retry."
        )

    try:
        rl_img = _build_fitted_pdf_image(raw_bytes)
    except Exception as exc:
        raise ReceiptImageFetchError(
            f"Failed to process receipt '{img_obj.file_name}' (Invoice: {record.invoice_no}): {exc}"
        ) from exc

    story.append(PageBreak())
    receipt_title = f"ضمیمه فاکتور: {record.invoice_no}   |   پروژه: {record.project_code}"
    story.append(Paragraph(fa(receipt_title), title_style))
    story.append(Spacer(1, 15))
    story.append(rl_img)


def _append_receipt_pages(
    story: list,
    records: List[ExpenseRecord],
    title_style: ParagraphStyle,
) -> None:
    """Downloads all receipt photos concurrently, then appends PDF pages in exact order."""
    image_urls = [
        img_obj.file_path
        for r in records
        if r.images
        for img_obj in r.images
        if img_obj.file_path
    ]
    if not image_urls:
        return

    downloaded_images = _download_images_concurrently(image_urls, max_workers=4)

    for r in records:
        for img_obj in r.images or []:
            raw_bytes = downloaded_images.get(img_obj.file_path)
            _add_single_receipt_page(story, r, img_obj, raw_bytes, title_style)
# ==========================================
# 1. CROSS-PLATFORM FONT REGISTRATION
# ==========================================
def register_persian_font():
    """
    Registers a Persian TrueType font cross-platform:
    1. Checks the project's internal 'app/static/fonts/' folder (Works anywhere: Windows, Linux, Docker).
    2. Fallback: Checks Windows system fonts (C:/Windows/Fonts/tahoma.ttf).
    3. Fallback: Checks standard Linux system fonts (/usr/share/fonts/).
    """
    base_dir = Path(__file__).resolve().parent.parent  # points to 'app/'
    project_font_vazir = base_dir / "static" / "fonts" / "Vazirmatn-Regular.ttf"
    project_font_tahoma = base_dir / "static" / "fonts" / "tahoma.ttf"

    # Priority 1: Bundled project fonts (Recommended for Docker / Linux production)
    if project_font_vazir.exists():
        pdfmetrics.registerFont(TTFont("PersianFont", str(project_font_vazir)))
        pdfmetrics.registerFont(TTFont("PersianFont-Bold", str(project_font_vazir)))
        return

    if project_font_tahoma.exists():
        pdfmetrics.registerFont(TTFont("PersianFont", str(project_font_tahoma)))
        pdfmetrics.registerFont(TTFont("PersianFont-Bold", str(project_font_tahoma)))
        return

    # Priority 2: Local Windows fallback
    windows_tahoma = Path("C:/Windows/Fonts/tahoma.ttf")
    windows_tahoma_bd = Path("C:/Windows/Fonts/tahomabd.ttf")
    if windows_tahoma.exists():
        pdfmetrics.registerFont(TTFont("PersianFont", str(windows_tahoma)))
        pdfmetrics.registerFont(TTFont("PersianFont-Bold", str(windows_tahoma_bd if windows_tahoma_bd.exists() else windows_tahoma)))
        return

    # Priority 3: Standard Linux OS fallback
    linux_fonts = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    ]
    for lf in linux_fonts:
        if Path(lf).exists():
            pdfmetrics.registerFont(TTFont("PersianFont", lf))
            pdfmetrics.registerFont(TTFont("PersianFont-Bold", lf))
            return

    # Final fallback if nothing else is found
    pdfmetrics.registerFont(TTFont("PersianFont", "Helvetica"))
    pdfmetrics.registerFont(TTFont("PersianFont-Bold", "Helvetica-Bold"))


# Register font on service initialization
register_persian_font()


# ==========================================
# 2. PERSIAN TEXT HELPER (Ligatures & RTL)
# ==========================================
def fa(text: Any) -> str:
    """Takes any text or number, reshapes Persian letters, and sets correct RTL direction."""
    if text is None:
        return ""
    text_str = str(text)
    if not text_str.strip():
        return ""
    reshaped = arabic_reshaper.reshape(text_str)
    return get_display(reshaped)


# ==========================================
# 3. PDF GENERATION ENGINE
# ==========================================
def export_records_to_pdf(
    records: List[ExpenseRecord],
    company_name: str = "Company",
    include_receipts: bool = True
) -> io.BytesIO:
    """
    Builds a professional A4 Landscape PDF with:
    - Persian header & metadata (Company name, Shamsi date)
    - Full expense records table with accounting totals
    - Attached receipt photos fetched from Supabase CDN
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        rightMargin=20,
        leftMargin=20,
        topMargin=25,
        bottomMargin=20
    )

    story = []

    # --- Styles ---
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        name="TitleStyle",
        fontName="PersianFont-Bold",
        fontSize=16,
        alignment=1,  # Center
        textColor=colors.HexColor("#1F4E78")
    )
    meta_style = ParagraphStyle(
        name="MetaStyle",
        fontName="PersianFont",
        fontSize=10,
        alignment=2,  # Right-aligned for Persian
        textColor=colors.HexColor("#333333")
    )
    table_cell_style = ParagraphStyle(
        name="TableCell",
        fontName="PersianFont",
        fontSize=9,
        alignment=1,  # Center
        leading=11
    )
    table_header_style = ParagraphStyle(
        name="TableHeader",
        fontName="PersianFont-Bold",
        fontSize=9,
        alignment=1,
        textColor=colors.white,
        leading=11
    )

    # --- Header Information ---
    story.append(Paragraph(fa(f"گزارش صورت هزینه تنخواه - {company_name}"), title_style))
    story.append(Spacer(1, 10))

    today_shamsi = get_current_jalali_date()
    meta_text = f"تاریخ تهیه گزارش: {today_shamsi}   |   تعداد رکوردها: {len(records)}"
    story.append(Paragraph(fa(meta_text), meta_style))
    story.append(Spacer(1, 12))

    # --- Table Columns (RTL Order: Column 1 is rightmost in Persian) ---
    headers = [
        "ردیف",
        "شماره فاکتور",
        "کد پروژه",
        "تاریخ (شمسی)",
        "مبلغ (ریال)",
        "مرکز هزینه",
        "نوع هزینه",
        "توضیحات",
        "ثبت کننده"
    ]
    # Reverse columns for visual Right-to-Left table reading
    rtl_headers = list(reversed(headers))

    table_data = []
    # Header row
    table_data.append([Paragraph(fa(h), table_header_style) for h in rtl_headers])

    total_amount = 0.0
    for idx, r in enumerate(records, start=1):
        amount_val = float(r.amount) if r.amount else 0.0
        total_amount += amount_val

        row = [
            str(idx),
            r.invoice_no,
            r.project_code,
            r.record_date,
            f"{int(amount_val):,}",
            r.expense_center or "-",
            r.expense_type or "-",
            r.explanation or "-",
            r.created_by_name or "-"
        ]
        # Reverse row cells to match RTL headers
        rtl_row = list(reversed(row))
        table_data.append([Paragraph(fa(cell), table_cell_style) for cell in rtl_row])

    # Total Row at the bottom
    total_row = [
        "",  # row number
        "جمع کل",
        "",
        "",
        f"{int(total_amount):,}",
        "",
        "",
        "",
        ""
    ]
    table_data.append([Paragraph(fa(c), table_header_style) for c in list(reversed(total_row))])

    # Table Geometry (Column widths in points; total ~800 for A4 landscape)
    col_widths = [80, 150, 75, 75, 80, 70, 70, 70, 30]

    record_table = Table(table_data, colWidths=col_widths, repeatRows=1)
    record_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#1F4E78")),  # Navy Header
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor("#CCCCCC")),
        ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor("#F9F9F9")]),
        ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor("#2C3E50")),  # Dark footer for totals
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
    ]))
    story.append(record_table)

    # --- Receipt Images Section ---
    if include_receipts:
        _append_receipt_pages(story, records, title_style)

    # Build PDF into the in-memory buffer
    doc.build(story)
    buffer.seek(0)
    return buffer