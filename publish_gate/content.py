"""The small content contract the gate needs.

Written for this extract. The private app has a much larger campaign model and stores it in SQLite.
"""
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from .models import Platform, PublishAsset


class MediaFile(BaseModel):
    asset_id: str
    kind: Literal["image", "video"]
    mime_type: str


class CampaignItem(BaseModel):
    id: str
    role: str
    title: str
    media: MediaFile | None = None


class CampaignState(BaseModel):
    items: list[CampaignItem] = Field(min_length=1)
    instagram_caption: str
    thread_posts: list[str] = Field(min_length=1)


class Campaign(BaseModel):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    updated_at: datetime
    state: CampaignState


class CampaignStore(Protocol):
    def get(self, campaign_id: str) -> Campaign: ...


class InMemoryCampaignStore:
    """Returns copies, so callers cannot change a saved campaign without saving it."""

    def __init__(self):
        self._rows: dict[str, str] = {}

    def save(self, campaign: Campaign) -> None:
        self._rows[campaign.id] = campaign.model_dump_json()

    def get(self, campaign_id: str) -> Campaign:
        return Campaign.model_validate_json(self._rows[campaign_id])


class PublicMedia(Protocol):
    """Builds the temporary HTTPS URLs Meta downloads media from."""

    def configured_for(self, campaign_id: str) -> bool: ...

    def url(self, campaign_id: str, asset_id: str) -> str: ...

    def instagram_url(self, campaign: Campaign, asset_id: str) -> str: ...


class DeliveryCheckResult(Protocol):
    status: str
    code: str
    message: str


class MediaDeliveryCheck(Protocol):
    """Confirms that those URLs really return the approved files."""

    def check_media_delivery(
        self, campaign: Campaign, platform: Platform, assets: list[PublishAsset]
    ) -> list[DeliveryCheckResult]: ...


def media_path(media_root: Path, asset_id: str) -> Path | None:
    path = (media_root / asset_id).resolve()
    return path if path.parent == media_root and path.is_file() else None
