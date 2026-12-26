import uuid
from typing import List, Optional
from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from app.adapters.storage.local import LocalStorage, get_storage
from app.api.v1.dependencies import (
    WorkspaceContext,
    get_current_workspace,
    require_document_write_access,
    require_write_access,
)
from app.core.config import settings
from app.core.exceptions import DocMindException
from app.core.http_safety import resolve_safe_inline_mime, sanitize_download_filename
from app.core.security import verify_storage_signature
from app.db.session import get_db
from app.repositories.workspace import WorkspaceRepository
from app.schemas.common import MessageResponse
from app.schemas.compliance import DocumentComplianceScanResponse
from app.schemas.document import (
    BatchAssignSpaceRequest,
    BatchAssignSpaceResponse,
    BatchDeleteDocumentsRequest,
    BatchDeleteDocumentsResponse,
    DocumentContentResponse,
    DocumentDTO,
    DocumentUpdateDTO,
    SignedDownloadResponse,
    UploadCompleteResponse,
    UploadIntentRequest,
    UploadIntentResponse,
)
from app.schemas.intelligence import DocumentSummaryResponse, ExtractionPresetRequest, ExtractionResponse
from app.services.ai_intelligence import IntelligenceService
from app.services.compliance import ComplianceScannerService
from app.services.document import DocumentService

router = APIRouter(prefix="/documents", tags=["Documents"])


@router.post("/upload-intents", response_model=UploadIntentResponse, status_code=status.HTTP_201_CREATED)
async def create_upload_intent(
    req: UploadIntentRequest,
    ctx: WorkspaceContext = Depends(require_document_write_access),
    db: AsyncSession = Depends(get_db)
):
    doc_service = DocumentService(db)
    return await doc_service.create_upload_intent(
        workspace_id=ctx.workspace.id,
        user_id=ctx.user.id,
        filename=req.filename,
        declared_mime=req.declared_mime,
        size_bytes=req.size_bytes,
        checksum_sha256=req.checksum_sha256,
        space_id=req.space_id,
    )


@router.post("/{document_id}/complete", response_model=UploadCompleteResponse, status_code=status.HTTP_202_ACCEPTED)
async def complete_upload(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_document_write_access),
    db: AsyncSession = Depends(get_db)
):
    doc_service = DocumentService(db)
    job_id = await doc_service.complete_upload(ctx.workspace.id, document_id)
    return UploadCompleteResponse(
        document_id=document_id,
        status="QUEUED",
        job_id=job_id
    )


@router.get("", response_model=List[DocumentDTO])
async def list_documents(
    status: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    space_id: Optional[uuid.UUID] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    ctx: WorkspaceContext = Depends(get_current_workspace),
    db: AsyncSession = Depends(get_db)
):
    allowed_spaces = await WorkspaceRepository(db).get_accessible_space_ids(ctx.workspace.id, ctx.user.id, ctx.role)
    doc_service = DocumentService(db)
    return await doc_service.list_documents(
        workspace_id=ctx.workspace.id,
        status=status,
        search=q,
        limit=limit,
        allowed_space_ids=allowed_spaces,
        space_id=space_id,
    )


@router.get("/{document_id}", response_model=DocumentDTO)
async def get_document(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_current_workspace),
    db: AsyncSession = Depends(get_db)
):
    allowed_spaces = await WorkspaceRepository(db).get_accessible_space_ids(ctx.workspace.id, ctx.user.id, ctx.role)
    doc_service = DocumentService(db)
    return await doc_service.get_document(ctx.workspace.id, document_id, allowed_space_ids=allowed_spaces)


@router.patch("/{document_id}", response_model=DocumentDTO)
async def update_document(
    document_id: uuid.UUID,
    req: DocumentUpdateDTO,
    ctx: WorkspaceContext = Depends(require_document_write_access),
    db: AsyncSession = Depends(get_db)
):
    doc_service = DocumentService(db)
    return await doc_service.update_document(
        workspace_id=ctx.workspace.id,
        document_id=document_id,
        filename=req.filename,
        tags=req.tags,
        space_id=req.space_id,
        clear_space=req.clear_space,
    )


@router.post("/{document_id}/retry", response_model=UploadCompleteResponse)
async def retry_document_processing(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_document_write_access),
    db: AsyncSession = Depends(get_db)
):
    doc_service = DocumentService(db)
    job_id = await doc_service.retry_processing(ctx.workspace.id, document_id)
    return UploadCompleteResponse(
        document_id=document_id,
        status="QUEUED",
        job_id=job_id
    )


@router.post("/{document_id}/reindex", response_model=UploadCompleteResponse, status_code=status.HTTP_202_ACCEPTED)
async def reindex_document(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_document_write_access),
    db: AsyncSession = Depends(get_db)
):
    """Re-runs ingestion and vector embedding on an existing READY or FAILED document."""
    doc_service = DocumentService(db)
    job_id = await doc_service.reindex_document(
        ctx.workspace.id,
        document_id,
        actor_user_id=ctx.user.id,
    )
    return UploadCompleteResponse(
        document_id=document_id,
        status="QUEUED",
        job_id=job_id
    )


@router.post("/{document_id}/download-url", response_model=SignedDownloadResponse)
async def get_document_download_url(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_current_workspace),
    db: AsyncSession = Depends(get_db)
):
    allowed_spaces = await WorkspaceRepository(db).get_accessible_space_ids(ctx.workspace.id, ctx.user.id, ctx.role)
    doc_service = DocumentService(db)
    url = await doc_service.get_download_url(ctx.workspace.id, document_id, allowed_space_ids=allowed_spaces)
    from datetime import datetime, timedelta, timezone
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=120)).isoformat()
    return SignedDownloadResponse(download_url=url, expires_at=expires_at)


