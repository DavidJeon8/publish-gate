from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, computed_field


class Platform(str, Enum):
    INSTAGRAM = "instagram"
    THREADS = "threads"


class PublishReadinessStatus(str, Enum):
    READY = "READY"
    WARNING = "WARNING"
    BLOCKED = "BLOCKED"
    PUBLISHING_CAPABILITY_BLOCKED = "PUBLISHING_CAPABILITY_BLOCKED"


class PublishErrorCategory(str, Enum):
    AUTH_REQUIRED = "AUTH_REQUIRED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    MEDIA_NOT_READY = "MEDIA_NOT_READY"
    MEDIA_UPLOAD_FAILED = "MEDIA_UPLOAD_FAILED"
    PUBLISH_FAILED = "PUBLISH_FAILED"
    RATE_LIMITED = "RATE_LIMITED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"


class ReadinessIssue(BaseModel):
    code: str = Field(pattern=r"^[A-Z0-9_]+$", max_length=80)
    message: str = Field(min_length=1, max_length=500)
    level: Literal["warning", "blocked"]
    item_id: str | None = Field(default=None, max_length=120)


class PublishAsset(BaseModel):
    item_id: str = Field(min_length=1, max_length=120)
    asset_id: str = Field(min_length=1, max_length=120)
    kind: Literal["image", "video"]
    mime_type: str = Field(min_length=1, max_length=100)
    cover_asset_id: str | None = Field(default=None, max_length=120)
    is_ai_generated: bool = False


class PlatformPublishPlan(BaseModel):
    platform: Platform
    format: Literal["text", "image", "video", "carousel", "thread"]
    asset_ids: list[str] = Field(default_factory=list, max_length=20)
    post_count: int = Field(ge=1, le=100)
    summary: str = Field(min_length=1, max_length=500)


class PublishReadiness(BaseModel):
    campaign_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    status: PublishReadinessStatus
    checked_at: datetime
    issues: list[ReadinessIssue] = Field(default_factory=list)
    assets: list[PublishAsset] = Field(default_factory=list, max_length=100)
    plans: list[PlatformPublishPlan] = Field(default_factory=list, max_length=2)


class StoredToken(BaseModel):
    platform: Platform
    access_token: str = Field(min_length=1)
    account_id: str = Field(min_length=1, max_length=200)
    username: str | None = Field(default=None, max_length=200)
    account_type: str | None = Field(default=None, max_length=80)
    scopes: list[str] = Field(default_factory=list, max_length=20)
    expires_at: datetime | None = None
    updated_at: datetime


class PublishAttempt(BaseModel):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    campaign_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    platform: Platform
    account_id: str
    status: Literal["PREPARED", "PUBLISHING", "PUBLISHED", "FAILED", "UNKNOWN"]
    plan_json: str = Field(exclude=True)
    provider_metadata_json: str = Field(default="{}", exclude=True)
    approval_hash: str | None = Field(default=None, exclude=True)
    approval_expires_at: datetime | None = None
    external_container_id: str | None = None
    external_post_id: str | None = None
    published_at: datetime | None = None
    error_category: PublishErrorCategory | None = None
    created_at: datetime
    updated_at: datetime


    @computed_field
    @property
    def approval_cancelled(self) -> bool:
        import json
        try:
            return json.loads(self.provider_metadata_json).get("approval_cancelled") is True
        except (ValueError, TypeError, AttributeError):
            return False


class PublishPreparation(BaseModel):
    campaign_id: str
    status: Literal["READY_TO_PUBLISH"] = "READY_TO_PUBLISH"
    approval_token: str
    expires_at: datetime
    attempts: list[PublishAttempt]


class PublishConfirmation(BaseModel):
    approval_token: str = Field(min_length=32, max_length=256)
    approved: Literal[True]


class PublishRunResult(BaseModel):
    campaign_id: str
    attempts: list[PublishAttempt]
