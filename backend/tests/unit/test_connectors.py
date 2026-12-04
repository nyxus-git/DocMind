import io
import tempfile
import uuid
from datetime import timedelta
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.adapters.storage.local import LocalStorage
from app.ingestion.classifier import classify_document_tags
from app.models.entities import Base, Document, Job, User, Workspace, WorkspaceMember, utc_now
from app.models.enums import ConnectorType, JobType, WorkspaceRole, WorkspaceType
from app.services.connectors import (
    S3ConnectorService,
    decrypt_credentials,
    encrypt_credentials,
    mask_credential,
)


class _FakeS3Body:
    def __init__(self, data: bytes):
        self._buf = io.BytesIO(data)

    def read(self) -> bytes:
        return self._buf.read()


class _FakeS3Client:
    def __init__(self, objects: dict[str, bytes]):
        self.objects = objects

    def list_objects_v2(self, Bucket: str, Prefix: str = "", MaxKeys: int = 100):
        contents = [
            {"Key": k, "Size": len(v)}
            for k, v in self.objects.items()
            if k.startswith(Prefix)
        ][:MaxKeys]
        return {"Contents": contents}

    def get_object(self, Bucket: str, Key: str):
        return {"Body": _FakeS3Body(self.objects[Key])}


def test_credential_encryption_roundtrip_and_tamper_detection():
    secret_payload = {"access_key_id": "AKIA1234567890TEST", "secret_access_key": "super-secret-xyz"}
    token = encrypt_credentials(secret_payload)
    assert "AKIA1234567890TEST" not in token
    assert "super-secret-xyz" not in token
    assert decrypt_credentials(token) == secret_payload

    # Tampering with ciphertext must fail MAC verification
    tampered = token[:-4] + ("AAAA" if token[-4:] != "AAAA" else "BBBB")
    with pytest.raises(ValueError):
        decrypt_credentials(tampered)

    assert mask_credential("AKIA1234567890TEST") == "AKIA••••TEST"
    assert mask_credential(None) == "IAM Role"


@pytest.mark.asyncio
async def test_s3_connector_create_sync_delta_skip_and_delete():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            storage = LocalStorage(base_dir=tmpdir)
            fake_s3 = _FakeS3Client(
                {
                    "policies/": b"",
                    "policies/leave.txt": b"Employees receive 20 days of annual paid leave.",
                    "policies/handbook.md": b"# Handbook\nWelcome to Acme Corp.",
                    "policies/logo.png": b"\x89PNG\r\n\x1a\n",  # unsupported extension, ignored
                }
            )

            async with session_factory() as session:
                user_id = uuid.uuid4()
                ws_id = uuid.uuid4()
                user = User(id=user_id, email="admin@acme.com", password_hash="hash")
                ws = Workspace(
                    id=ws_id,
                    name="Acme",
                    slug="acme",
                    workspace_type=WorkspaceType.COMPANY.value,
                    created_by=user_id,
                )
                member = WorkspaceMember(workspace_id=ws_id, user_id=user_id, role=WorkspaceRole.OWNER.value)
                session.add_all([user, ws, member])
                await session.commit()

                svc = S3ConnectorService(session, storage=storage)
                conn = await svc.create_connector(
                    workspace_id=ws_id,
                    user_id=user_id,
                    connector_type=ConnectorType.S3.value,
                    display_name="HR S3 Bucket",
                    cfg={"bucket": "acme-docs", "prefix": "policies/", "region": "us-east-1"},
                    creds={"access_key_id": "AKIA1234567890TEST", "secret_access_key": "secret123"},
                    s3_client=fake_s3,
                )
                assert "secret123" not in conn.credentials_encrypted

                # First sync: 2 supported files discovered & synced
                job1 = await svc.sync_connector(ws_id, conn.id, user_id, s3_client=fake_s3)
                assert job1.status == "SUCCEEDED"
                assert job1.files_discovered == 2
                assert job1.files_synced == 2
                assert job1.files_skipped == 0
                assert job1.files_failed == 0

                docs = (await session.execute(select(Document).where(Document.workspace_id == ws_id))).scalars().all()
                assert len(docs) == 2

                jobs_enqueued = (
                    await session.execute(
                        select(Job).where(Job.workspace_id == ws_id, Job.job_type == JobType.INGEST_DOCUMENT.value)
                    )
                ).scalars().all()
                assert len(jobs_enqueued) == 2

                # Second sync: same files are skipped (idempotent delta sync)
                job2 = await svc.sync_connector(ws_id, conn.id, user_id, s3_client=fake_s3)
                assert job2.status == "SUCCEEDED"
                assert job2.files_discovered == 2
                assert job2.files_synced == 0
                assert job2.files_skipped == 2

                history = await svc.list_sync_jobs(ws_id, conn.id)
                assert len(history) == 2

                await svc.delete_connector(ws_id, user_id, conn.id)
                assert len(await svc.list_connectors(ws_id)) == 0
    finally:
        await engine.dispose()


def test_classify_document_tags_categories():
    hr_tags = classify_document_tags("Employee_Leave_Policy.pdf", "Annual vacation, PTO, payroll, and onboarding benefits.")
    assert "HR & People" in hr_tags

    legal_tags = classify_document_tags("Master_NDA.docx", "This agreement covers indemnity, liability, and governing law.")
    assert "Legal & Compliance" in legal_tags

    eng_tags = classify_document_tags("Architecture.md", "Docker deployment, database latency, and API endpoint SLA.")
    assert "Engineering & IT" in eng_tags

    fallback_tags = classify_document_tags("notes.txt", "Random miscellaneous text without keywords.")
    assert fallback_tags == ["General"]


@pytest.mark.asyncio
async def test_scheduled_run_due_connector_syncs():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            storage = LocalStorage(base_dir=tmpdir)
            fake_s3 = _FakeS3Client({"docs/billing.txt": b"Quarterly invoice and tax summary."})

            async with session_factory() as session:
                user_id = uuid.uuid4()
                ws_id = uuid.uuid4()
                session.add_all([
                    User(id=user_id, email="ops@acme.com", password_hash="hash"),
                    Workspace(id=ws_id, name="Acme", slug="acme-auto", workspace_type=WorkspaceType.COMPANY.value, created_by=user_id),
                    WorkspaceMember(workspace_id=ws_id, user_id=user_id, role=WorkspaceRole.OWNER.value),
                ])
                await session.commit()

                svc = S3ConnectorService(session, storage=storage)
                conn = await svc.create_connector(
                    workspace_id=ws_id,
                    user_id=user_id,
                    connector_type=ConnectorType.S3.value,
                    display_name="Auto Sync S3",
                    cfg={"bucket": "acme-auto", "prefix": "docs/", "region": "us-east-1", "auto_sync": True, "sync_interval_minutes": 60},
                    creds={"access_key_id": "AKIA1234567890TEST", "secret_access_key": "secret123"},
                    s3_client=fake_s3,
                )

                # Never synced yet -> should be due and sync 1 connector
                ran1 = await svc.run_due_connector_syncs(s3_client=fake_s3)
                assert ran1 == 1

                # Just synced -> should NOT run again before interval elapses
                ran2 = await svc.run_due_connector_syncs(s3_client=fake_s3)
                assert ran2 == 0

                # Backdate last_synced_at past 60m -> should run again
                conn.last_synced_at = utc_now() - timedelta(minutes=75)
                await session.flush()
                ran3 = await svc.run_due_connector_syncs(s3_client=fake_s3)
                assert ran3 == 1
    finally:
        await engine.dispose()

