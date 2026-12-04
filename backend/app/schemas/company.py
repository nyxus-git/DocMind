import uuid
from datetime import datetime
from typing import Dict, List, Optional
from pydantic import BaseModel, EmailStr, Field


class KnowledgeSpaceDTO(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    slug: str
    description: Optional[str] = None
    visibility: str = "ALL_MEMBERS"
    allowed_roles: List[str] = Field(default_factory=list)
    member_user_ids: List[uuid.UUID] = Field(default_factory=list)
    document_count: int = 0
    created_at: datetime


class CreateSpaceRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    description: Optional[str] = Field(default=None, max_length=500)
    visibility: str = Field(default="ALL_MEMBERS", description="ALL_MEMBERS | RESTRICTED")
    allowed_roles: List[str] = Field(default_factory=lambda: ["OWNER", "ADMIN"])
    member_user_ids: List[uuid.UUID] = Field(default_factory=list)


class UpdateSpaceRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    description: Optional[str] = Field(default=None, max_length=500)
    visibility: Optional[str] = None
    allowed_roles: Optional[List[str]] = None
    member_user_ids: Optional[List[uuid.UUID]] = None


class CompanyJoinRequestDTO(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    department_note: Optional[str] = None
    status: str
    assigned_role: str
    created_at: datetime
    reviewed_at: Optional[datetime] = None


class DecideJoinRequestRequest(BaseModel):
    decision: str = Field(description="APPROVE | REJECT")
    role: str = Field(default="EMPLOYEE", description="ADMIN | MEMBER | EMPLOYEE | VIEWER")
    space_ids: Optional[List[uuid.UUID]] = None


class CompanySettingsDTO(BaseModel):
    workspace_id: uuid.UUID
    name: str
    slug: str
    tier: str
    workspace_type: str
    allowed_domains: List[str] = Field(default_factory=list)
    join_policy: str
    default_join_role: str
    starter_prompts: List[str] = Field(default_factory=list)
    logo_url: Optional[str] = None


class UpdateCompanySettingsRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=128)
    allowed_domains: Optional[List[str]] = None
    join_policy: Optional[str] = Field(default=None, description="INVITE_ONLY | DOMAIN_APPROVAL | DOMAIN_AUTO_JOIN")
    default_join_role: Optional[str] = Field(default=None, description="EMPLOYEE | MEMBER | VIEWER")
    starter_prompts: Optional[List[str]] = None
    logo_url: Optional[str] = None


class BulkInviteRequest(BaseModel):
    emails: List[EmailStr]
    role: str = Field(default="EMPLOYEE")


class BulkInviteResultItem(BaseModel):
    email: str
    status: str
    detail: str


class BulkInviteResponse(BaseModel):
    results: List[BulkInviteResultItem]
    invited_count: int
    added_count: int
    skipped_count: int


class ProvisionEmployeesRequest(BaseModel):
    emails: List[EmailStr]
    password: str = Field(min_length=8, max_length=128)
    role: str = Field(default="EMPLOYEE")
    reset_existing_password: bool = Field(default=False)


class ProvisionEmployeeResultItem(BaseModel):
    email: str
    status: str  # created, added, password_updated, already_member, skipped
    email_sent: bool = False
    detail: str


class ProvisionEmployeesResponse(BaseModel):
    results: List[ProvisionEmployeeResultItem]
    created_count: int
    added_count: int
    updated_count: int = 0
    skipped_count: int
    emails_sent_count: int


class KnowledgeGapDTO(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID
    conversation_id: uuid.UUID
    question: str
    answer_excerpt: str
    reason: str
    comment: Optional[str] = None
    user_email: str
    created_at: datetime
    resolved: bool = False
    resolved_at: Optional[datetime] = None
    resolved_by_email: Optional[str] = None
    resolution_note: Optional[str] = None


class ResolveKnowledgeGapRequest(BaseModel):
    resolved: bool = Field(default=True)
    resolution_note: Optional[str] = Field(default=None, max_length=500)


class KnowledgeGapResolutionDTO(BaseModel):
    message_id: uuid.UUID
    resolved: bool
    resolved_at: Optional[datetime] = None
    resolved_by_email: Optional[str] = None
    resolution_note: Optional[str] = None


class CompanyOverviewDTO(BaseModel):
    workspace_id: uuid.UUID
    company_name: str
    slug: str
    tier: str
    member_count: int
    pending_join_requests: int
    total_documents: int
    ready_documents: int
    storage_bytes: int
    monthly_questions: int
    monthly_questions_limit: int
    helpful_rate_pct: Optional[float] = None
    total_feedback_count: int = 0
    spaces_count: int = 0
    recent_gaps: List[KnowledgeGapDTO] = Field(default_factory=list)
    logo_url: Optional[str] = None


class EmployeePortalInfoDTO(BaseModel):
    workspace_id: Optional[uuid.UUID] = None
    company_name: str
    slug: Optional[str] = None
    workspace_type: str = "COMPANY"
    role: str
    starter_prompts: List[str] = Field(default_factory=list)
    spaces: List[KnowledgeSpaceDTO] = Field(default_factory=list)
    pending_company_name: Optional[str] = None
    pending_company_slug: Optional[str] = None
    logo_url: Optional[str] = None


class DailyActivityPointDTO(BaseModel):
    date: str
    questions: int = 0
    documents: int = 0
    cost_usd: float = 0.0


class TopQuestionDTO(BaseModel):
    question: str
    count: int
    last_asked_at: Optional[datetime] = None


class SpaceBreakdownDTO(BaseModel):
    space_name: str
    document_count: int
    storage_bytes: int


class ActiveUserDTO(BaseModel):
    email: str
    questions_count: int


class AIQualityDTO(BaseModel):
    helpful_count: int = 0
    needs_info_count: int = 0
    total_feedback: int = 0
    helpful_rate_pct: Optional[float] = None
    avg_latency_ms: int = 0
    insufficient_evidence_count: int = 0


class CompanyAnalyticsDTO(BaseModel):
    days: int = 14
    total_questions_period: int = 0
    total_documents_period: int = 0
    total_cost_usd_period: float = 0.0
    daily_activity: List[DailyActivityPointDTO] = Field(default_factory=list)
    ai_quality: AIQualityDTO = Field(default_factory=AIQualityDTO)
    top_questions: List[TopQuestionDTO] = Field(default_factory=list)
    space_breakdown: List[SpaceBreakdownDTO] = Field(default_factory=list)
    top_active_users: List[ActiveUserDTO] = Field(default_factory=list)
    document_status_breakdown: Dict[str, int] = Field(default_factory=dict)


class CreateConnectorRequest(BaseModel):
    connector_type: str = Field(description="S3 or R2")
    display_name: str = Field(min_length=2, max_length=120)
    bucket: str = Field(min_length=2, max_length=255)
    prefix: Optional[str] = Field(default="", max_length=255)
    region: Optional[str] = Field(default="us-east-1", max_length=64)
    endpoint_url: Optional[str] = Field(default=None, max_length=512)
    space_id: Optional[uuid.UUID] = None
    auto_sync: bool = True
    sync_interval_minutes: int = Field(default=60, ge=5, le=10080)
    access_key_id: Optional[str] = Field(default=None, max_length=255)
    secret_access_key: Optional[str] = Field(default=None, max_length=255)
    role_arn: Optional[str] = Field(default=None, max_length=512)


class UpdateConnectorRequest(BaseModel):
    display_name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    auto_sync: Optional[bool] = None
    sync_interval_minutes: Optional[int] = Field(default=None, ge=5, le=10080)
    disabled: Optional[bool] = None


class ConnectorDTO(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    connector_type: str
    display_name: str
    bucket: str
    prefix: str = ""
    region: str = "us-east-1"
    endpoint_url: Optional[str] = None
    space_id: Optional[uuid.UUID] = None
    auto_sync: bool = True
    sync_interval_minutes: int = 60
    credential_hint: str = "••••"
    sync_status: str
    last_synced_at: Optional[datetime] = None
    last_error: Optional[str] = None
    files_synced_total: int = 0
    created_at: datetime


class ConnectorSyncJobDTO(BaseModel):
    id: uuid.UUID
    connector_id: uuid.UUID
    status: str
    files_discovered: int = 0
    files_synced: int = 0
    files_skipped: int = 0
    files_failed: int = 0
    error_log: List[Dict[str, str]] = Field(default_factory=list)
    started_at: datetime
    finished_at: Optional[datetime] = None


