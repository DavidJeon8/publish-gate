import json
from datetime import datetime, timedelta, timezone

import pytest

from publish_gate.auth import MetaAuthService
from publish_gate.models import Platform, PublishConfirmation, StoredToken
from publish_gate.orchestrator import PublishOrchestrator, PublishWorkflowError
from publish_gate.publishers import PlatformResult
from publish_gate.readiness import PublishReadinessService
from publish_gate.repository import PublishAttemptRepository
from publish_gate.tokens import MemoryTokenRepository
from publish_gate.transport import MetaProviderError
from publish_gate.models import PublishErrorCategory
from fixtures import ready_campaign


class ConfiguredMedia:
    def configured_for(self, _campaign_id):
        return True


class FakePublisher:
    media = ConfiguredMedia()

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    def publish(self, campaign, token, plan, assets, progress=None):
        self.calls += 1
        if self.fail:
            raise MetaProviderError(PublishErrorCategory.PUBLISH_FAILED)
        return PlatformResult(container_id=f"container-{plan.platform.value}", post_id=f"post-{plan.platform.value}")


class ProgressFailurePublisher(FakePublisher):
    def publish(self, campaign, token, plan, assets, progress=None):
        self.calls += 1
        assert progress is not None
        progress({
            "event": "operation_started",
            "operation": "instagram.create_carousel_child",
            "media_index": 1,
            "media_role": "cover",
            "request_shape": {"parameter_names": ["image_url", "is_carousel_item"]},
        })
        progress({
            "event": "operation_succeeded",
            "operation": "instagram.create_carousel_child",
            "media_index": 1,
            "media_role": "cover",
            "provider_container_id": "child-safe-1",
        })
        error = MetaProviderError(
            PublishErrorCategory.PUBLISH_FAILED,
            code=100,
            subcode=2207100,
            diagnostic={
                "http_status": 400,
                "error_type": "OAuthException",
                "error_message": "Unsupported request shape",
                "error_code": 100,
                "error_subcode": 2207100,
                "is_transient": False,
                "error_user_title": None,
                "error_user_msg": None,
                "fbtrace_id": "safeTrace",
                "ambiguous": False,
            },
        )
        progress({
            "event": "operation_failed",
            "operation": "instagram.create_carousel_child",
            "media_index": 2,
            "media_role": "body",
            "request_shape": {"parameter_names": ["image_url", "is_carousel_item"]},
            "provider_error": error.diagnostic,
            "error_category": error.category.value,
        })
        raise error


class AmbiguousFailurePublisher(FakePublisher):
    def publish(self, campaign, token, plan, assets, progress=None):
        self.calls += 1
        raise MetaProviderError(
            PublishErrorCategory.PROVIDER_UNAVAILABLE,
            ambiguous=True,
            diagnostic={
                "http_status": None,
                "error_type": "timeout",
                "error_message": None,
                "error_code": None,
                "error_subcode": None,
                "is_transient": True,
                "error_user_title": None,
                "error_user_msg": None,
                "fbtrace_id": None,
                "ambiguous": True,
            },
        )


def make_orchestrator(tmp_path, threads_fail=False, expired=False):
    campaigns, campaign, media_root, _ = ready_campaign(tmp_path)
    tokens = MemoryTokenRepository()
    expires_at = datetime.now(timezone.utc) - timedelta(minutes=1) if expired else datetime.now(timezone.utc) + timedelta(days=10)
    for platform in Platform:
        tokens.save(StoredToken(
            platform=platform,
            access_token=f"{platform.value}-token",
            account_id=f"{platform.value}-account",
            username=platform.value,
            scopes=[],
            expires_at=expires_at,
            updated_at=datetime.now(timezone.utc),
        ))
    instagram = FakePublisher()
    threads = FakePublisher(fail=threads_fail)
    orchestrator = PublishOrchestrator(
        campaigns,
        PublishReadinessService(media_root),
        MetaAuthService(tokens),
        PublishAttemptRepository(tmp_path / "studio.db"),
        instagram,
        threads,
    )
    return orchestrator, campaign, instagram, threads


def test_prepare_requires_one_time_explicit_confirmation_and_prevents_duplicate(tmp_path):
    orchestrator, campaign, instagram, threads = make_orchestrator(tmp_path)
    prepared = orchestrator.prepare(campaign.id)

    assert prepared.status == "READY_TO_PUBLISH"
    assert len(prepared.attempts) == 2
    serialized = prepared.model_dump(mode="json")
    assert "approval_hash" not in serialized["attempts"][0]
    assert "plan_json" not in serialized["attempts"][0]
    with pytest.raises(PublishWorkflowError, match="이미 게시 준비"):
        orchestrator.prepare(campaign.id)

    result = orchestrator.confirm(
        campaign.id,
        PublishConfirmation(approval_token=prepared.approval_token, approved=True),
    )

    assert {attempt.status for attempt in result.attempts} == {"PUBLISHED"}
    assert instagram.calls == threads.calls == 1
    with pytest.raises(PublishWorkflowError, match="유효한 최종 게시 승인"):
        orchestrator.confirm(
            campaign.id,
            PublishConfirmation(approval_token=prepared.approval_token, approved=True),
        )
    with pytest.raises(PublishWorkflowError, match="이미 두 플랫폼"):
        orchestrator.prepare(campaign.id)


