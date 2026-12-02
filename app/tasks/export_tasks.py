import asyncio
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy.orm import selectinload

from app.api.v1.endpoints.records import _apply_record_filters
from app.db.session import SessionLocal
from app.models.record import ExpenseRecord
from app.services.excel_service import export_records_to_excel
from app.services.pdf_services import export_records_to_pdf
from app.utils.solar_date import get_current_jalali_date

EXPORTS_DIR = Path("exports")
EXPORTS_DIR.mkdir(parents=True, exist_ok=True)


def _run_export_sync(
    job_id: str,
    export_type: str,
    company_id: int,
    company_name: str,
    filters: Dict[str, Optional[str]],
    include_receipts: bool,
) -> Dict[str, Any]:
    """Queries DB and builds PDF/Excel synchronously inside a worker thread."""
    db = SessionLocal()
    try:
        query = db.query(ExpenseRecord).filter(
            ExpenseRecord.company_id == company_id,
            ExpenseRecord.deleted == False,
        )
        if export_type == "pdf":
            query = query.options(selectinload(ExpenseRecord.images))

        query = _apply_record_filters(
            query,
            invoice_no=filters.get("invoice_no"),
            project_code=filters.get("project_code"),
            expense_center=filters.get("expense_center"),
            start_date=filters.get("start_date"),
            end_date=filters.get("end_date"),
        )

        order_col = (
            ExpenseRecord.record_date.asc()
            if export_type == "pdf"
            else ExpenseRecord.record_date.desc()
        )
        records = query.order_by(order_col).all()

        if export_type == "pdf":
            stream = export_records_to_pdf(
                records=records,
                company_name=company_name,
                include_receipts=include_receipts,
            )
            date_stamp = get_current_jalali_date().replace("/", "")
            time_stamp = datetime.now().strftime("%H%M%S")
            filename = f"Expense_Report_{date_stamp}_{time_stamp}.pdf"
            media_type = "application/pdf"
            ext = "pdf"
        else:
            stream = export_records_to_excel(records=records, company_name=company_name)
            filename = "Expense_Report.xlsx"
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ext = "xlsx"

        file_path = EXPORTS_DIR / f"{job_id}.{ext}"
        file_path.write_bytes(stream.getvalue())

        return {
            "company_id": company_id,
            "file_path": str(file_path),
            "filename": filename,
            "media_type": media_type,
        }
    finally:
        db.close()


async def generate_export_job(
    ctx: Dict[str, Any],
    export_type: str,
    company_id: int,
    company_name: str,
    filters: Dict[str, Optional[str]],
    include_receipts: bool = True,
) -> Dict[str, Any]:
    """ARQ task entrypoint: offloads sync DB + ReportLab/OpenPyXL work to a thread."""
    job_id = ctx["job_id"]
    return await asyncio.to_thread(
        _run_export_sync,
        job_id,
        export_type,
        company_id,
        company_name,
        filters,
        include_receipts,
    )


async def cleanup_old_exports(ctx: Dict[str, Any]) -> int:
    """Cron job: deletes temporary export files older than 30 minutes."""
    cutoff = time.time() - 1800
    removed = 0
    for file_path in EXPORTS_DIR.iterdir():
        if file_path.is_file() and file_path.stat().st_mtime < cutoff:
            file_path.unlink(missing_ok=True)
            removed += 1
    return removed