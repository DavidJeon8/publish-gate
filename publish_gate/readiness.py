"""Minimal readiness check.

Written for this extract. The private app also checks usage rights, review results and rendering.
"""
from datetime import datetime, timezone
from pathlib import Path

from .content import Campaign, media_path
from .models import (
    Platform,
    PlatformPublishPlan,
    PublishAsset,
    PublishReadiness,
    PublishReadinessStatus,
    ReadinessIssue,
)


INSTAGRAM_CAPTION_LIMIT = 2_200
THREADS_POST_LIMIT = 500


def issue_applies(issue: ReadinessIssue, platform: Platform) -> bool:
    """A problem on one platform must not block the other; shared problems block both."""
    if issue.code.startswith("INSTAGRAM_"):
        return platform is Platform.INSTAGRAM
    if issue.code.startswith("THREADS_"):
        return platform is Platform.THREADS
    return True


class PublishReadinessService:
    def __init__(self, media_root: str | Path):
        self.media_root = Path(media_root).resolve()

    def check(self, campaign: Campaign) -> PublishReadiness:
        state = campaign.state
        issues: list[ReadinessIssue] = []
        assets: list[PublishAsset] = []
        for item in state.items:
            if item.media is None or media_path(self.media_root, item.media.asset_id) is None:
                issues.append(ReadinessIssue(
                    code="MEDIA_MISSING", message="게시할 파일이 없습니다.", level="blocked", item_id=item.id,
                ))
                continue
            assets.append(PublishAsset(item_id=item.id, **item.media.model_dump()))
        if len(state.instagram_caption) > INSTAGRAM_CAPTION_LIMIT:
            issues.append(ReadinessIssue(
                code="INSTAGRAM_CAPTION_TOO_LONG", message="Instagram 문안이 너무 깁니다.", level="blocked",
            ))
        if any(len(post) > THREADS_POST_LIMIT for post in state.thread_posts):
            issues.append(ReadinessIssue(
                code="THREADS_POST_TOO_LONG", message="Threads 글이 너무 깁니다.", level="blocked",
            ))
        plans = []
        if assets:
            asset_ids = [asset.asset_id for asset in assets]
            plans = [
                PlatformPublishPlan(
                    platform=Platform.INSTAGRAM,
                    format="carousel" if len(assets) > 1 else assets[0].kind,
                    asset_ids=asset_ids,
                    post_count=1,
                    summary=f"Instagram, {len(assets)} file(s)",
                ),
                PlatformPublishPlan(
                    platform=Platform.THREADS,
                    format="thread" if len(state.thread_posts) > 1 else assets[0].kind,
                    asset_ids=asset_ids,
                    post_count=len(state.thread_posts),
                    summary=f"Threads, {len(state.thread_posts)} post(s)",
                ),
            ]
        return PublishReadiness(
            campaign_id=campaign.id,
            status=PublishReadinessStatus.BLOCKED if issues else PublishReadinessStatus.READY,
            checked_at=datetime.now(timezone.utc),
            issues=issues,
            assets=assets,
            plans=plans,
        )
