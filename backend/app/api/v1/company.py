import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from app.adapters.email.smtp import get_email_provider
from app.api.v1.dependencies import WorkspaceContext, get_current_user, require_company_admin
from app.core.config import settings
from app.core.domains import normalize_corporate_domains
from app.core.exceptions import DocMindException, EntityNotFoundException
from app.core.security import generate_secure_token, hash_password, hash_token
from app.db.session import get_db
from app.models.entities import (
    Conversation,
    Document,
    KnowledgeSpace,
    Message,
    MessageFeedback,
    UsageEvent,
    User,
    WorkspaceJoinRequest,
    utc_now,
)
from app.models.enums import (
    DocumentStatus,
    JoinPolicy,
    JoinRequestStatus,
    SpaceVisibility,
    UserStatus,
    WorkspaceRole,
)
from app.repositories.audit import AuditRepository
from app.repositories.conversation import ConversationRepository
from app.repositories.document import DocumentRepository
from app.repositories.usage import UsageRepository
from app.repositories.user import UserRepository
from app.repositories.workspace import WorkspaceRepository
from app.schemas.company import (
    ActiveUserDTO,
    AIQualityDTO,
    BulkInviteRequest,
    BulkInviteResponse,
    BulkInviteResultItem,
    CompanyAnalyticsDTO,
    CompanyJoinRequestDTO,
    CompanyOverviewDTO,
    CompanySettingsDTO,
    ConnectorDTO,
    ConnectorSyncJobDTO,
    CreateConnectorRequest,
    CreateSpaceRequest,
    DailyActivityPointDTO,
    DecideJoinRequestRequest,
    EmployeePortalInfoDTO,
    KnowledgeGapDTO,
    KnowledgeGapResolutionDTO,
    KnowledgeSpaceDTO,
    ProvisionEmployeeResultItem,
    ProvisionEmployeesRequest,
    ProvisionEmployeesResponse,
    ResolveKnowledgeGapRequest,
    SpaceBreakdownDTO,
    TopQuestionDTO,
    UpdateCompanySettingsRequest,
    UpdateConnectorRequest,
    UpdateSpaceRequest,
)
from app.schemas.workspace import WorkspaceMemberDTO
from app.services.quota import QuotaService

router = APIRouter(prefix="/company", tags=["Company & Employee Portal"])


async def _space_doc_counts(db: AsyncSession, workspace_id: uuid.UUID) -> Dict[uuid.UUID, int]:
    rows = (
        await db.execute(
            select(Document.space_id, func.count(Document.id))
            .where(
                Document.workspace_id == workspace_id,
                Document.space_id.is_not(None),
                Document.status != DocumentStatus.DELETED.value,
            )
            .group_by(Document.space_id)
        )
    ).all()
    out: Dict[uuid.UUID, int] = {}
    for sid, cnt in rows:
        if sid is not None:
            out[sid] = cnt
    return out


def _to_space_dto(
    space: KnowledgeSpace,
    member_user_ids: List[uuid.UUID],
    doc_counts: Dict[uuid.UUID, int],
) -> KnowledgeSpaceDTO:
    return KnowledgeSpaceDTO(
        id=space.id,
        workspace_id=space.workspace_id,
        name=space.name,
        slug=space.slug,
        description=space.description,
        visibility=space.visibility,
        allowed_roles=list(space.allowed_roles or []),
        member_user_ids=member_user_ids,
        document_count=doc_counts.get(space.id, 0),
        created_at=space.created_at,
    )


@router.get("/portal-info", response_model=EmployeePortalInfoDTO)
async def get_employee_portal_info(
    current_user: User = Depends(get_current_user),
    x_workspace_id: Optional[str] = Header(None, alias="X-Workspace-ID"),
    db: AsyncSession = Depends(get_db),
):
    """Returns company branding, starter prompts, accessible spaces, or pending approval state."""
    ws_repo = WorkspaceRepository(db)
    workspaces = await ws_repo.get_user_workspaces(current_user.id)

    active_ws, active_role = (None, None)
    if x_workspace_id:
        try:
            target_id = uuid.UUID(x_workspace_id)
            for ws, role in workspaces:
                if ws.id == target_id:
                    active_ws, active_role = ws, role
                    break
        except ValueError:
            pass
    if not active_ws and workspaces:
        active_ws, active_role = workspaces[0]

    if not active_ws:
        pending = await ws_repo.get_pending_join_requests_for_user(current_user.id)
        if pending:
            _, req_ws = pending[0]
            return EmployeePortalInfoDTO(
                workspace_id=None,
                company_name=req_ws.name,
                slug=req_ws.slug,
                workspace_type="COMPANY",
                role="PENDING",
                pending_company_name=req_ws.name,
                pending_company_slug=req_ws.slug,
                logo_url=req_ws.logo_url,
            )
        raise DocMindException(
            status_code=403,
            code="NO_WORKSPACE_FOUND",
            title="No Workspace",
            detail="You do not belong to any workspace yet.",
        )

    role_val = active_role or WorkspaceRole.EMPLOYEE.value
    allowed_ids = await ws_repo.get_accessible_space_ids(active_ws.id, current_user.id, role_val)
    raw_spaces = await ws_repo.list_spaces(active_ws.id)
    doc_counts = await _space_doc_counts(db, active_ws.id)
    visible_spaces = [
        _to_space_dto(sp, member_ids if role_val in (WorkspaceRole.OWNER.value, WorkspaceRole.ADMIN.value) else [], doc_counts)
        for sp, member_ids in raw_spaces
        if allowed_ids is None or sp.id in allowed_ids
    ]

    return EmployeePortalInfoDTO(
        workspace_id=active_ws.id,
        company_name=active_ws.name,
        slug=active_ws.slug,
        workspace_type=active_ws.workspace_type,
        role=role_val,
        starter_prompts=list(active_ws.starter_prompts or []),
        spaces=visible_spaces,
        logo_url=active_ws.logo_url,
    )