@router.get("/{document_id}/content", response_model=DocumentContentResponse)
async def get_document_content(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_current_workspace),
    db: AsyncSession = Depends(get_db),
):
    allowed_spaces = await WorkspaceRepository(db).get_accessible_space_ids(ctx.workspace.id, ctx.user.id, ctx.role)
    doc_service = DocumentService(db)
    return await doc_service.get_document_content(ctx.workspace.id, document_id, allowed_space_ids=allowed_spaces)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_document_write_access),
    db: AsyncSession = Depends(get_db)
):
    doc_service = DocumentService(db)
    await doc_service.delete_document(ctx.workspace.id, document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{document_id}/summary", response_model=DocumentSummaryResponse)
async def get_document_summary(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_current_workspace),
    db: AsyncSession = Depends(get_db)
):
    allowed_spaces = await WorkspaceRepository(db).get_accessible_space_ids(ctx.workspace.id, ctx.user.id, ctx.role)
    intel_service = IntelligenceService(db)
    return await intel_service.get_or_generate_summary(ctx.workspace.id, document_id, allowed_space_ids=allowed_spaces)


@router.post("/{document_id}/extract", response_model=ExtractionResponse)
async def extract_document_preset(
    document_id: uuid.UUID,
    req: ExtractionPresetRequest,
    ctx: WorkspaceContext = Depends(require_write_access),
    db: AsyncSession = Depends(get_db)
):
    allowed_spaces = await WorkspaceRepository(db).get_accessible_space_ids(ctx.workspace.id, ctx.user.id, ctx.role)
    intel_service = IntelligenceService(db)
    return await intel_service.extract_preset(
        workspace_id=ctx.workspace.id,
        document_id=document_id,
        preset_id=req.preset_id,
        user_id=ctx.user.id,
        allowed_space_ids=allowed_spaces,
    )


@router.post("/batch-delete", response_model=BatchDeleteDocumentsResponse)
async def batch_delete_documents(
    req: BatchDeleteDocumentsRequest,
    ctx: WorkspaceContext = Depends(require_document_write_access),
    db: AsyncSession = Depends(get_db)
):
    doc_service = DocumentService(db)
    deleted_ids = await doc_service.batch_delete_documents(ctx.workspace.id, req.document_ids)
    return BatchDeleteDocumentsResponse(
        deleted_count=len(deleted_ids),
        document_ids=deleted_ids
    )


@router.post("/batch-assign-space", response_model=BatchAssignSpaceResponse)
async def batch_assign_space(
    req: BatchAssignSpaceRequest,
    ctx: WorkspaceContext = Depends(require_document_write_access),
    db: AsyncSession = Depends(get_db)
):
    doc_service = DocumentService(db)
    count = await doc_service.batch_assign_space(ctx.workspace.id, req.document_ids, req.space_id)
    return BatchAssignSpaceResponse(
        updated_count=count,
        document_ids=req.document_ids
    )


@router.post("/{document_id}/compliance-scan", response_model=DocumentComplianceScanResponse)
async def scan_document_compliance(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_current_workspace),
    db: AsyncSession = Depends(get_db)
):
    allowed_spaces = await WorkspaceRepository(db).get_accessible_space_ids(ctx.workspace.id, ctx.user.id, ctx.role)
    scanner = ComplianceScannerService(db)
    return await scanner.scan_document(ctx.workspace.id, document_id, allowed_space_ids=allowed_spaces)



# Signed local storage upload/download handler when R2 is not configured
mock_storage_router = APIRouter(prefix="/mock-storage", tags=["Mock Storage"])


@mock_storage_router.put("/upload")
async def mock_upload(
    request: Request,
    key: str = Query(...),
    exp: int = Query(...),
    sig: str = Query(...),
):
    storage = get_storage()
    if not isinstance(storage, LocalStorage):
        raise DocMindException(status_code=404, code="STORAGE_MODE_R2", title="Not Found", detail="Local storage endpoint is disabled when R2 is configured.")
    if not verify_storage_signature(key, "upload", exp, sig):
        raise DocMindException(status_code=403, code="INVALID_UPLOAD_SIGNATURE", title="Forbidden", detail="Signed upload URL is invalid or expired.")
    max_bytes = max(settings.MAX_FILE_MB, 100) * 1024 * 1024
    body = await request.body()
    if len(body) > max_bytes:
        raise DocMindException(status_code=413, code="FILE_TOO_LARGE", title="Payload Too Large", detail="Uploaded payload exceeds server maximum.")
    await storage.save_bytes(key, body)
    return {"status": "uploaded", "size": len(body)}


@mock_storage_router.get("/download")
async def mock_download(
    key: str = Query(...),
    exp: int = Query(...),
    sig: str = Query(...),
    fn: Optional[str] = Query(None),
    ct: Optional[str] = Query(None),
):
    storage = get_storage()
    if not isinstance(storage, LocalStorage):
        raise DocMindException(status_code=404, code="STORAGE_MODE_R2", title="Not Found", detail="Local storage endpoint is disabled when R2 is configured.")
    if not verify_storage_signature(key, "download", exp, sig):
        raise DocMindException(status_code=403, code="INVALID_DOWNLOAD_SIGNATURE", title="Forbidden", detail="Signed download URL is invalid or expired.")
    try:
        data = await storage.download_bytes(key)
    except FileNotFoundError:
        raise DocMindException(status_code=404, code="STORAGE_OBJECT_MISSING", title="Not Found", detail="Stored object not found.")
    media_type = resolve_safe_inline_mime(fn, ct)
    headers = {}
    if fn:
        headers["Content-Disposition"] = f'inline; filename="{sanitize_download_filename(fn)}"'
    return Response(content=data, media_type=media_type, headers=headers)