def test_partial_failure_is_saved_per_platform_and_retry_skips_success(tmp_path):
    orchestrator, campaign, instagram, threads = make_orchestrator(tmp_path, threads_fail=True)
    prepared = orchestrator.prepare(campaign.id)
    result = orchestrator.confirm(
        campaign.id,
        PublishConfirmation(approval_token=prepared.approval_token, approved=True),
    )

    status = {attempt.platform.value: attempt.status for attempt in result.attempts}
    assert status == {"instagram": "PUBLISHED", "threads": "FAILED"}
    assert [attempt.error_category for attempt in result.attempts if attempt.platform is Platform.THREADS] == ["PUBLISH_FAILED"]

    threads.fail = False
    retry = orchestrator.prepare(campaign.id)
    assert [attempt.platform.value for attempt in retry.attempts] == ["threads"]


@pytest.mark.parametrize("changed", ["file", "copy"])
def test_confirm_declines_changed_bytes_or_copy_even_without_new_campaign_timestamp(tmp_path, changed):
    orchestrator, campaign, instagram, threads = make_orchestrator(tmp_path)
    prepared = orchestrator.prepare(campaign.id)
    if changed == "file":
        path = orchestrator.readiness_service.media_root / campaign.state.items[0].media.asset_id
        path.write_bytes(b"jpg")  # Same asset ID and byte length as the approved file.
    else:
        campaign.state.thread_posts[0] += " changed"
        orchestrator.campaigns.save(campaign)
    with pytest.raises(PublishWorkflowError) as caught:
        orchestrator.confirm(campaign.id, PublishConfirmation(approval_token=prepared.approval_token, approved=True))
    assert caught.value.category == "PUBLISH_CONTENT_CHANGED"
    assert instagram.calls == threads.calls == 0
    assert {attempt.status for attempt in orchestrator.history(campaign.id)} == {"PREPARED"}


def test_prepare_rejects_expired_token(tmp_path):
    orchestrator, campaign, _, _ = make_orchestrator(tmp_path, expired=True)

    with pytest.raises(PublishWorkflowError) as caught:
        orchestrator.prepare(campaign.id)

    assert caught.value.category == "TOKEN_EXPIRED"


def test_expired_unconfirmed_preparation_can_be_recreated(tmp_path):
    orchestrator, campaign, _, _ = make_orchestrator(tmp_path)
    prepared = orchestrator.prepare(campaign.id)
    expired_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    for attempt in prepared.attempts:
        orchestrator.attempts.save(attempt.model_copy(update={"approval_expires_at": expired_at}))

    replacement = orchestrator.prepare(campaign.id)

    assert replacement.approval_token != prepared.approval_token
    assert len(replacement.attempts) == 2


def test_instagram_failure_persists_child_progress_and_exact_boundary_once(tmp_path):
    orchestrator, campaign, _, _ = make_orchestrator(tmp_path)
    instagram = ProgressFailurePublisher()
    orchestrator.instagram = instagram
    prepared = orchestrator.prepare(campaign.id)

    result = orchestrator.confirm(
        campaign.id,
        PublishConfirmation(approval_token=prepared.approval_token, approved=True),
    )

    failed = next(
        attempt for attempt in result.attempts
        if attempt.platform is Platform.INSTAGRAM
    )
    stored = orchestrator.attempts.get(failed.id)
    assert stored is not None
    metadata = json.loads(stored.provider_metadata_json)
    assert instagram.calls == 1
    assert stored.status == "FAILED"
    assert metadata["children"] == [{
        "media_index": 1,
        "media_role": "cover",
        "provider_container_id": "child-safe-1",
        "provider_status": None,
    }]
    assert metadata["failure"]["media_index"] == 2
    assert metadata["failure"]["provider_error"]["error_subcode"] == 2207100
    assert metadata["failure"]["provider_error"]["ambiguous"] is False
    assert "token" not in stored.provider_metadata_json.lower()
    assert "signature" not in stored.provider_metadata_json.lower()


def test_ambiguous_instagram_failure_is_persisted_without_blind_retry(tmp_path):
    orchestrator, campaign, _, _ = make_orchestrator(tmp_path)
    instagram = AmbiguousFailurePublisher()
    orchestrator.instagram = instagram
    prepared = orchestrator.prepare(campaign.id)

    result = orchestrator.confirm(
        campaign.id,
        PublishConfirmation(approval_token=prepared.approval_token, approved=True),
    )

    failed = next(
        attempt for attempt in result.attempts
        if attempt.platform is Platform.INSTAGRAM
    )
    stored = orchestrator.attempts.get(failed.id)
    assert stored is not None
    metadata = json.loads(stored.provider_metadata_json)
    assert instagram.calls == 1
    assert stored.status == "UNKNOWN"
    assert metadata["failure"]["provider_error"]["ambiguous"] is True


def test_instagram_only_authorization_does_not_prepare_or_publish_threads(tmp_path):
    orchestrator, campaign, instagram, threads = make_orchestrator(tmp_path)
    prepared = orchestrator.prepare(campaign.id, [Platform.INSTAGRAM])
    assert [a.platform for a in prepared.attempts] == [Platform.INSTAGRAM]
    result = orchestrator.confirm(campaign.id, PublishConfirmation(approval_token=prepared.approval_token, approved=True))
    assert len(result.attempts) == 1
    assert instagram.calls == 1
    assert threads.calls == 0


def test_empty_platform_selection_is_rejected(tmp_path):
    orchestrator, campaign, _, _ = make_orchestrator(tmp_path)
    with pytest.raises(PublishWorkflowError):
        orchestrator.prepare(campaign.id, [])
    assert orchestrator.history(campaign.id) == []
