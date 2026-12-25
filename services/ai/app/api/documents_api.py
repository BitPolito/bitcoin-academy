"""Documents API controller - upload, list, status, detail, preview, retry."""
import io
import zipfile
import zlib
from pathlib import Path
from typing import List

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Path as PathParam,
    Query,
    Request,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.background_jobs import enqueue_or_run
from app.db.session import get_db
from app.middleware.auth import CurrentUser
from app.middleware.course_access import require_course_manager, require_course_reader
from app.services import document_service
from app.workers import pipeline
from app.workers.pipeline import SUPPORTED_EXTENSIONS, UPLOADS_DIR
from app.schemas.document_schemas import (
    DocumentDetail,
    DocumentListItem,
    DocumentPreview,
    DocumentStatusResponse,
    DocumentStructure,
)
from app.core.errors import NotFoundError
from app.core.errors import ValidationError_
from app.core.rate_limit import limiter
from app.services import course_service
from app.schemas.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, CursorPage, decode_cursor

router = APIRouter(prefix="/api", tags=["Documents"])

# The extension picks the parser, so it also decides the type stored and served.
_MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".txt": "text/plain",
}
_ALLOWED_MIME_TYPES = {*_MIME_BY_EXT.values(), "text/x-markdown"}
# Browsers often report .md and .txt as octet-stream or leave the type empty
_GENERIC_MIME_TYPES = {"", "application/octet-stream"}
# An Office file is a ZIP archive; the folder inside tells Word from PowerPoint.
_OFFICE_FOLDER_BY_EXT = {".docx": "word/", ".pptx": "ppt/"}
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
_MAX_FILENAME_BYTES = 200  # file systems allow 255, and the document id is put in front


def _content_fits(ext: str, content: bytes) -> bool:
    """Whether a file is what its extension says, as far as its signature tells."""
    if ext == ".pdf":
        return b"%PDF" in content[:1024]  # PDF readers accept other bytes before the header
    if ext in _OFFICE_FOLDER_BY_EXT:
        try:
            names = zipfile.ZipFile(io.BytesIO(content)).namelist()
        except (zipfile.BadZipFile, NotImplementedError, ValueError):
            return False
        return any(name.startswith(_OFFICE_FOLDER_BY_EXT[ext]) for name in names)
    # Text has no signature. The parser reads UTF-8, where a zero byte means a binary or UTF-16 file.
    return b"\0" not in content and not content.lstrip().startswith(b"%PDF")


@router.get(
    "/courses/{course_id}/documents",
    response_model=CursorPage[DocumentListItem],
)
def list_documents(
    course_id: str = PathParam(..., description="Course ID"),
    cursor: str | None = Query(default=None, max_length=512, description="Opaque page cursor"),
    limit: int = Query(
        default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="Maximum page size"
    ),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_reader),
):
    after: tuple[str, str] | None = None
    try:
        if cursor:
            created_at, doc_id = decode_cursor(cursor, 2)
            after = (created_at, doc_id)
    except ValueError as exc:
        raise ValidationError_(message=str(exc), details={"cursor": cursor}) from exc
    items, next_cursor = document_service.list_documents_page(
        db, course_id, after=after, limit=limit
    )
    return CursorPage(items=items, next_cursor=next_cursor, has_more=next_cursor is not None)


@router.post(
    "/courses/{course_id}/documents",
    response_model=DocumentListItem,
    status_code=201,
)
@limiter.limit("10/minute")
async def upload_document(
    request: Request,
    background_tasks: BackgroundTasks,
    course_id: str = PathParam(..., description="Course ID"),
    file: UploadFile = File(...),
    document_type: str = Form("lecture"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_manager),
):
    ext = Path(file.filename or "").suffix.lower()
    content_type = file.content_type or ""
    is_generic_text = ext in (".md", ".txt") and content_type in _GENERIC_MIME_TYPES
    if ext not in SUPPORTED_EXTENSIONS or not (content_type in _ALLOWED_MIME_TYPES or is_generic_text):
        raise HTTPException(
            status_code=415,
            detail="Unsupported file type. Allowed: PDF, PPTX, DOCX, MD, TXT.",
        )

    # The id is also a folder name.
    if course_service.get_course(db, course_id) is None:
        raise NotFoundError(resource="Course", identifier=course_id)

    content = await file.read(_MAX_UPLOAD_BYTES + 1)
    if len(content) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds the 50 MB size limit.")
    if not content.strip():
        raise HTTPException(status_code=422, detail="The file is empty.")
    valid = _content_fits(ext, content)
    if valid and ext in _OFFICE_FOLDER_BY_EXT:
        try:
            if not await run_in_threadpool(pipeline.office_file_fits, io.BytesIO(content)):
                raise HTTPException(status_code=413, detail=pipeline.OFFICE_FILE_TOO_LARGE_ERROR)
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, ValueError):
            valid = False
    if not valid:
        hint = " saved as UTF-8" if ext in (".md", ".txt") else ""
        raise HTTPException(
            status_code=415,
            detail=f"The content of this file is not a valid {ext[1:].upper()} document{hint}.",
        )

    # Browsers on Windows can send a path; control characters break the file system.
    filename = Path((file.filename or "upload").replace("\\", "/")).name
    filename = "".join(char for char in filename if char.isprintable())
    if len(filename.encode()) > _MAX_FILENAME_BYTES:
        raise HTTPException(status_code=422, detail="The file name is too long.")

    doc = document_service.create_document(
        db,
        course_id=course_id,
        filename=filename,
        size=len(content),
        mime_type=_MIME_BY_EXT[ext],
        document_type=document_type,
    )

    upload_path = UPLOADS_DIR / course_id
    upload_path.mkdir(parents=True, exist_ok=True)
    file_path = upload_path / f"{doc.id}_{filename}"
    try:
        file_path.write_bytes(content)
    except OSError as exc:
        await run_in_threadpool(document_service.delete_document, db, doc.id)
        raise HTTPException(status_code=500, detail="Failed to save uploaded file.") from exc

    await enqueue_or_run(
        request,
        background_tasks,
        "ingest_document",
        pipeline.run,
        document_id=doc.id,
        course_id=course_id,
        filename=filename,
        file_path=str(file_path),
        material_type=document_type,
    )
    return doc


