import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import boto3
from botocore.config import Config
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.storage.base import ObjectStorage
from app.adapters.storage.local import LocalStorage, get_storage
from app.core.config import settings
from app.core.exceptions import DocMindException, EntityNotFoundException
from app.ingestion.validator import validate_file_metadata
from app.models.entities import ConnectorSyncJob, Document, WorkspaceConnector, utc_now
from app.models.enums import ConnectorSyncStatus, ConnectorType, DocumentStatus, JobType
from app.repositories.audit import AuditRepository
from app.repositories.document import DocumentRepository
from app.repositories.job import JobRepository

logger = logging.getLogger("docmind.services.connectors")

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".csv", ".json"}
MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
}


def _derive_keys() -> tuple[bytes, bytes]:
    master = (settings.APP_SECRET_KEY or "docmind-dev-secret-key").encode("utf-8")
    enc_key = hashlib.sha256(b"docmind-connector-enc:" + master).digest()
    mac_key = hashlib.sha256(b"docmind-connector-mac:" + master).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: List[bytes] = []
    counter = 0
    while sum(len(b) for b in blocks) < length:
        blocks.append(hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest())
        counter += 1
    return b"".join(blocks)[:length]


def encrypt_credentials(payload: Dict[str, Any]) -> str:
    """Encrypts connector credentials using authenticated HMAC-CTR encryption."""
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    enc_key, mac_key = _derive_keys()
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(raw))
    ciphertext = bytes(a ^ b for a, b in zip(raw, stream))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(nonce + tag + ciphertext).decode("ascii")


def decrypt_credentials(token: str) -> Dict[str, Any]:
    """Verifies MAC tag and decrypts stored connector credentials."""
    blob = base64.urlsafe_b64decode(token.encode("ascii"))
    if len(blob) < 48:
        raise ValueError("Corrupted connector credential payload.")
    nonce, tag, ciphertext = blob[:16], blob[16:48], blob[48:]
    enc_key, mac_key = _derive_keys()
    expected_tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Connector credential integrity check failed.")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
    return json.loads(plaintext.decode("utf-8"))


def mask_credential(val: Optional[str]) -> str:
    if not val:
        return "IAM Role"
    s = val.strip()
    if len(s) <= 8:
        return "••••"
    return f"{s[:4]}••••{s[-4:]}"


def _build_s3_client(connector_type: str, cfg: Dict[str, Any], creds: Dict[str, Any]) -> Any:
    endpoint_url = (cfg.get("endpoint_url") or "").strip() or None
    region = (cfg.get("region") or ("auto" if connector_type == ConnectorType.R2.value else "us-east-1")).strip()
    role_arn = (creds.get("role_arn") or "").strip()

    if role_arn:
        sts = boto3.client("sts", region_name=region)
        assumed = sts.assume_role(RoleArn=role_arn, RoleSessionName="docmind-connector-sync")
        sc = assumed["Credentials"]
        return boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            region_name=region,
            aws_access_key_id=sc["AccessKeyId"],
            aws_secret_access_key=sc["SecretAccessKey"],
            aws_session_token=sc["SessionToken"],
            config=Config(signature_version="s3v4"),
        )

    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=region,
        aws_access_key_id=(creds.get("access_key_id") or "").strip(),
        aws_secret_access_key=(creds.get("secret_access_key") or "").strip(),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"} if endpoint_url else None),
    )


async def _put_storage_bytes(storage: ObjectStorage, object_key: str, data: bytes, content_type: str) -> None:
    if isinstance(storage, LocalStorage):
        path = storage._resolve_path(object_key)
        with open(path, "wb") as f:
            f.write(data)
        return
    client = getattr(storage, "client", None)
    bucket = getattr(storage, "bucket", None)
    if client and bucket:
        await asyncio.to_thread(
            client.put_object,
            Bucket=bucket,
            Key=object_key,
            Body=data,
            ContentType=content_type,
        )
        return
    raise DocMindException(
        status_code=500,
        code="STORAGE_UNSUPPORTED",
        title="Storage Error",
        detail="Configured storage adapter does not support server-side ingestion.",
    )


