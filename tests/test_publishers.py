from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest

from fixtures import FakeMedia, ready_campaign
from publish_gate.models import Platform, StoredToken
from publish_gate.publishers import InstagramPublisher, ThreadsPublisher
from publish_gate.readiness import PublishReadinessService
from publish_gate.transport import MetaProviderError, MetaTransport


class PublishTransport:
    def __init__(self):
        self.calls = []
        self.counter = 0

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        self.counter += 1
        if url.endswith("/media_publish") or url.endswith("/threads_publish"):
            return {"id": f"post-{self.counter}"}
        if method == "GET":
            return {"status_code": "FINISHED", "status": "FINISHED"}
        return {"id": f"container-{self.counter}"}


def token(platform):
    return StoredToken(
        platform=platform,
        access_token="safe-token",
        account_id="account",
        username="studio",
        scopes=[],
        updated_at=datetime.now(timezone.utc),
    )


def test_instagram_carousel_video_child_has_video_media_type(tmp_path):
    _, campaign, media_root, _ = ready_campaign(tmp_path)
    readiness = PublishReadinessService(media_root).check(campaign)
    image = readiness.assets[0].model_copy(update={
        "asset_id": f"{uuid4()}.jpg",
        "mime_type": "image/jpeg",
        "is_ai_generated": True,
    })
    video = image.model_copy(update={"asset_id": f"{uuid4()}.mp4", "kind": "video"})
    plan = readiness.plans[0].model_copy(update={"format": "carousel", "asset_ids": [image.asset_id, video.asset_id]})
    transport = PublishTransport()
    publisher = InstagramPublisher(
        transport,
        FakeMedia(),
        sleep=lambda _: None,
    )

    publisher.publish(campaign, token(Platform.INSTAGRAM), plan, [image, video])

    video_create = next(
        call for call in transport.calls
        if call[0] == "POST" and "video_url" in call[2].get("params", {})
    )
    assert video_create[2]["params"]["media_type"] == "VIDEO"
    assert video_create[2]["params"]["is_carousel_item"] == "true"
    child_creates = [
        call for call in transport.calls
        if call[0] == "POST" and call[2].get("params", {}).get("is_carousel_item") == "true"
    ]
    parent_create = next(
        call for call in transport.calls
        if call[0] == "POST" and call[2].get("params", {}).get("media_type") == "CAROUSEL"
    )
    assert all("is_ai_generated" not in call[2]["params"] for call in child_creates)
    assert parent_create[2]["params"]["is_ai_generated"] == "true"


def test_threads_reply_chain_uses_published_parent_id(tmp_path):
    _, campaign, media_root, _ = ready_campaign(tmp_path)
    campaign.state.thread_posts = ["Root", "Reply"]
    readiness = PublishReadinessService(media_root).check(campaign)
    transport = PublishTransport()
    publisher = ThreadsPublisher(
        transport,
        FakeMedia(),
        sleep=lambda _: None,
    )

    result = publisher.publish(campaign, token(Platform.THREADS), readiness.plans[1], readiness.assets)

    create_calls = [call for call in transport.calls if call[1].endswith("/me/threads")]
    publish_calls = [call for call in transport.calls if call[1].endswith("/threads_publish")]
    assert len(create_calls) == len(publish_calls) == 2
    assert create_calls[0][2]["params"]["text"] == "Root"
    assert create_calls[1][2]["params"]["reply_to_id"].startswith("post-")
    assert result.post_id.startswith("post-")
    for create, publish in zip(create_calls, publish_calls, strict=True):
        create_index = transport.calls.index(create)
        publish_index = transport.calls.index(publish)
        container_id = publish[2]["params"]["creation_id"]
        assert any(
            call[0] == "GET" and call[1].endswith(f"/{container_id}")
            for call in transport.calls[create_index + 1:publish_index]
        )


def test_meta_transport_preserves_safe_structured_error_without_secrets():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, request=request, json={"error": {
            "message": (
                "Invalid media at https://media.example/file.jpg?signature=secret "
                "access_token=never-log-this"
            ),
            "type": "OAuthException",
            "code": 100,
            "error_subcode": 2207100,
            "is_transient": False,
            "error_user_title": "Invalid media",
            "error_user_msg": "Review https://media.example/help",
            "fbtrace_id": "trace_123",
        }})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    transport = MetaTransport(client=client)

    with pytest.raises(MetaProviderError) as caught:
        transport.request(
            "POST",
            "https://graph.instagram.com/v26.0/account/media",
            params={"access_token": "real-secret"},
        )

    error = caught.value
    serialized = str(error.diagnostic)
    assert error.code == 100
    assert error.subcode == 2207100
    assert error.ambiguous is False
    assert error.diagnostic["http_status"] == 400
    assert error.diagnostic["error_type"] == "OAuthException"
    assert error.diagnostic["fbtrace_id"] == "trace_123"
    assert "https://" not in serialized
    assert "never-log-this" not in serialized
    assert "real-secret" not in serialized
