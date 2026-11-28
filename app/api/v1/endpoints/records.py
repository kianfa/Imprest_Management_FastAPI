from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File, Form, Query
from sqlalchemy.orm import Session, selectinload
from app.core.supabase_client import supabase
from app.core.config import settings
from app.api import deps
from app.models.user import User
from app.models.record import ExpenseRecord, RecordImage
from app.schemas.record import RecordOut, RecordCreate
from app.services.storage_services import process_and_upload_image
from app.utils.solar_date import validate_jalali_date_str

from fastapi.responses import StreamingResponse
from app.services.excel_service import export_records_to_excel
from app.utils.solar_date import get_current_jalali_date
from datetime import datetime
from app.schemas.record import RecordOut, RecordCreate, RecordUpdate
from app.services.pdf_services import export_records_to_pdf, ReceiptImageFetchError

router = APIRouter()




@router.post("/{record_id}/images", response_model=RecordOut, status_code=status.HTTP_201_CREATED)
def add_record_images(
        record_id: str,
        images: List[UploadFile] = File(..., description="Receipt images to append"),
        db: Session = Depends(deps.get_db),
        current_user: User = Depends(deps.get_current_user),
):
    """
    Appends new receipt photos to an existing expense record.
    Automatically increments the photo index (e.g. 003.jpg, 004.jpg).
    """

    record = db.query(ExpenseRecord).filter(
        ExpenseRecord.id == record_id,
        ExpenseRecord.company_id == current_user.company_id,
        ExpenseRecord.deleted == False,
    ).first()

    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found")

    if current_user.role != "admin" and current_user.id != record.created_by_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only add receipts to your own records.")

    current_count = len(record.images) if record.images else 0
    for idx, file in enumerate(images, start=current_count + 1):
        if not file or not file.filename:
            continue
        file_name, public_url = process_and_upload_image(
            record_id=record.id,
            file=file,
            index=idx
        )
        img_entry = RecordImage(
            record_id=record.id,
            file_name=file_name,
            file_path=public_url
        )
        db.add(img_entry)
    db.commit()
    db.refresh(record)
    return record

@router.delete("/{record_id}/images/{image_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_record_image(
    record_id: str,
    image_id: int,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
):
    """
    Deletes a specific receipt photo from both:
    1. Supabase Cloud Storage (frees storage quota)
    2. PostgreSQL database
    """
    # 1. Fetch record ensuring company multi-tenancy
    record = db.query(ExpenseRecord).filter(
        ExpenseRecord.id == record_id,
        ExpenseRecord.company_id == current_user.company_id,
        ExpenseRecord.deleted == False
    ).first()

    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found")

    # 2. Permission check
    if current_user.role != "admin" and record.created_by_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only delete receipts from your own records."
        )

    # 3. Find the specific image
    image = db.query(RecordImage).filter(
        RecordImage.id == image_id,
        RecordImage.record_id == record.id
    ).first()

    if not image:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image attachment not found")

    # 4. Remove file from Supabase Storage bucket
    try:
        storage_file_path = f"{record.id}/{image.file_name}"
        supabase.storage.from_(settings.SUPABASE_BUCKET_NAME).remove([storage_file_path])
    except Exception:
        # If cloud storage delete fails, continue to delete from DB #TODO(KF): Not a wise idea. we should add a bakground worker to do this or at least log the error.
        pass

    # 5. Delete from PostgreSQL
    db.delete(image)
    db.commit()
    return None
