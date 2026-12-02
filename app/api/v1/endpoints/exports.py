from pathlib import Path
from typing import Literal, Optional

from arq import create_pool
from arq.connections import RedisSettings
from arq.jobs import Job, JobStatus
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse

from app.api import deps
from app.core.config import settings
from app.models.user import User
from app.core.rate_limiter import limiter
router = APIRouter()


def _delete_temp_file(path: str) -> None:
    """Deletes temporary export file after it finishes streaming to the client."""
    Path(path).unlink(missing_ok=True)


async def _get_redis_pool():
    return await create_pool(RedisSettings.from_dsn(settings.REDIS_URL))


@router.post("/{export_type}", status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("10/minute")
async def enqueue_export(
    request: Request,
    export_type: Literal["pdf", "excel"],
    invoice_no: Optional[str] = Query(None),
    project_code: Optional[str] = Query(None),
    expense_center: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    include_receipts: bool = Query(True),
    current_user: User = Depends(deps.get_current_user),
):
    """Queues a background PDF or Excel export job and returns its job_id immediately."""
    company_title = current_user.company.name if current_user.company else "Company"
    filters = {
        "invoice_no": invoice_no,
        "project_code": project_code,
        "expense_center": expense_center,
        "start_date": start_date,
        "end_date": end_date,
    }

    pool = await _get_redis_pool()
    try:
        job = await pool.enqueue_job(
            "generate_export_job",
            export_type,
            current_user.company_id,
            company_title,
            filters,
            include_receipts,
        )
    finally:
        await pool.close()

    return {"job_id": job.job_id, "status": "queued"}


@router.get("/{job_id}")
async def get_export_status(
    job_id: str,
    current_user: User = Depends(deps.get_current_user),
):
    """Checks the current status of a queued export job."""
    pool = await _get_redis_pool()
    try:
        job = Job(job_id, redis=pool)
        job_status = await job.status()

        if job_status == JobStatus.not_found:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export job not found.")

        if job_status != JobStatus.complete:
            return {"job_id": job_id, "status": job_status.value}

        info = await job.result_info()
        if not info or not info.success:
            detail = str(info.result) if info and info.result else "Export generation failed."
            return {"job_id": job_id, "status": "failed", "detail": detail}

        result = info.result
        if result.get("company_id") != current_user.company_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

        return {
            "job_id": job_id,
            "status": "complete",
            "filename": result["filename"],
        }
    finally:
        await pool.close()


@router.get("/{job_id}/download")
async def download_export(
    job_id: str,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(deps.get_current_user),
):
    """Streams the finished export file to the browser, then deletes it from disk."""
    pool = await _get_redis_pool()
    try:
        job = Job(job_id, redis=pool)
        info = await job.result_info()
    finally:
        await pool.close()

    if not info or not info.success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export file is not ready or failed.")

    result = info.result
    if result.get("company_id") != current_user.company_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    file_path = result["file_path"]
    if not Path(file_path).exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export file expired or already downloaded.")

    background_tasks.add_task(_delete_temp_file, file_path)
    return FileResponse(
        path=file_path,
        filename=result["filename"],
        media_type=result["media_type"],
        background=background_tasks,
    )