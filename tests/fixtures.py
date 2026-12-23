"""Fake content for the tests. No network, account or real post is used."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from publish_gate.content import Campaign, CampaignItem, CampaignState, InMemoryCampaignStore, MediaFile


class FakeMedia:
    def configured_for(self, _campaign_id):
        return True

    def url(self, _campaign_id, asset_id):
        return f"https://media.example/{asset_id}"

    def instagram_url(self, campaign, asset_id):
        return self.url(campaign.id, asset_id)


def ready_campaign(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    asset_id = f"{uuid4()}.png"
    (media_root / asset_id).write_bytes(b"png")
    campaign = Campaign(
        id=uuid4().hex,
        updated_at=datetime.now(timezone.utc),
        state=CampaignState(
            items=[CampaignItem(
                id="cover",
                role="cover",
                title="Test cover",
                media=MediaFile(asset_id=asset_id, kind="image", mime_type="image/png"),
            )],
            instagram_caption="Test caption",
            thread_posts=["Root", "Reply"],
        ),
    )
    store = InMemoryCampaignStore()
    store.save(campaign)
    return store, campaign, media_root, asset_id