@router.post("/", response_model=RecordOut, status_code=status.HTTP_201_CREATED)
def create_expense_record(
    invoice_no: str = Form(..., description="Invoice Number"),
    project_code: str = Form(..., description="Project Code"),
    amount: float = Form(..., gt=0, description="Expense Amount"),
    record_date: str = Form(..., description="Shamsi Date (YYYY/MM/DD)"),
    explanation: Optional[str] = Form(None),
    expense_center: Optional[str] = Form(None),
    expense_type: Optional[str] = Form(None),
    source_pc: Optional[str] = Form(None),
    images: Optional[List[UploadFile]] = File(None, description="Receipt images (optional)"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
):
    """
    Creates a new expense record with optional receipt image attachments.
    Automatically ties the record to the current user's company (Multi-tenancy).
    """
    if not current_user.company_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User must belong to a company to create expense records."
        )

    # 1. Validate Shamsi Date
    if not validate_jalali_date_str(record_date):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Shamsi date format. Expected 'YYYY/MM/DD' (e.g. 1403/08/03)."
        )

    # 2. Check for duplicate invoice number within the same company
    existing = db.query(ExpenseRecord).filter(
        ExpenseRecord.company_id == current_user.company_id,
        ExpenseRecord.invoice_no == invoice_no,
        ExpenseRecord.deleted == False
    ).first()

    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invoice number '{invoice_no}' already exists in your company."
        )

    # 3. Create the Record in PostgreSQL
    new_record = ExpenseRecord(
        company_id=current_user.company_id,
        invoice_no=invoice_no,
        project_code=project_code,
        amount=amount,
        record_date=record_date,
        explanation=explanation,
        expense_center=expense_center,
        expense_type=expense_type,
        source_pc=source_pc,
        created_by_id=current_user.id,
        created_by_name=current_user.full_name,
    )
    db.add(new_record)
    db.commit()
    db.refresh(new_record)

    # 4. Upload attached images to Supabase Storage
    if images:
        for idx, file in enumerate(images, start=1):
            if not file or not file.filename:
                continue

            file_name, public_url = process_and_upload_image(
                record_id=new_record.id,
                file=file,
                index=idx
            )

            img_entry = RecordImage(
                record_id=new_record.id,
                file_name=file_name,
                file_path=public_url
            )
            db.add(img_entry)

        db.commit()
        db.refresh(new_record)

    return new_record


def _apply_record_filters(
    query,
    invoice_no: Optional[str] = None,
    project_code: Optional[str] = None,
    expense_center: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
):
    """Applies shared search and date-range filters to an ExpenseRecord query."""
    if invoice_no:
        query = query.filter(ExpenseRecord.invoice_no.ilike(f"%{invoice_no}%"))
    if project_code:
        query = query.filter(ExpenseRecord.project_code.ilike(f"%{project_code}%"))
    if expense_center:
        query = query.filter(ExpenseRecord.expense_center.ilike(f"%{expense_center}%"))
    if start_date:
        query = query.filter(ExpenseRecord.record_date >= start_date)
    if end_date:
        query = query.filter(ExpenseRecord.record_date <= end_date)
    return query


@router.get("/", response_model=List[RecordOut])
def list_expense_records(
    invoice_no: Optional[str] = Query(None, description="Search by invoice number (partial)"),
    project_code: Optional[str] = Query(None, description="Search by project code"),
    expense_center: Optional[str] = Query(None, description="Filter by expense center"),
    start_date: Optional[str] = Query(None, description="Start date (YYYY/MM/DD)"),
    end_date: Optional[str] = Query(None, description="End date (YYYY/MM/DD)"),
    skip: int = Query(0, ge=0, description="Pagination skip offset"),
    limit: int = Query(50, ge=1, le=100, description="Pagination limit"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
):
    """
    Lists expense records for the authenticated user's company.
    Supports filtering by invoice number, project code, expense center, and date ranges.
    """
    query = (
        db.query(ExpenseRecord)
        .options(
            selectinload(ExpenseRecord.images),
            selectinload(ExpenseRecord.tickets),
        )
        .filter(
            ExpenseRecord.company_id == current_user.company_id,
            ExpenseRecord.deleted == False
        )
    )
    query = _apply_record_filters(query, invoice_no, project_code, expense_center, start_date, end_date)

    return query.order_by(ExpenseRecord.created_at.desc()).offset(skip).limit(limit).all()


@router.put("/{record_id}", response_model=RecordOut)
def update_expense_record(
    record_id: str,
    record_in: RecordUpdate,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
):
    """
    Updates an existing expense record.
    - Admins can update any company record.
    - Regular users can only update their own records.
    - Supports partial updates (only fields provided in JSON are changed).
    """
    # 1. Fetch record ensuring company multi-tenancy
    record = db.query(ExpenseRecord).filter(
        ExpenseRecord.id == record_id,
        ExpenseRecord.company_id == current_user.company_id,
        ExpenseRecord.deleted == False
    ).first()

    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Record not found"
        )

    # 2. RBAC Permission Check
    if current_user.role != "admin" and record.created_by_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only edit your own records."
        )

    # 3. If changing invoice number, prevent duplicates within the same company
    if record_in.invoice_no and record_in.invoice_no != record.invoice_no:
        existing = db.query(ExpenseRecord).filter(
            ExpenseRecord.company_id == current_user.company_id,
            ExpenseRecord.invoice_no == record_in.invoice_no,
            ExpenseRecord.id != record_id,
            ExpenseRecord.deleted == False
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invoice number '{record_in.invoice_no}' already exists in your company."
            )

    # 4. Partial update using exclude_unset=True
    update_data = record_in.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(record, field, value)

    # 5. Commit and return updated record
    db.commit()
    db.refresh(record)
    return record