@router.post(
    "/documents/{document_id}/reindex",
    response_model=DocumentStatusResponse,
    summary="Retry QVAC ingest for a document with indexing_status=qvac_pending or qvac_failed",
)
@limiter.limit("10/minute")
async def reindex_document(
    request: Request,
    background_tasks: BackgroundTasks,
    document_id: str = PathParam(..., description="Document ID"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_manager),
):
    doc = document_service.get_document(db, document_id)
    if doc is None:
        raise NotFoundError(resource="Document", identifier=document_id)

    jsonl_path = pipeline.QVAC_INGEST_DIR / f"{document_id}_contingency.jsonl"
    if not jsonl_path.exists():
        raise HTTPException(
            status_code=400,
            detail="JSONL index file not found. Re-upload the document to rebuild it.",
        )

    await enqueue_or_run(
        request,
        background_tasks,
        "reindex_document_qvac",
        pipeline.reindex_qvac,
        document_id=document_id,
        course_id=doc.course_id,
    )
    return document_service.get_document(db, document_id)


@router.post(
    "/documents/{document_id}/retry",
    response_model=DocumentStatusResponse,
    summary="Process a failed document again",
)
@limiter.limit("10/minute")
async def retry_document(
    request: Request,
    background_tasks: BackgroundTasks,
    document_id: str = PathParam(..., description="Document ID"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_manager),
):
    doc = document_service.get_document(db, document_id)
    if doc is None:
        raise NotFoundError(resource="Document", identifier=document_id)

    file_path = UPLOADS_DIR / doc.course_id / f"{doc.id}_{doc.filename}"
    if not file_path.exists():
        raise HTTPException(
            status_code=400,
            detail="Upload file not found on disk. Please re-upload the document.",
        )

    # In a thread: it can wait for a run that is saving the same document.
    await run_in_threadpool(document_service.reset_status, db, document_id, failed_only=True)

    await enqueue_or_run(
        request,
        background_tasks,
        "ingest_document",
        pipeline.run,
        document_id=doc.id,
        course_id=doc.course_id,
        filename=doc.filename,
        file_path=str(file_path),
        material_type=doc.document_type,
    )
    return document_service.get_document(db, document_id)


@router.get(
    "/documents/{document_id}/file",
    summary="Stream the original uploaded file (inline)",
)
def get_document_file(
    document_id: str = PathParam(..., description="Document ID"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_reader),
):
    doc = document_service.get_document(db, document_id)
    if doc is None:
        raise NotFoundError(resource="Document", identifier=document_id)

    file_path = UPLOADS_DIR / doc.course_id / f"{doc.id}_{doc.filename}"
    if not file_path.exists():
        raise HTTPException(
            status_code=404,
            detail="Original file is unavailable. Re-upload the document to view its source.",
        )

    return FileResponse(
        path=str(file_path),
        media_type=doc.mime_type or "application/octet-stream",
        filename=doc.filename,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get(
    "/documents/{document_id}/status",
    response_model=DocumentStatusResponse,
)
def get_document_status(
    document_id: str = PathParam(..., description="Document ID"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_reader),
):
    doc = document_service.get_document(db, document_id)
    if doc is None:
        raise NotFoundError(resource="Document", identifier=document_id)
    return doc


@router.get(
    "/documents/{document_id}",
    response_model=DocumentDetail,
)
def get_document_detail(
    document_id: str = PathParam(..., description="Document ID"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_reader),
):
    doc = document_service.get_document(db, document_id)
    if doc is None:
        raise NotFoundError(resource="Document", identifier=document_id)
    return doc


@router.get(
    "/documents/{document_id}/preview",
    response_model=DocumentPreview,
)
def get_document_preview(
    document_id: str = PathParam(..., description="Document ID"),
    page: int | None = Query(default=None, ge=1, le=2147483647),
    chunk: str | None = Query(default=None, description="Cited passage to open"),
    position: int | None = Query(default=None, ge=0, le=2147483647, description="Passage to read from"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_reader),
):
    preview = document_service.get_preview(db, document_id, page, chunk, position)
    if preview is None:
        raise NotFoundError(resource="Document", identifier=document_id)
    return preview


@router.get(
    "/documents/{document_id}/structure",
    response_model=DocumentStructure,
    summary="Heading tree with page spans and parent-chunk anchors",
)
def get_document_structure(
    document_id: str = PathParam(..., description="Document ID"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_reader),
):
    result = document_service.get_section_tree(db, document_id)
    if result is None:
        raise NotFoundError(resource="Document", identifier=document_id)
    return DocumentStructure(document_id=document_id, **result)


@router.delete(
    "/documents/{document_id}",
    status_code=200,
)
def delete_document(
    document_id: str = PathParam(..., description="Document ID"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_course_manager),
):
    deleted = document_service.delete_document(db, document_id)
    if not deleted:
        raise NotFoundError(resource="Document", identifier=document_id)
    return {"message": "Document deleted"}
