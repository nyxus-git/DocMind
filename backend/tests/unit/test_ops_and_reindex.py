import json
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.adapters.ai.base import EmbeddingProvider, LLMProvider, LLMResult
from app.adapters.storage.local import LocalStorage
from app.api.v1.health import health_live, health_ready
from app.core.exceptions import DocMindException
from app.models.entities import (
    AuditEvent,
    Base,
    Conversation,
    Document,
    DocumentChunk,
    Job,
    Message,
    MessageCitation,
    User,
    Workspace,
    WorkspaceMember,
)
from app.models.enums import DocumentStatus, JobStatus, WorkspaceRole
from app.services.ai_chat import (
    ChatService,
    _extract_cited_labels,
    _sanitize_citation_brackets,
)
from app.services.document import DocumentService


class _StubEmbedding(EmbeddingProvider):
    async def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [[0.1] * 768 for _ in texts]

    async def embed_query(self, text: str) -> List[float]:
        return [0.1] * 768


class _MultiTagLLM(LLMProvider):
    def __init__(self, parsed_json: Optional[Dict[str, Any]] = None, stream_tokens: Optional[List[str]] = None):
        self.parsed_json = parsed_json
        self.stream_tokens = stream_tokens or []

    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        response_schema: Optional[Dict[str, Any]] = None,
        max_tokens: int = 1500,
        temperature: float = 0.2,
    ) -> LLMResult:
        return LLMResult(
            text="ok",
            parsed_json=self.parsed_json,
            input_tokens=100,
            output_tokens=50,
            model="gemini-3.1-flash-lite",
            latency_ms=42,
        )

    async def generate_stream(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 4000,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        for tok in self.stream_tokens:
            yield tok


async def _setup_memory_db():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    return engine, session_factory


async def _seed_doc_and_conv(session, status: str = DocumentStatus.READY.value):
    user_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    conv_id = uuid.uuid4()

    user = User(id=user_id, email=f"ops-{uuid.uuid4().hex[:6]}@docmind.ai", password_hash="hash")
    ws = Workspace(id=ws_id, name="Ops WS", slug=f"ops-ws-{uuid.uuid4().hex[:6]}", created_by=user_id)
    member = WorkspaceMember(workspace_id=ws_id, user_id=user_id, role=WorkspaceRole.OWNER.value)
    doc = Document(
        id=doc_id,
        workspace_id=ws_id,
        uploaded_by=user_id,
        filename="Ops_Runbook.pdf",
        mime_type="application/pdf",
        size_bytes=1024,
        checksum_sha256="c" * 64,
        object_key=f"raw/{ws_id}/{doc_id}.bin",
        status=status,
        page_count=2,
    )
    conv = Conversation(
        id=conv_id,
        workspace_id=ws_id,
        created_by=user_id,
        title="Ops Chat",
        selected_doc_ids=[str(doc_id)],
    )
    chunk1 = DocumentChunk(
        workspace_id=ws_id,
        document_id=doc_id,
        chunk_index=0,
        page_start=1,
        page_end=1,
        section_path="Section 1",
        content="Deployments pull GHCR images automatically on push to main.",
        token_count=10,
        embedding=[0.1] * 768,
    )
    chunk2 = DocumentChunk(
        workspace_id=ws_id,
        document_id=doc_id,
        chunk_index=1,
        page_start=2,
        page_end=2,
        section_path="Section 2",
        content="Readiness probes verify PostgreSQL connectivity before traffic shift.",
        token_count=10,
        embedding=[0.1] * 768,
    )
    session.add_all([user, ws, member, doc, conv, chunk1, chunk2])
    await session.commit()
    return user_id, ws_id, doc_id, conv_id


def test_multi_tag_citation_sanitization_and_extraction():
    valid = {"S1", "S2"}
    raw = "Fact one [S1, S99, S2]. Fake only [S88]. Note [see appendix] remains."
    cleaned = _sanitize_citation_brackets(raw, valid)
    assert cleaned == "Fact one [S1, S2]. Fake only . Note [see appendix] remains."
    assert _extract_cited_labels(cleaned, valid) == ["S1", "S2"]


@pytest.mark.asyncio
async def test_send_message_handles_grouped_tags_and_abstention_clears_citations():
    engine, session_factory = await _setup_memory_db()
    try:
        async with session_factory() as session:
            user_id, ws_id, doc_id, conv_id = await _seed_doc_and_conv(session)

            # 1. Grouped bracket tag [S1, S99, S2] with S2 missing from JSON citations array
            llm = _MultiTagLLM(
                parsed_json={
                    "answer": "GHCR pull and readiness checks run on deploy [S1, S99, S2].",
                    "insufficient_evidence": False,
                    "citations": [{"source_id": "S1", "claim": "Pull GHCR images"}],
                    "suggested_followups": [],
                }
            )
            svc = ChatService(session, llm=llm, embedding=_StubEmbedding())
            resp = await svc.send_message(
                workspace_id=ws_id,
                user_id=user_id,
                conversation_id=conv_id,
                content="How do deploys and health checks work?",
                document_ids=[doc_id],
            )
            assert "[S99]" not in resp.content
            assert "[S1, S2]" in resp.content
            assert [c.source_label for c in resp.citations] == ["S1", "S2"]

            # 2. Insufficient evidence clears any stray model citations
            llm_abs = _MultiTagLLM(
                parsed_json={
                    "answer": "Ignored fallback text [S1].",
                    "insufficient_evidence": True,
                    "citations": [{"source_id": "S1", "claim": "Stray citation"}],
                    "suggested_followups": [],
                }
            )
            svc_abs = ChatService(session, llm=llm_abs, embedding=_StubEmbedding())
            resp_abs = await svc_abs.send_message(
                workspace_id=ws_id,
                user_id=user_id,
                conversation_id=conv_id,
                content="What is the Redis replica count?",
                document_ids=[doc_id],
            )
            assert resp_abs.insufficient_evidence is True
            assert resp_abs.citations == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_stream_message_clears_citations_on_abstention():
    engine, session_factory = await _setup_memory_db()
    try:
        async with session_factory() as session:
            user_id, ws_id, doc_id, conv_id = await _seed_doc_and_conv(session)
            llm = _MultiTagLLM(
                stream_tokens=[
                    "I could not find enough information in the selected documents ",
                    "to answer reliably despite [S1].",
                ]
            )
            svc = ChatService(session, llm=llm, embedding=_StubEmbedding())
            raw = [
                chunk
                async for chunk in svc.stream_message(
                    workspace_id=ws_id,
                    user_id=user_id,
                    conversation_id=conv_id,
                    content="Unknown topic?",
                    document_ids=[doc_id],
                )
            ]
            events = [json.loads(line[5:].strip()) for c in raw for line in c.splitlines() if line.startswith("data:")]
            meta = [e for e in events if e["type"] == "meta"][0]
            assert meta["insufficient_evidence"] is True
            assert meta["citations"] == []

            msg = (
                await session.execute(select(Message).where(Message.id == uuid.UUID(meta["message_id"])))
            ).scalar_one()
            cits = (
                await session.execute(select(MessageCitation).where(MessageCitation.message_id == msg.id))
            ).scalars().all()
            assert cits == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_reindex_document_and_health_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_GIT_SHA", "abc1234deadbeef")
    monkeypatch.setenv("BUILD_TIMESTAMP", "2026-12-26T00:00:00Z")

    engine, session_factory = await _setup_memory_db()
    try:
        async with session_factory() as session:
            user_id, ws_id, doc_id, _ = await _seed_doc_and_conv(session, status=DocumentStatus.READY.value)
            storage = LocalStorage(base_dir=str(tmp_path))
            doc_svc = DocumentService(session, storage=storage)

            # Missing raw binary returns 404 STORAGE_OBJECT_MISSING before mutating status
            with pytest.raises(DocMindException) as exc_info:
                await doc_svc.reindex_document(ws_id, doc_id, actor_user_id=user_id)
            assert exc_info.value.code == "STORAGE_OBJECT_MISSING"

            # Save binary, re-index should succeed and bump processing_version
            doc = (await session.execute(select(Document).where(Document.id == doc_id))).scalar_one()
            await storage.save_bytes(doc.object_key, b"%PDF-1.4\nhello")

            job_id = await doc_svc.reindex_document(ws_id, doc_id, actor_user_id=user_id)
            await session.commit()

            refreshed = (await session.execute(select(Document).where(Document.id == doc_id))).scalar_one()
            job = (await session.execute(select(Job).where(Job.id == job_id))).scalar_one()
            audit = (
                await session.execute(
                    select(AuditEvent).where(
                        AuditEvent.target_id == doc_id,
                        AuditEvent.action == "DOCUMENT_REINDEXED",
                    )
                )
            ).scalar_one()

            assert refreshed.processing_version == 2
            assert refreshed.status == DocumentStatus.QUEUED.value
            assert job.status == JobStatus.QUEUED.value
            assert job.payload["processing_version"] == 2
            assert audit is not None

            # Health endpoints expose git_sha, build_timestamp, and running_jobs
            live = await health_live()
            ready = await health_ready(db=session)
            assert isinstance(ready, dict)
            assert live["git_sha"] == "abc1234deadbeef"
            assert live["build_timestamp"] == "2026-12-26T00:00:00Z"
            assert ready["status"] == "ready"
            assert ready["git_sha"] == "abc1234deadbeef"
            assert ready["queued_jobs"] == 1
            assert ready["running_jobs"] == 0
    finally:
        await engine.dispose()