@router.delete("/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_expense_record(
    record_id: str,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
):
    """
    Soft-deletes a record.
    Permission Rule: Admins can delete any company record. Users can only delete their own!
    """
    record = db.query(ExpenseRecord).filter(
        ExpenseRecord.id == record_id,
        ExpenseRecord.company_id == current_user.company_id,
        ExpenseRecord.deleted == False
    ).first()

    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found")

    # Enforce Role-Based Permission
    if current_user.role != "admin" and record.created_by_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only delete your own records."
        )

    record.deleted = True
    db.commit()
    return None

@router.get("/export/excel")
def export_expense_records_to_excel(
        invoice_no: Optional[str] = Query(None, description="Filter by invoice number"),
        project_code: Optional[str] = Query(None, description="Filter by project code"),
        expense_center: Optional[str] = Query(None, description="Filter by expense center"),
        start_date: Optional[str] = Query(None, description="Start date (YYYY/MM/DD)"),
        end_date: Optional[str] = Query(None, description="End date (YYYY/MM/DD)"),
        db: Session = Depends(deps.get_db),
        current_user: User = Depends(deps.get_current_user),
):

    query = db.query(ExpenseRecord).filter(
        ExpenseRecord.company_id == current_user.company_id,
        ExpenseRecord.deleted == False
    )
    query = _apply_record_filters(query, invoice_no, project_code, expense_center, start_date, end_date)

    records = query.order_by(ExpenseRecord.record_date.desc()).all()

    company_title = current_user.company.name if current_user.company else "COMPANY X"
    excel_stream = export_records_to_excel(records=records, company_name=company_title)

    filename = "Expense_Report.xlsx"
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"'
    }
    return StreamingResponse(excel_stream,
                             media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers=headers)




@router.get("/export/pdf")
def export_expense_records_to_pdf(
    invoice_no: Optional[str] = Query(None, description="Filter by invoice number"),
    project_code: Optional[str] = Query(None, description="Filter by project code"),
    expense_center: Optional[str] = Query(None, description="Filter by expense center"),
    start_date: Optional[str] = Query(None, description="Start date (YYYY/MM/DD)"),
    end_date: Optional[str] = Query(None, description="End date (YYYY/MM/DD)"),
    include_receipts: bool = Query(True, description="Include receipt photos as attachments"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
):
    """
    Exports filtered expense records to a printable, Persian RTL PDF document.
    Optionally fetches and attaches receipt photos from Supabase Storage.
    """
    # 1. Query records matching user's company and active filters
    query = (
        db.query(ExpenseRecord)
        .options(selectinload(ExpenseRecord.images))
        .filter(
            ExpenseRecord.company_id == current_user.company_id,
            ExpenseRecord.deleted == False
        )
    )
    query = _apply_record_filters(query, invoice_no, project_code, expense_center, start_date, end_date)

    records: list[ExpenseRecord] = query.order_by(ExpenseRecord.record_date.asc()).all()

    # 2. Build PDF in RAM
    company_title = current_user.company.name if current_user.company else "Company"
    try:
        pdf_stream = export_records_to_pdf(
            records=records,
            company_name=company_title,
            include_receipts=include_receipts
        )
    except ReceiptImageFetchError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        )

    # 3. Stream binary PDF back to browser
    date_stamp = get_current_jalali_date().replace("/", "")
    time_stamp = datetime.now().strftime("%H%M%S")
    filename = f"Expense_Report_{date_stamp}_{time_stamp}.pdf"
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-cache, must-revalidate",
    }

    return StreamingResponse(
        pdf_stream,
        media_type="application/pdf",
        headers=headers
    )