class S3ConnectorService:
    def __init__(self, db: AsyncSession, storage: Optional[ObjectStorage] = None):
        self.db = db
        self.storage = storage or get_storage()
        self.doc_repo = DocumentRepository(db)
        self.job_repo = JobRepository(db)
        self.audit_repo = AuditRepository(db)

    async def test_connection(
        self,
        connector_type: str,
        cfg: Dict[str, Any],
        creds: Dict[str, Any],
        s3_client: Any = None,
    ) -> None:
        bucket = (cfg.get("bucket") or "").strip()
        if not bucket:
            raise DocMindException(status_code=400, code="INVALID_BUCKET", title="Bad Request", detail="Bucket name is required.")
        prefix = (cfg.get("prefix") or "").lstrip("/")
        client = s3_client or _build_s3_client(connector_type, cfg, creds)
        try:
            await asyncio.to_thread(client.list_objects_v2, Bucket=bucket, Prefix=prefix, MaxKeys=1)
        except Exception as exc:
            raise DocMindException(
                status_code=400,
                code="CONNECTOR_AUTH_FAILED",
                title="Connection Failed",
                detail=f"Could not access bucket '{bucket}': {exc}",
            )

    async def create_connector(
        self,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        connector_type: str,
        display_name: str,
        cfg: Dict[str, Any],
        creds: Dict[str, Any],
        s3_client: Any = None,
    ) -> WorkspaceConnector:
        await self.test_connection(connector_type, cfg, creds, s3_client=s3_client)

        encrypted = encrypt_credentials(creds)
        connector = WorkspaceConnector(
            workspace_id=workspace_id,
            connector_type=connector_type,
            display_name=display_name.strip(),
            credentials_encrypted=encrypted,
            settings=cfg,
            sync_status=ConnectorSyncStatus.IDLE.value,
            created_by=user_id,
        )
        self.db.add(connector)
        await self.db.flush()

        await self.audit_repo.record_event(
            workspace_id=workspace_id,
            actor_user_id=user_id,
            action="CONNECTOR_CREATED",
            target_type="connector",
            target_id=connector.id,
            metadata={"connector_type": connector_type, "bucket": cfg.get("bucket")},
        )
        return connector

    async def list_connectors(self, workspace_id: uuid.UUID) -> List[WorkspaceConnector]:
        res = await self.db.execute(
            select(WorkspaceConnector)
            .where(WorkspaceConnector.workspace_id == workspace_id)
            .order_by(WorkspaceConnector.created_at.desc())
        )
        return list(res.scalars().all())

    async def get_connector(self, workspace_id: uuid.UUID, connector_id: uuid.UUID) -> WorkspaceConnector:
        res = await self.db.execute(
            select(WorkspaceConnector).where(
                WorkspaceConnector.id == connector_id,
                WorkspaceConnector.workspace_id == workspace_id,
            )
        )
        conn = res.scalar_one_or_none()
        if not conn:
            raise EntityNotFoundException("Connector", connector_id)
        return conn

    async def delete_connector(self, workspace_id: uuid.UUID, user_id: uuid.UUID, connector_id: uuid.UUID) -> None:
        conn = await self.get_connector(workspace_id, connector_id)
        await self.db.delete(conn)
        await self.db.flush()
        await self.audit_repo.record_event(
            workspace_id=workspace_id,
            actor_user_id=user_id,
            action="CONNECTOR_DELETED",
            target_type="connector",
            target_id=connector_id,
            metadata={"display_name": conn.display_name},
        )

    async def list_sync_jobs(self, workspace_id: uuid.UUID, connector_id: uuid.UUID) -> List[ConnectorSyncJob]:
        await self.get_connector(workspace_id, connector_id)
        res = await self.db.execute(
            select(ConnectorSyncJob)
            .where(
                ConnectorSyncJob.connector_id == connector_id,
                ConnectorSyncJob.workspace_id == workspace_id,
            )
            .order_by(ConnectorSyncJob.started_at.desc())
            .limit(20)
        )
        return list(res.scalars().all())

    async def sync_connector(
        self,
        workspace_id: uuid.UUID,
        connector_id: uuid.UUID,
        user_id: uuid.UUID,
        s3_client: Any = None,
    ) -> ConnectorSyncJob:
        conn = await self.get_connector(workspace_id, connector_id)
        conn.sync_status = ConnectorSyncStatus.SYNCING.value
        conn.last_error = None

        job_rec = ConnectorSyncJob(
            connector_id=conn.id,
            workspace_id=workspace_id,
            status="RUNNING",
        )
        self.db.add(job_rec)
        await self.db.flush()

        cfg = dict(conn.settings or {})
        bucket = (cfg.get("bucket") or "").strip()
        prefix = (cfg.get("prefix") or "").lstrip("/")
        target_space_id = uuid.UUID(cfg["space_id"]) if cfg.get("space_id") else None

        try:
            creds = decrypt_credentials(conn.credentials_encrypted)
            client = s3_client or _build_s3_client(conn.connector_type, cfg, creds)
            resp = await asyncio.to_thread(client.list_objects_v2, Bucket=bucket, Prefix=prefix, MaxKeys=100)
            objects = resp.get("Contents", []) if isinstance(resp, dict) else []

            existing_res = await self.db.execute(
                select(Document.filename, Document.size_bytes).where(
                    Document.workspace_id == workspace_id,
                    Document.status != DocumentStatus.DELETED.value,
                )
            )
            existing_set = {(row[0], int(row[1])) for row in existing_res.all()}

            discovered = 0
            synced = 0
            skipped = 0
            failed = 0
            errors: List[Dict[str, str]] = []

            for obj in objects:
                key = obj.get("Key", "")
                size_bytes = int(obj.get("Size", 0))
                if not key or key.endswith("/") or size_bytes <= 0:
                    continue
                filename = os.path.basename(key)
                _, ext = os.path.splitext(filename.lower())
                if ext not in SUPPORTED_EXTENSIONS:
                    continue

                discovered += 1
                if (filename, size_bytes) in existing_set:
                    skipped += 1
                    continue

                try:
                    get_resp = await asyncio.to_thread(client.get_object, Bucket=bucket, Key=key)
                    body_stream = get_resp["Body"]
                    raw_bytes = await asyncio.to_thread(body_stream.read)
                    mime = MIME_BY_EXT.get(ext, "application/octet-stream")
                    validate_file_metadata(filename, mime, len(raw_bytes))

                    checksum = hashlib.sha256(raw_bytes).hexdigest()
                    doc_id = uuid.uuid4()
                    object_key = f"raw/{workspace_id}/{doc_id}{ext}"
                    await _put_storage_bytes(self.storage, object_key, raw_bytes, mime)

                    doc = Document(
                        id=doc_id,
                        workspace_id=workspace_id,
                        uploaded_by=user_id,
                        space_id=target_space_id,
                        filename=filename,
                        mime_type=mime,
                        size_bytes=len(raw_bytes),
                        checksum_sha256=checksum,
                        object_key=object_key,
                        status=DocumentStatus.QUEUED.value,
                    )
                    self.db.add(doc)
                    await self.db.flush()

                    await self.job_repo.enqueue_job(
                        workspace_id=workspace_id,
                        job_type=JobType.INGEST_DOCUMENT.value,
                        payload={"document_id": str(doc.id), "processing_version": doc.processing_version},
                        idempotency_key=f"ingest-{doc.id}-v{doc.processing_version}",
                    )
                    existing_set.add((filename, len(raw_bytes)))
                    synced += 1
                except Exception as item_exc:
                    failed += 1
                    errors.append({"key": key, "error": getattr(item_exc, "detail", None) or str(item_exc)})

            job_rec.files_discovered = discovered
            job_rec.files_synced = synced
            job_rec.files_skipped = skipped
            job_rec.files_failed = failed
            job_rec.error_log = errors
            job_rec.finished_at = utc_now()
            job_rec.status = "PARTIAL" if failed > 0 and synced > 0 else ("FAILED" if failed > 0 and synced == 0 else "SUCCEEDED")

            conn.sync_status = ConnectorSyncStatus.IDLE.value if failed == 0 else ConnectorSyncStatus.ERROR.value
            conn.last_synced_at = utc_now()
            conn.files_synced_total += synced
            conn.last_error = errors[0]["error"] if errors else None

            await self.audit_repo.record_event(
                workspace_id=workspace_id,
                actor_user_id=user_id,
                action="CONNECTOR_SYNCED",
                target_type="connector",
                target_id=conn.id,
                metadata={"discovered": discovered, "synced": synced, "skipped": skipped, "failed": failed},
            )
            await self.db.flush()
            return job_rec
        except Exception as exc:
            err_msg = getattr(exc, "detail", None) or str(exc) or "Sync failed."
            job_rec.status = "FAILED"
            job_rec.error_log = [{"key": bucket, "error": err_msg}]
            job_rec.finished_at = utc_now()
            conn.sync_status = ConnectorSyncStatus.ERROR.value
            conn.last_error = err_msg
            await self.db.flush()
            return job_rec

    async def run_due_connector_syncs(self, s3_client: Any = None) -> int:
        """Runs scheduled auto-sync for enabled connectors whose sync interval has elapsed."""
        res = await self.db.execute(
            select(WorkspaceConnector).where(
                WorkspaceConnector.sync_status.in_(
                    [ConnectorSyncStatus.IDLE.value, ConnectorSyncStatus.ERROR.value]
                )
            )
        )
        connectors = list(res.scalars().all())
        now = utc_now()
        synced_count = 0

        for conn in connectors:
            cfg = dict(conn.settings or {})
            if not cfg.get("auto_sync", False):
                continue
            interval_mins = int(cfg.get("sync_interval_minutes") or 60)
            if conn.last_synced_at is not None:
                last_dt = (
                    conn.last_synced_at
                    if conn.last_synced_at.tzinfo
                    else conn.last_synced_at.replace(tzinfo=timezone.utc)
                )
                elapsed_mins = (now - last_dt).total_seconds() / 60.0
                if elapsed_mins < interval_mins:
                    continue

            actor_id = conn.created_by
            if not actor_id:
                continue
            await self.sync_connector(conn.workspace_id, conn.id, actor_id, s3_client=s3_client)
            synced_count += 1

        return synced_count