@router.get("/overview", response_model=CompanyOverviewDTO)
async def get_company_overview(
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    """Company Admin overview metrics, helpfulness score, and knowledge gaps."""
    ws = ctx.workspace
    ws_repo = WorkspaceRepository(db)
    doc_repo = DocumentRepository(db)
    usage_repo = UsageRepository(db)
    conv_repo = ConversationRepository(db)
    quota_service = QuotaService(doc_repo, usage_repo, ws_repo)

    member_count = await ws_repo.count_workspace_members(ws.id)
    pending_requests = (
        await db.scalar(
            select(func.count(WorkspaceJoinRequest.id)).where(
                WorkspaceJoinRequest.workspace_id == ws.id,
                WorkspaceJoinRequest.status == JoinRequestStatus.PENDING.value,
            )
        )
        or 0
    )

    doc_row = (
        await db.execute(
            select(
                func.count(Document.id),
                func.coalesce(func.sum(case((Document.status == DocumentStatus.READY.value, 1), else_=0)), 0),
                func.coalesce(func.sum(Document.size_bytes), 0),
            ).where(
                Document.workspace_id == ws.id,
                Document.status != DocumentStatus.DELETED.value,
            )
        )
    ).one()
    total_docs = doc_row[0]
    ready_docs = int(doc_row[1] or 0)
    storage_bytes = doc_row[2] or 0

    limits = await quota_service.get_tier_limits(ws.id)
    monthly_questions = await usage_repo.count_monthly_questions(ws.id)

    fb_row = (
        await db.execute(
            select(
                func.count(MessageFeedback.id),
                func.coalesce(func.sum(case((MessageFeedback.rating == 1, 1), else_=0)), 0),
            ).where(MessageFeedback.workspace_id == ws.id)
        )
    ).one()
    total_feedback = fb_row[0]
    helpful_count = int(fb_row[1] or 0)
    helpful_rate_pct = round((helpful_count / total_feedback) * 100.0, 1) if total_feedback > 0 else None

    spaces_count = (
        await db.scalar(select(func.count(KnowledgeSpace.id)).where(KnowledgeSpace.workspace_id == ws.id)) or 0
    )
    gaps_raw = await conv_repo.list_knowledge_gaps(ws.id, limit=8, include_resolved=False)

    return CompanyOverviewDTO(
        workspace_id=ws.id,
        company_name=ws.name,
        slug=ws.slug,
        tier=ws.tier,
        member_count=member_count,
        pending_join_requests=pending_requests,
        total_documents=total_docs,
        ready_documents=ready_docs,
        storage_bytes=storage_bytes,
        monthly_questions=monthly_questions,
        monthly_questions_limit=limits.monthly_questions,
        helpful_rate_pct=helpful_rate_pct,
        total_feedback_count=total_feedback,
        spaces_count=spaces_count,
        recent_gaps=[KnowledgeGapDTO(**g) for g in gaps_raw],
        logo_url=ws.logo_url,
    )


@router.get("/analytics", response_model=CompanyAnalyticsDTO)
async def get_company_analytics(
    days: int = Query(14, ge=7, le=90),
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    """Detailed company analytics: daily activity, AI quality, top questions, spaces, and active members."""
    ws = ctx.workspace
    now = datetime.now(timezone.utc)
    start_day = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)

    # Pre-populate daily buckets so days with 0 activity still appear in charts
    buckets: Dict[str, DailyActivityPointDTO] = {}
    for offset in range(days):
        day_str = (start_day + timedelta(days=offset)).strftime("%Y-%m-%d")
        buckets[day_str] = DailyActivityPointDTO(date=day_str)

    # 1. User questions in period + top questions + top active users
    msg_rows = (
        await db.execute(
            select(Message.content, Message.created_at, User.email)
            .join(Conversation, Message.conversation_id == Conversation.id)
            .outerjoin(User, Conversation.created_by == User.id)
            .where(
                Conversation.workspace_id == ws.id,
                Message.role == "user",
                Message.created_at >= start_day,
            )
            .order_by(Message.created_at.desc())
        )
    ).all()

    total_questions_period = 0
    question_counts: Dict[str, Dict] = {}
    user_counts: Dict[str, int] = {}

    for content, created_at, user_email in msg_rows:
        total_questions_period += 1
        if created_at:
            day_key = created_at.astimezone(timezone.utc).strftime("%Y-%m-%d")
            if day_key in buckets:
                buckets[day_key].questions += 1

        clean_q = " ".join((content or "").split()).strip()
        if clean_q:
            q_key = clean_q[:120].lower()
            entry = question_counts.get(q_key)
            if not entry:
                question_counts[q_key] = {
                    "question": clean_q[:120],
                    "count": 1,
                    "last_asked_at": created_at,
                }
            else:
                entry["count"] += 1

        if user_email:
            user_counts[user_email] = user_counts.get(user_email, 0) + 1

    # 2. Documents uploaded in period + status breakdown + space breakdown
    doc_rows = (
        await db.execute(
            select(Document.status, Document.size_bytes, Document.space_id, Document.created_at)
            .where(
                Document.workspace_id == ws.id,
                Document.status != DocumentStatus.DELETED.value,
            )
        )
    ).all()

    total_documents_period = 0
    status_breakdown: Dict[str, int] = {}
    space_doc_map: Dict[Optional[uuid.UUID], Dict[str, int]] = {}

    for doc_status, size_bytes, space_id, created_at in doc_rows:
        status_breakdown[doc_status] = status_breakdown.get(doc_status, 0) + 1
        sp = space_doc_map.setdefault(space_id, {"count": 0, "bytes": 0})
        sp["count"] += 1
        sp["bytes"] += size_bytes or 0

        if created_at:
            dt_utc = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
            if dt_utc >= start_day:
                total_documents_period += 1
                day_key = dt_utc.astimezone(timezone.utc).strftime("%Y-%m-%d")
                if day_key in buckets:
                    buckets[day_key].documents += 1

    # 3. Usage cost in period
    usage_rows = (
        await db.execute(
            select(UsageEvent.cost_usd, UsageEvent.created_at)
            .where(
                UsageEvent.workspace_id == ws.id,
                UsageEvent.created_at >= start_day,
            )
        )
    ).all()

    total_cost_period = 0.0
    for cost_usd, created_at in usage_rows:
        c_val = float(cost_usd or 0.0)
        total_cost_period += c_val
        if created_at:
            dt_utc = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
            day_key = dt_utc.astimezone(timezone.utc).strftime("%Y-%m-%d")
            if day_key in buckets:
                buckets[day_key].cost_usd = round(buckets[day_key].cost_usd + c_val, 6)

    # 4. AI Quality metrics (feedback + latency + insufficient evidence)
    fb_row = (
        await db.execute(
            select(
                func.count(MessageFeedback.id),
                func.coalesce(func.sum(case((MessageFeedback.rating == 1, 1), else_=0)), 0),
                func.coalesce(func.sum(case((MessageFeedback.rating == -1, 1), else_=0)), 0),
            ).where(MessageFeedback.workspace_id == ws.id)
        )
    ).one()
    total_fb = fb_row[0] or 0
    helpful_cnt = int(fb_row[1] or 0)
    needs_info_cnt = int(fb_row[2] or 0)
    helpful_pct = round((helpful_cnt / total_fb) * 100.0, 1) if total_fb > 0 else None

    asst_row = (
        await db.execute(
            select(
                func.avg(case((Message.latency_ms > 0, Message.latency_ms), else_=None)),
                func.coalesce(func.sum(case((Message.insufficient_evidence.is_(True), 1), else_=0)), 0),
            )
            .join(Conversation, Message.conversation_id == Conversation.id)
            .where(
                Conversation.workspace_id == ws.id,
                Message.role == "assistant",
            )
        )
    ).one()
    avg_latency_ms = round(float(asst_row[0] or 0))
    insufficient_cnt = int(asst_row[1] or 0)

    # 5. Space names lookup
    spaces = (
        await db.execute(select(KnowledgeSpace).where(KnowledgeSpace.workspace_id == ws.id))
    ).scalars().all()
    space_names = {s.id: s.name for s in spaces}

    space_breakdown: List[SpaceBreakdownDTO] = []
    for sid, stats in space_doc_map.items():
        name = space_names.get(sid, "General Company Access") if sid else "General Company Access"
        space_breakdown.append(
            SpaceBreakdownDTO(
                space_name=name,
                document_count=stats["count"],
                storage_bytes=stats["bytes"],
            )
        )
    space_breakdown.sort(key=lambda x: x.document_count, reverse=True)

    top_questions = [
        TopQuestionDTO(**v)
        for v in sorted(question_counts.values(), key=lambda x: x["count"], reverse=True)[:6]
    ]
    top_active_users = [
        ActiveUserDTO(email=email, questions_count=cnt)
        for email, cnt in sorted(user_counts.items(), key=lambda x: x[1], reverse=True)[:5]
    ]

    return CompanyAnalyticsDTO(
        days=days,
        total_questions_period=total_questions_period,
        total_documents_period=total_documents_period,
        total_cost_usd_period=round(total_cost_period, 4),
        daily_activity=list(buckets.values()),
        ai_quality=AIQualityDTO(
            helpful_count=helpful_cnt,
            needs_info_count=needs_info_cnt,
            total_feedback=total_fb,
            helpful_rate_pct=helpful_pct,
            avg_latency_ms=avg_latency_ms,
            insufficient_evidence_count=insufficient_cnt,
        ),
        top_questions=top_questions,
        space_breakdown=space_breakdown,
        top_active_users=top_active_users,
        document_status_breakdown=status_breakdown,
    )


@router.get("/settings", response_model=CompanySettingsDTO)
async def get_company_settings(
    ctx: WorkspaceContext = Depends(require_company_admin),
):
    ws = ctx.workspace
    return CompanySettingsDTO(
        workspace_id=ws.id,
        name=ws.name,
        slug=ws.slug,
        tier=ws.tier,
        workspace_type=ws.workspace_type,
        allowed_domains=list(ws.allowed_domains or []),
        join_policy=ws.join_policy,
        default_join_role=ws.default_join_role,
        starter_prompts=list(ws.starter_prompts or []),
        logo_url=ws.logo_url,
    )


@router.patch("/settings", response_model=CompanySettingsDTO)
async def update_company_settings(
    req: UpdateCompanySettingsRequest,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    ws = ctx.workspace
    ws_repo = WorkspaceRepository(db)
    audit_repo = AuditRepository(db)

    if req.name is not None and req.name.strip():
        ws.name = req.name.strip()

    if req.logo_url is not None:
        trimmed = req.logo_url.strip()
        ws.logo_url = trimmed if trimmed else None

    if req.allowed_domains is not None:
        try:
            normalized = normalize_corporate_domains(req.allowed_domains)
        except ValueError as exc:
            raise DocMindException(status_code=400, code="INVALID_CORPORATE_DOMAIN", title="Invalid Domain", detail=str(exc))

        conflicts = await ws_repo.find_domain_conflicts(normalized, exclude_ws_id=ws.id)
        if conflicts:
            raise DocMindException(
                status_code=409,
                code="DOMAIN_ALREADY_CLAIMED",
                title="Domain Already Claimed",
                detail=f"Domain(s) {', '.join(conflicts)} are already verified by another company.",
            )
        ws.allowed_domains = normalized

    if req.join_policy is not None:
        pol = req.join_policy.upper().strip()
        if pol not in (JoinPolicy.INVITE_ONLY.value, JoinPolicy.DOMAIN_APPROVAL.value, JoinPolicy.DOMAIN_AUTO_JOIN.value):
            raise DocMindException(status_code=400, code="INVALID_JOIN_POLICY", title="Bad Request", detail="Invalid join policy.")
        ws.join_policy = pol

    if req.default_join_role is not None:
        r = req.default_join_role.upper().strip()
        if r not in (WorkspaceRole.EMPLOYEE.value, WorkspaceRole.MEMBER.value, WorkspaceRole.VIEWER.value):
            raise DocMindException(status_code=400, code="INVALID_ROLE", title="Bad Request", detail="Default join role must be EMPLOYEE, MEMBER, or VIEWER.")
        ws.default_join_role = r

    if req.starter_prompts is not None:
        ws.starter_prompts = [p.strip() for p in req.starter_prompts if p and p.strip()][:8]

    ws.updated_at = utc_now()
    await db.flush()

    await audit_repo.record_event(
        workspace_id=ws.id,
        actor_user_id=ctx.user.id,
        action="COMPANY_SETTINGS_UPDATED",
        target_type="workspace",
        target_id=ws.id,
        metadata={
            "allowed_domains": ws.allowed_domains,
            "join_policy": ws.join_policy,
            "default_join_role": ws.default_join_role,
        },
    )

    return CompanySettingsDTO(
        workspace_id=ws.id,
        name=ws.name,
        slug=ws.slug,
        tier=ws.tier,
        workspace_type=ws.workspace_type,
        allowed_domains=list(ws.allowed_domains or []),
        join_policy=ws.join_policy,
        default_join_role=ws.default_join_role,
        starter_prompts=list(ws.starter_prompts or []),
        logo_url=ws.logo_url,
    )


@router.get("/join-requests", response_model=List[CompanyJoinRequestDTO])
async def list_company_join_requests(
    status_filter: Optional[str] = Query(None, alias="status"),
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    ws_repo = WorkspaceRepository(db)
    rows = await ws_repo.list_join_requests(ctx.workspace.id, status_filter=status_filter)
    return [
        CompanyJoinRequestDTO(
            id=r.id,
            workspace_id=r.workspace_id,
            user_id=r.user_id,
            email=r.email,
            department_note=r.department_note,
            status=r.status,
            assigned_role=r.assigned_role,
            created_at=r.created_at,
            reviewed_at=r.reviewed_at,
        )
        for r in rows
    ]


@router.post("/join-requests/{request_id}/decision", response_model=CompanyJoinRequestDTO)
async def decide_join_request(
    request_id: uuid.UUID,
    req: DecideJoinRequestRequest,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    ws_repo = WorkspaceRepository(db)
    audit_repo = AuditRepository(db)
    join_req = await ws_repo.get_join_request(ctx.workspace.id, request_id)
    if not join_req:
        raise EntityNotFoundException("JoinRequest", request_id)

    decision = req.decision.upper().strip()
    if decision not in ("APPROVE", "REJECT"):
        raise DocMindException(status_code=400, code="INVALID_DECISION", title="Bad Request", detail="Decision must be APPROVE or REJECT.")

    if decision == "APPROVE":
        target_role = req.role.upper().strip()
        if target_role not in (
            WorkspaceRole.ADMIN.value,
            WorkspaceRole.MEMBER.value,
            WorkspaceRole.EMPLOYEE.value,
            WorkspaceRole.VIEWER.value,
        ):
            raise DocMindException(status_code=400, code="INVALID_ROLE", title="Bad Request", detail="Invalid role specified.")

        existing_mem = await ws_repo.get_user_membership(ctx.workspace.id, join_req.user_id)
        if not existing_mem:
            quota_svc = QuotaService(DocumentRepository(db), UsageRepository(db), ws_repo)
            await quota_svc.check_member_invite_quota(ctx.workspace.id)
            await ws_repo.add_member(ctx.workspace.id, join_req.user_id, target_role)

        if req.space_ids:
            for sid in req.space_ids:
                space = await ws_repo.get_space(ctx.workspace.id, sid)
                if space:
                    spaces_with_members = await ws_repo.list_spaces(ctx.workspace.id)
                    existing_uids = next((m for s, m in spaces_with_members if s.id == sid), [])
                    if join_req.user_id not in existing_uids:
                        await ws_repo.set_space_members(sid, [*existing_uids, join_req.user_id])

        join_req.status = JoinRequestStatus.APPROVED.value
        join_req.assigned_role = target_role
    else:
        join_req.status = JoinRequestStatus.REJECTED.value

    join_req.reviewed_by = ctx.user.id
    join_req.reviewed_at = utc_now()
    await db.flush()

    await audit_repo.record_event(
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        action=f"JOIN_REQUEST_{join_req.status}",
        target_type="user",
        target_id=join_req.user_id,
        metadata={"email": join_req.email, "role": join_req.assigned_role},
    )

    return CompanyJoinRequestDTO(
        id=join_req.id,
        workspace_id=join_req.workspace_id,
        user_id=join_req.user_id,
        email=join_req.email,
        department_note=join_req.department_note,
        status=join_req.status,
        assigned_role=join_req.assigned_role,
        created_at=join_req.created_at,
        reviewed_at=join_req.reviewed_at,
    )


@router.post("/invites/bulk", response_model=BulkInviteResponse)
async def bulk_invite_employees(
    req: BulkInviteRequest,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    target_role = req.role.upper().strip()
    if target_role not in (
        WorkspaceRole.ADMIN.value,
        WorkspaceRole.MEMBER.value,
        WorkspaceRole.EMPLOYEE.value,
        WorkspaceRole.VIEWER.value,
    ):
        raise DocMindException(status_code=400, code="INVALID_ROLE", title="Bad Request", detail="Invalid role specified.")

    ws_repo = WorkspaceRepository(db)
    user_repo = UserRepository(db)
    audit_repo = AuditRepository(db)
    quota_svc = QuotaService(DocumentRepository(db), UsageRepository(db), ws_repo)
    email_provider = get_email_provider()

    unique_emails = list(dict.fromkeys(e.strip().lower() for e in req.emails if e and e.strip()))[:50]
    results: List[BulkInviteResultItem] = []
    invited_count = 0
    added_count = 0
    skipped_count = 0

    for addr in unique_emails:
        target_user = await user_repo.get_by_email(addr)
        if target_user:
            if await ws_repo.get_user_membership(ctx.workspace.id, target_user.id):
                results.append(BulkInviteResultItem(email=addr, status="SKIPPED", detail="Already a member."))
                skipped_count += 1
                continue
            await quota_svc.check_member_invite_quota(ctx.workspace.id)
            await ws_repo.add_member(ctx.workspace.id, target_user.id, target_role)
            added_count += 1
            results.append(BulkInviteResultItem(email=addr, status="ACTIVE", detail=f"Added directly as {target_role}."))
            invite_link = f"{settings.PUBLIC_APP_URL}/{ctx.workspace.slug}/?email={addr}"
        else:
            await quota_svc.check_member_invite_quota(ctx.workspace.id)
            raw_tok = generate_secure_token(24)
            await ws_repo.create_invitation(
                workspace_id=ctx.workspace.id,
                email=addr,
                role=target_role,
                invited_by=ctx.user.id,
                token_hash=hash_token(raw_tok),
                expires_days=7,
            )
            invited_count += 1
            results.append(BulkInviteResultItem(email=addr, status="INVITED", detail=f"Invitation created as {target_role}."))
            invite_link = f"{settings.PUBLIC_APP_URL}/{ctx.workspace.slug}/?email={addr}&invite_token={raw_tok}"

        try:
            await email_provider.send_member_invite_email(
                to_email=addr,
                inviter_email=ctx.user.email,
                workspace_name=ctx.workspace.name,
                invite_link=invite_link,
            )
        except Exception:
            pass

    await audit_repo.record_event(
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        action="BULK_EMPLOYEES_INVITED",
        target_type="workspace",
        target_id=ctx.workspace.id,
        metadata={"invited": invited_count, "added": added_count, "skipped": skipped_count, "role": target_role},
    )

    return BulkInviteResponse(
        results=results,
        invited_count=invited_count,
        added_count=added_count,
        skipped_count=skipped_count,
    )


@router.post("/employees/provision", response_model=ProvisionEmployeesResponse)
async def provision_company_employees(
    req: ProvisionEmployeesRequest,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    """Creates verified employee accounts with an admin-defined password and emails credentials."""
    target_role = req.role.upper().strip()
    if target_role not in (
        WorkspaceRole.ADMIN.value,
        WorkspaceRole.MEMBER.value,
        WorkspaceRole.EMPLOYEE.value,
        WorkspaceRole.VIEWER.value,
    ):
        raise DocMindException(status_code=400, code="INVALID_ROLE", title="Bad Request", detail="Invalid role specified.")

    if not req.password or not req.password.strip():
        raise DocMindException(
            status_code=400,
            code="INVALID_PASSWORD",
            title="Bad Request",
            detail="A non-empty password of at least 8 characters is required.",
        )

    unique_emails = list(dict.fromkeys(e.strip().lower() for e in req.emails if e and e.strip()))[:50]
    if not unique_emails:
        raise DocMindException(
            status_code=400,
            code="EMPTY_EMAIL_LIST",
            title="Bad Request",
            detail="Enter at least one valid employee email address.",
        )

    ws_repo = WorkspaceRepository(db)
    user_repo = UserRepository(db)
    audit_repo = AuditRepository(db)
    quota_svc = QuotaService(DocumentRepository(db), UsageRepository(db), ws_repo)
    email_provider = get_email_provider()

    password_hash = hash_password(req.password)
    portal_link = f"{settings.PUBLIC_APP_URL}/{ctx.workspace.slug}/"
    role_labels = {
        WorkspaceRole.EMPLOYEE.value: "Employee",
        WorkspaceRole.ADMIN.value: "Company Admin",
        WorkspaceRole.MEMBER.value: "Member",
        WorkspaceRole.VIEWER.value: "Viewer",
    }
    role_label = role_labels.get(target_role, target_role.title())

    smtp_live = getattr(email_provider, "enabled", True)

    async def _send_credentials(to_email: str, role_txt: str) -> bool:
        try:
            ok = await email_provider.send_employee_credentials_email(
                to_email=to_email,
                company_name=ctx.workspace.name,
                portal_link=portal_link,
                password=req.password,
                admin_email=ctx.user.email,
                role_label=role_txt,
            )
            return bool(ok and smtp_live)
        except Exception:
            return False

    async def _send_portal_notice(to_email: str) -> bool:
        try:
            ok = await email_provider.send_member_invite_email(
                to_email=to_email,
                inviter_email=ctx.user.email,
                workspace_name=ctx.workspace.name,
                invite_link=portal_link,
            )
            return bool(ok and smtp_live)
        except Exception:
            return False

    results: List[ProvisionEmployeeResultItem] = []
    created_count = 0
    added_count = 0
    updated_count = 0
    skipped_count = 0
    emails_sent_count = 0

    for addr in unique_emails:
        target_user = await user_repo.get_by_email(addr)

        if target_user and target_user.status == UserStatus.DELETED.value:
            skipped_count += 1
            results.append(
                ProvisionEmployeeResultItem(
                    email=addr,
                    status="skipped",
                    email_sent=False,
                    detail="This email belongs to a deactivated account and cannot be provisioned automatically.",
                )
            )
            continue

        if target_user is None:
            await quota_svc.check_member_invite_quota(ctx.workspace.id)
            target_user = await user_repo.create_user(addr, password_hash)
            await user_repo.mark_verified(target_user.id)
            await ws_repo.add_member(ctx.workspace.id, target_user.id, target_role)
            created_count += 1

            sent = await _send_credentials(addr, role_label)
            if sent:
                emails_sent_count += 1

            results.append(
                ProvisionEmployeeResultItem(
                    email=addr,
                    status="created",
                    email_sent=sent,
                    detail=f"Account created ({role_label}) and credentials {'emailed' if sent else 'generated'}.",
                )
            )
            continue

        existing_mem = await ws_repo.get_user_membership(ctx.workspace.id, target_user.id)
        user_workspaces = await ws_repo.get_user_workspaces(target_user.id)
        has_other_workspaces = any(ws.id != ctx.workspace.id for ws, _ in user_workspaces)

        if existing_mem:
            can_update_password = (
                req.reset_existing_password
                and not has_other_workspaces
                and existing_mem.role != WorkspaceRole.OWNER.value
                and not target_user.is_superadmin
            )
            if can_update_password:
                await user_repo.update_password(target_user.id, password_hash)
                if not target_user.verified_at or target_user.status != UserStatus.ACTIVE.value:
                    await user_repo.mark_verified(target_user.id)
                updated_count += 1
                sent = await _send_credentials(addr, role_labels.get(existing_mem.role, existing_mem.role.title()))
                if sent:
                    emails_sent_count += 1
                results.append(
                    ProvisionEmployeeResultItem(
                        email=addr,
                        status="password_updated",
                        email_sent=sent,
                        detail=f"Password updated and portal credentials {'emailed' if sent else 'generated'}.",
                    )
                )
            else:
                skipped_count += 1
                reason = (
                    "User belongs to other workspaces; password was kept unchanged for security."
                    if (req.reset_existing_password and has_other_workspaces)
                    else "Already a member (existing password retained)."
                )
                results.append(
                    ProvisionEmployeeResultItem(
                        email=addr,
                        status="already_member",
                        email_sent=False,
                        detail=reason,
                    )
                )
            continue

        # Existing user is not yet a member of this company workspace
        await quota_svc.check_member_invite_quota(ctx.workspace.id)
        await ws_repo.add_member(ctx.workspace.id, target_user.id, target_role)

        # Only set password when the account has no other active workspaces (e.g. dormant unverified user)
        if not user_workspaces and not target_user.is_superadmin:
            await user_repo.update_password(target_user.id, password_hash)
            await user_repo.mark_verified(target_user.id)
            sent = await _send_credentials(addr, role_label)
            if sent:
                emails_sent_count += 1
            created_count += 1
            results.append(
                ProvisionEmployeeResultItem(
                    email=addr,
                    status="created",
                    email_sent=sent,
                    detail=f"Account activated ({role_label}) and credentials {'emailed' if sent else 'generated'}.",
                )
            )
        else:
            added_count += 1
            sent = await _send_portal_notice(addr)
            if sent:
                emails_sent_count += 1
            results.append(
                ProvisionEmployeeResultItem(
                    email=addr,
                    status="added",
                    email_sent=sent,
                    detail=f"Added to {ctx.workspace.name} as {role_label} (signs in with existing DocMind password).",
                )
            )

    await audit_repo.record_event(
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        action="EMPLOYEES_PROVISIONED",
        target_type="workspace",
        target_id=ctx.workspace.id,
        metadata={
            "created": created_count,
            "added": added_count,
            "updated": updated_count,
            "skipped": skipped_count,
            "emails_sent": emails_sent_count,
            "role": target_role,
        },
    )

    return ProvisionEmployeesResponse(
        results=results,
        created_count=created_count,
        added_count=added_count,
        updated_count=updated_count,
        skipped_count=skipped_count,
        emails_sent_count=emails_sent_count,
    )


@router.get("/spaces", response_model=List[KnowledgeSpaceDTO])
async def list_company_spaces(
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    ws_repo = WorkspaceRepository(db)
    spaces = await ws_repo.list_spaces(ctx.workspace.id)
    doc_counts = await _space_doc_counts(db, ctx.workspace.id)
    return [_to_space_dto(sp, member_ids, doc_counts) for sp, member_ids in spaces]


@router.post("/spaces", response_model=KnowledgeSpaceDTO, status_code=status.HTTP_201_CREATED)
async def create_company_space(
    req: CreateSpaceRequest,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    ws_repo = WorkspaceRepository(db)
    audit_repo = AuditRepository(db)

    vis = req.visibility.upper().strip()
    if vis not in (SpaceVisibility.ALL_MEMBERS.value, SpaceVisibility.RESTRICTED.value):
        raise DocMindException(status_code=400, code="INVALID_VISIBILITY", title="Bad Request", detail="Visibility must be ALL_MEMBERS or RESTRICTED.")

    base_slug = re.sub(r"[^a-z0-9]+", "-", req.name.lower().strip()).strip("-") or f"space-{uuid.uuid4().hex[:6]}"
    existing_spaces = await ws_repo.list_spaces(ctx.workspace.id)
    existing_slugs = {s.slug for s, _ in existing_spaces}
    slug = base_slug if base_slug not in existing_slugs else f"{base_slug}-{uuid.uuid4().hex[:4]}"

    allowed_roles = [r.upper().strip() for r in (req.allowed_roles or ["OWNER", "ADMIN"])]
    space = KnowledgeSpace(
        workspace_id=ctx.workspace.id,
        name=req.name.strip(),
        slug=slug,
        description=req.description.strip() if req.description else None,
        visibility=vis,
        allowed_roles=allowed_roles,
        created_by=ctx.user.id,
    )
    db.add(space)
    await db.flush()

    member_ids = list(req.member_user_ids or [])
    if member_ids:
        await ws_repo.set_space_members(space.id, member_ids)

    await audit_repo.record_event(
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        action="KNOWLEDGE_SPACE_CREATED",
        target_type="space",
        target_id=space.id,
        metadata={"name": space.name, "visibility": space.visibility},
    )

    return _to_space_dto(space, member_ids, {})


@router.patch("/spaces/{space_id}", response_model=KnowledgeSpaceDTO)
async def update_company_space(
    space_id: uuid.UUID,
    req: UpdateSpaceRequest,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    ws_repo = WorkspaceRepository(db)
    space = await ws_repo.get_space(ctx.workspace.id, space_id)
    if not space:
        raise EntityNotFoundException("KnowledgeSpace", space_id)

    if req.name is not None:
        space.name = req.name.strip()
    if req.description is not None:
        space.description = req.description.strip() or None
    if req.visibility is not None:
        vis = req.visibility.upper().strip()
        if vis not in (SpaceVisibility.ALL_MEMBERS.value, SpaceVisibility.RESTRICTED.value):
            raise DocMindException(status_code=400, code="INVALID_VISIBILITY", title="Bad Request", detail="Visibility must be ALL_MEMBERS or RESTRICTED.")
        space.visibility = vis
    if req.allowed_roles is not None:
        space.allowed_roles = [r.upper().strip() for r in req.allowed_roles]
    space.updated_at = utc_now()
    await db.flush()

    if req.member_user_ids is not None:
        await ws_repo.set_space_members(space.id, req.member_user_ids)

    spaces = await ws_repo.list_spaces(ctx.workspace.id)
    member_ids = next((m for s, m in spaces if s.id == space.id), [])
    doc_counts = await _space_doc_counts(db, ctx.workspace.id)
    return _to_space_dto(space, member_ids, doc_counts)


@router.delete("/spaces/{space_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_company_space(
    space_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    ws_repo = WorkspaceRepository(db)
    space = await ws_repo.get_space(ctx.workspace.id, space_id)
    if not space:
        raise EntityNotFoundException("KnowledgeSpace", space_id)
    await db.delete(space)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/knowledge-gaps", response_model=List[KnowledgeGapDTO])
async def list_company_knowledge_gaps(
    limit: int = Query(50, ge=1, le=100),
    include_resolved: bool = Query(True),
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    conv_repo = ConversationRepository(db)
    gaps = await conv_repo.list_knowledge_gaps(ctx.workspace.id, limit=limit, include_resolved=include_resolved)
    return [KnowledgeGapDTO(**g) for g in gaps]


@router.post("/knowledge-gaps/{message_id}/resolve", response_model=KnowledgeGapResolutionDTO)
async def resolve_company_knowledge_gap(
    message_id: uuid.UUID,
    req: ResolveKnowledgeGapRequest,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    conv_repo = ConversationRepository(db)
    audit_repo = AuditRepository(db)

    updated = await conv_repo.set_knowledge_gap_resolution(
        workspace_id=ctx.workspace.id,
        message_id=message_id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        resolved=req.resolved,
        resolution_note=req.resolution_note,
    )
    if not updated:
        raise EntityNotFoundException("KnowledgeGapMessage", message_id)

    await audit_repo.record_event(
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        action="KNOWLEDGE_GAP_RESOLVED" if req.resolved else "KNOWLEDGE_GAP_REOPENED",
        target_type="message",
        target_id=message_id,
        metadata={"note": updated["resolution_note"] or ""},
    )
    return KnowledgeGapResolutionDTO(**updated)


def _to_connector_dto(conn, creds_hint: str) -> ConnectorDTO:
    cfg = dict(conn.settings or {})
    return ConnectorDTO(
        id=conn.id,
        workspace_id=conn.workspace_id,
        connector_type=conn.connector_type,
        display_name=conn.display_name,
        bucket=cfg.get("bucket", ""),
        prefix=cfg.get("prefix", ""),
        region=cfg.get("region", "us-east-1"),
        endpoint_url=cfg.get("endpoint_url"),
        space_id=uuid.UUID(cfg["space_id"]) if cfg.get("space_id") else None,
        auto_sync=bool(cfg.get("auto_sync", True)),
        sync_interval_minutes=int(cfg.get("sync_interval_minutes") or 60),
        credential_hint=creds_hint,
        sync_status=conn.sync_status,
        last_synced_at=conn.last_synced_at,
        last_error=conn.last_error,
        files_synced_total=conn.files_synced_total,
        created_at=conn.created_at,
    )


@router.get("/connectors", response_model=List[ConnectorDTO])
async def list_company_connectors(
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    from app.services.connectors import S3ConnectorService, decrypt_credentials, mask_credential

    svc = S3ConnectorService(db)
    conns = await svc.list_connectors(ctx.workspace.id)
    out: List[ConnectorDTO] = []
    for c in conns:
        hint = "••••"
        try:
            creds = decrypt_credentials(c.credentials_encrypted)
            hint = mask_credential(creds.get("access_key_id") or creds.get("role_arn"))
        except Exception:
            pass
        out.append(_to_connector_dto(c, hint))
    return out


@router.post("/connectors", response_model=ConnectorDTO, status_code=status.HTTP_201_CREATED)
async def create_company_connector(
    req: CreateConnectorRequest,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    from app.models.enums import ConnectorType
    from app.services.connectors import S3ConnectorService, mask_credential

    ctype = req.connector_type.strip().upper()
    if ctype not in (ConnectorType.S3.value, ConnectorType.R2.value):
        raise DocMindException(status_code=400, code="INVALID_CONNECTOR_TYPE", title="Bad Request", detail="Connector type must be S3 or R2.")

    if not req.role_arn and not (req.access_key_id and req.secret_access_key):
        raise DocMindException(
            status_code=400,
            code="MISSING_CREDENTIALS",
            title="Bad Request",
            detail="Provide either an IAM Role ARN or Access Key ID + Secret Access Key.",
        )

    cfg = {
        "bucket": req.bucket.strip(),
        "prefix": (req.prefix or "").strip(),
        "region": (req.region or ("auto" if ctype == "R2" else "us-east-1")).strip(),
        "endpoint_url": (req.endpoint_url or "").strip() or None,
        "space_id": str(req.space_id) if req.space_id else None,
        "auto_sync": req.auto_sync,
        "sync_interval_minutes": req.sync_interval_minutes,
    }
    creds = {
        "access_key_id": (req.access_key_id or "").strip(),
        "secret_access_key": (req.secret_access_key or "").strip(),
        "role_arn": (req.role_arn or "").strip(),
    }

    svc = S3ConnectorService(db)
    conn = await svc.create_connector(
        workspace_id=ctx.workspace.id,
        user_id=ctx.user.id,
        connector_type=ctype,
        display_name=req.display_name,
        cfg=cfg,
        creds=creds,
    )
    hint = mask_credential(creds.get("access_key_id") or creds.get("role_arn"))
    return _to_connector_dto(conn, hint)


@router.post("/connectors/{connector_id}/sync", response_model=ConnectorSyncJobDTO)
async def sync_company_connector(
    connector_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    from app.services.connectors import S3ConnectorService

    svc = S3ConnectorService(db)
    job = await svc.sync_connector(ctx.workspace.id, connector_id, ctx.user.id)
    return ConnectorSyncJobDTO(
        id=job.id,
        connector_id=job.connector_id,
        status=job.status,
        files_discovered=job.files_discovered,
        files_synced=job.files_synced,
        files_skipped=job.files_skipped,
        files_failed=job.files_failed,
        error_log=list(job.error_log or []),
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


@router.get("/connectors/{connector_id}/jobs", response_model=List[ConnectorSyncJobDTO])
async def list_connector_sync_jobs(
    connector_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    from app.services.connectors import S3ConnectorService

    svc = S3ConnectorService(db)
    jobs = await svc.list_sync_jobs(ctx.workspace.id, connector_id)
    return [
        ConnectorSyncJobDTO(
            id=j.id,
            connector_id=j.connector_id,
            status=j.status,
            files_discovered=j.files_discovered,
            files_synced=j.files_synced,
            files_skipped=j.files_skipped,
            files_failed=j.files_failed,
            error_log=list(j.error_log or []),
            started_at=j.started_at,
            finished_at=j.finished_at,
        )
        for j in jobs
    ]


@router.patch("/connectors/{connector_id}", response_model=ConnectorDTO)
async def update_company_connector(
    connector_id: uuid.UUID,
    req: UpdateConnectorRequest,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    from app.models.enums import ConnectorSyncStatus
    from app.services.connectors import S3ConnectorService, decrypt_credentials, mask_credential

    svc = S3ConnectorService(db)
    conn = await svc.get_connector(ctx.workspace.id, connector_id)
    cfg = dict(conn.settings or {})
    if req.display_name is not None:
        conn.display_name = req.display_name.strip()
    if req.auto_sync is not None:
        cfg["auto_sync"] = req.auto_sync
    if req.sync_interval_minutes is not None:
        cfg["sync_interval_minutes"] = req.sync_interval_minutes
    if req.disabled is not None:
        conn.sync_status = ConnectorSyncStatus.DISABLED.value if req.disabled else ConnectorSyncStatus.IDLE.value
    conn.settings = cfg
    await db.flush()

    hint = "••••"
    try:
        creds = decrypt_credentials(conn.credentials_encrypted)
        hint = mask_credential(creds.get("access_key_id") or creds.get("role_arn"))
    except Exception:
        pass
    return _to_connector_dto(conn, hint)


@router.delete("/connectors/{connector_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_company_connector(
    connector_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_company_admin),
    db: AsyncSession = Depends(get_db),
):
    from app.services.connectors import S3ConnectorService

    svc = S3ConnectorService(db)
    await svc.delete_connector(ctx.workspace.id, ctx.user.id, connector_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
