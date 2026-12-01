import uuid
from decimal import Decimal
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.v1.company import get_company_analytics
from app.api.v1.dependencies import WorkspaceContext
from app.models.entities import (
    Base,
    Conversation,
    Document,
    KnowledgeSpace,
    Message,
    MessageFeedback,
    UsageEvent,
    User,
    Workspace,
    WorkspaceMember,
)
from app.models.enums import DocumentStatus, WorkspaceRole, WorkspaceType


@pytest.mark.asyncio
async def test_company_analytics_aggregates_all_metrics():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            admin_id = uuid.uuid4()
            emp_id = uuid.uuid4()
            ws_id = uuid.uuid4()
            space_id = uuid.uuid4()
            doc1_id = uuid.uuid4()
            doc2_id = uuid.uuid4()
            conv_id = uuid.uuid4()

            admin = User(id=admin_id, email="admin@acme.com", password_hash="hash")
            emp = User(id=emp_id, email="emp@acme.com", password_hash="hash")
            ws = Workspace(
                id=ws_id,
                name="Acme Corp",
                slug="acme",
                workspace_type=WorkspaceType.COMPANY.value,
                created_by=admin_id,
            )
            m1 = WorkspaceMember(workspace_id=ws_id, user_id=admin_id, role=WorkspaceRole.OWNER.value)
            m2 = WorkspaceMember(workspace_id=ws_id, user_id=emp_id, role=WorkspaceRole.EMPLOYEE.value)
            hr_space = KnowledgeSpace(id=space_id, workspace_id=ws_id, name="HR Policies", slug="hr")

            d1 = Document(
                id=doc1_id,
                workspace_id=ws_id,
                space_id=space_id,
                uploaded_by=admin_id,
                filename="Leave_Policy.pdf",
                mime_type="application/pdf",
                size_bytes=2048,
                checksum_sha256="a" * 64,
                object_key="k1",
                status=DocumentStatus.READY.value,
            )
            d2 = Document(
                id=doc2_id,
                workspace_id=ws_id,
                space_id=None,
                uploaded_by=admin_id,
                filename="General_FAQ.pdf",
                mime_type="application/pdf",
                size_bytes=1024,
                checksum_sha256="b" * 64,
                object_key="k2",
                status=DocumentStatus.FAILED.value,
            )

            conv = Conversation(id=conv_id, workspace_id=ws_id, created_by=emp_id, title="HR Q&A")
            u_msg1 = Message(conversation_id=conv_id, role="user", content="What is the leave policy?")
            u_msg2 = Message(conversation_id=conv_id, role="user", content="What is the leave policy?")
            a_msg1 = Message(
                conversation_id=conv_id,
                role="assistant",
                content="You get 20 days leave.",
                latency_ms=1200,
                insufficient_evidence=False,
            )
            a_msg2 = Message(
                conversation_id=conv_id,
                role="assistant",
                content="Not found.",
                latency_ms=800,
                insufficient_evidence=True,
            )
            session.add_all([admin, emp, ws, m1, m2, hr_space, d1, d2, conv, u_msg1, u_msg2, a_msg1, a_msg2])
            await session.flush()

            fb1 = MessageFeedback(
                workspace_id=ws_id,
                conversation_id=conv_id,
                message_id=a_msg1.id,
                user_id=emp_id,
                rating=1,
            )
            fb2 = MessageFeedback(
                workspace_id=ws_id,
                conversation_id=conv_id,
                message_id=a_msg2.id,
                user_id=emp_id,
                rating=-1,
            )
            ue = UsageEvent(
                workspace_id=ws_id,
                user_id=emp_id,
                event_type="question",
                provider="gemini",
                model="gemini-1.5-flash",
                units=500,
                cost_usd=Decimal("0.002500"),
            )
            session.add_all([fb1, fb2, ue])
            await session.commit()

            ctx = WorkspaceContext(workspace=ws, user=admin, role=WorkspaceRole.OWNER.value)
            res = await get_company_analytics(days=14, ctx=ctx, db=session)

            assert res.days == 14
            assert len(res.daily_activity) == 14
            assert res.total_questions_period == 2
            assert res.total_documents_period == 2
            assert res.total_cost_usd_period == pytest.approx(0.0025, rel=1e-3)

            assert res.ai_quality.helpful_count == 1
            assert res.ai_quality.needs_info_count == 1
            assert res.ai_quality.total_feedback == 2
            assert res.ai_quality.helpful_rate_pct == 50.0
            assert res.ai_quality.avg_latency_ms == 1000
            assert res.ai_quality.insufficient_evidence_count == 1

            assert len(res.top_questions) == 1
            assert res.top_questions[0].question == "What is the leave policy?"
            assert res.top_questions[0].count == 2

            assert len(res.top_active_users) == 1
            assert res.top_active_users[0].email == "emp@acme.com"
            assert res.top_active_users[0].questions_count == 2

            space_map = {s.space_name: s.document_count for s in res.space_breakdown}
            assert space_map["HR Policies"] == 1
            assert space_map["General Company Access"] == 1

            assert res.document_status_breakdown == {"READY": 1, "FAILED": 1}
    finally:
        await engine.dispose()

