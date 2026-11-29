import json
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.adapters.ai.base import EmbeddingProvider, LLMProvider, LLMResult
from app.adapters.ai.gemini import GeminiLLM
from app.models.entities import (
    Base,
    Conversation,
    Document,
    DocumentChunk,
    Message,
    MessageCitation,
    UsageEvent,
    User,
    Workspace,
    WorkspaceMember,
)
from app.models.enums import DocumentStatus, WorkspaceRole
from app.services.ai_chat import ChatService


class _MockEmbedding(EmbeddingProvider):
    async def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [[0.1] * 768 for _ in texts]

    async def embed_query(self, text: str) -> List[float]:
        return [0.1] * 768


class _MockStreamingLLM(LLMProvider):
    def __init__(self, tokens: Optional[List[str]] = None, raise_error: bool = False):
        self.tokens = tokens or [
            "Liability is capped at 12 months [S2]. ",
            "Termination requires 30 days notice [S1]. ",
            "Invalid tag [S99].",
        ]
        self.raise_error = raise_error
        self.last_system_prompt: str = ""

    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        response_schema: Optional[Dict[str, Any]] = None,
        max_tokens: int = 1500,
        temperature: float = 0.2,
    ) -> LLMResult:
        return LLMResult(text="ok", parsed_json=None)

    async def generate_stream(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 4000,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        self.last_system_prompt = system_prompt
        if self.raise_error:
            raise RuntimeError("Simulated upstream failure")
        for tok in self.tokens:
            yield tok


async def _setup_db():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    return engine, session_factory


async def _seed_workspace(session):
    user_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    conv_id = uuid.uuid4()

    user = User(id=user_id, email="stream@docmind.ai", password_hash="hash")
    ws = Workspace(id=ws_id, name="Stream WS", slug="stream-ws", created_by=user_id)
    member = WorkspaceMember(workspace_id=ws_id, user_id=user_id, role=WorkspaceRole.OWNER.value)
    doc = Document(
        id=doc_id,
        workspace_id=ws_id,
        uploaded_by=user_id,
        filename="Policy_Handbook.pdf",
        mime_type="application/pdf",
        size_bytes=12345,
        checksum_sha256="b" * 64,
        object_key=f"raw/{ws_id}/{doc_id}.bin",
        status=DocumentStatus.READY.value,
    )
    conv = Conversation(
        id=conv_id,
        workspace_id=ws_id,
        created_by=user_id,
        title="Policy Check",
        selected_doc_ids=[str(doc_id)],
    )
    chunk1 = DocumentChunk(
        workspace_id=ws_id,
        document_id=doc_id,
        chunk_index=0,
        page_start=1,
        page_end=1,
        section_path="Termination",
        content="Termination requires 30 days written notice.",
        token_count=8,
        embedding=[0.1] * 768,
    )
    chunk2 = DocumentChunk(
        workspace_id=ws_id,
        document_id=doc_id,
        chunk_index=1,
        page_start=2,
        page_end=2,
        section_path="Liability",
        content="Total liability is capped at 12 months of fees.",
        token_count=9,
        embedding=[0.1] * 768,
    )
    session.add_all([user, ws, member, doc, conv, chunk1, chunk2])
    await session.commit()
    return user_id, ws_id, doc_id, conv_id


def _parse_sse_events(chunks: List[str]) -> List[Dict[str, Any]]:
    events = []
    for raw in chunks:
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip()))
    return events


@pytest.mark.asyncio
async def test_stream_message_tokens_citations_order_and_persistence():
    engine, session_factory = await _setup_db()
    try:
        async with session_factory() as session:
            user_id, ws_id, _, conv_id = await _seed_workspace(session)
            llm = _MockStreamingLLM()
            svc = ChatService(session, llm=llm, embedding=_MockEmbedding())

            raw_chunks = [
                c
                async for c in svc.stream_message(
                    workspace_id=ws_id,
                    user_id=user_id,
                    conversation_id=conv_id,
                    content="What are the liability and termination terms?",
                    response_language="Hindi",
                )
            ]
            events = _parse_sse_events(raw_chunks)

            token_events = [e for e in events if e["type"] == "token"]
            meta_events = [e for e in events if e["type"] == "meta"]

            assert len(token_events) == 3
            assert len(meta_events) == 1

            meta = meta_events[0]
            assert meta["insufficient_evidence"] is False
            assert len(meta["suggested_followups"]) > 0
            # Citations must be sorted numerically [S1, S2] and [S99] stripped
            assert [c["source_label"] for c in meta["citations"]] == ["S1", "S2"]
            # Language instruction must be injected
            assert "Hindi" in llm.last_system_prompt

            # Verify persisted message has [S99] stripped
            msg_res = await session.execute(
                select(Message).where(Message.conversation_id == conv_id, Message.role == "assistant")
            )
            asst_msg = msg_res.scalar_one()
            assert "[S99]" not in asst_msg.content
            assert "[S1]" in asst_msg.content
            assert "[S2]" in asst_msg.content

            cit_res = await session.execute(
                select(MessageCitation).where(MessageCitation.message_id == asst_msg.id)
            )
            assert len(cit_res.scalars().all()) == 2

            usage_res = await session.execute(
                select(UsageEvent).where(UsageEvent.workspace_id == ws_id)
            )
            assert len(usage_res.scalars().all()) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_stream_message_error_handling_no_name_error():
    engine, session_factory = await _setup_db()
    try:
        async with session_factory() as session:
            user_id, ws_id, _, conv_id = await _seed_workspace(session)
            llm = _MockStreamingLLM(raise_error=True)
            svc = ChatService(session, llm=llm, embedding=_MockEmbedding())

            raw_chunks = [
                c
                async for c in svc.stream_message(
                    workspace_id=ws_id,
                    user_id=user_id,
                    conversation_id=conv_id,
                    content="Explain termination notice",
                )
            ]
            events = _parse_sse_events(raw_chunks)
            error_events = [e for e in events if e["type"] == "error"]
            assert len(error_events) == 1
            assert "failed" in error_events[0]["message"].lower()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_gemini_offline_generate_stream_yields_grounded_chunks():
    llm = GeminiLLM(api_key="")
    prompt = (
        "<evidence>\n"
        "[S1] (Document: 'Policy.pdf', Page: 1, Section: Leave):\n"
        "Employees receive 20 days of annual paid leave per calendar year.\n"
        "</evidence>\n\n"
        "User Question: How many paid leave days do employees get?"
    )
    chunks = [c async for c in llm.generate_stream(prompt=prompt)]
    full = "".join(chunks)
    assert len(chunks) >= 2
    assert "20 days" in full or "paid leave" in full.lower()

