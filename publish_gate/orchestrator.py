import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .auth import MetaAuthService
from .content import CampaignStore, MediaDeliveryCheck
from .models import (
    Platform,
    PlatformPublishPlan,
    PublishAsset,
    PublishAttempt,
    PublishConfirmation,
    PublishErrorCategory,
    PublishPreparation,
    PublishReadiness,
    PublishReadinessStatus,
    PublishRunResult,
)
from .publishers import InstagramPublisher, ThreadsPublisher
from .readiness import PublishReadinessService, issue_applies
from .repository import PublishAttemptRepository, PublishRepositoryError
from .transport import MetaProviderError


logger = logging.getLogger(__name__)


class PublishWorkflowError(RuntimeError):
    def __init__(self, category: PublishErrorCategory | str, message: str, status_code: int):
        super().__init__(message)
        self.category = category.value if isinstance(category, PublishErrorCategory) else category
        self.status_code = status_code


class PublishOrchestrator:
    def __init__(
        self,
        campaigns: CampaignStore,
        readiness: PublishReadinessService,
        auth: MetaAuthService,
        attempts: PublishAttemptRepository,
        instagram: InstagramPublisher,
        threads: ThreadsPublisher,
        media_preflight: MediaDeliveryCheck | None = None,
    ):
        self.campaigns = campaigns
        self.readiness_service = readiness
        self.auth = auth
        self.attempts = attempts
        self.instagram = instagram
        self.threads = threads
        self.media_preflight = media_preflight

    def _require_media_delivery(self, campaign, plan, assets) -> None:
        if self.media_preflight is None:
            return
        selected = [asset for asset in assets if asset.asset_id in plan.asset_ids]
        checks = self.media_preflight.check_media_delivery(campaign, plan.platform, selected)
        blocked = next((check for check in checks if check.status == "BLOCKED"), None)
        if blocked:
            raise PublishWorkflowError(blocked.code, blocked.message, 503)

    def _publication_fingerprint(self, campaign, plan: PlatformPublishPlan, assets: list[PublishAsset]) -> str:
        asset_by_id = {asset.asset_id: asset for asset in assets}
        files = []
        root = self.readiness_service.media_root
        for asset_id in plan.asset_ids:
            asset = asset_by_id.get(asset_id)
            if asset is None:
                raise PublishWorkflowError("PUBLISH_CONTENT_CHANGED", "게시할 파일을 다시 검토해주세요.", 409)
            for file_id in (asset_id, asset.cover_asset_id):
                if file_id is None:
                    continue
                path = (root / file_id).resolve()
                if path.parent != root or not path.is_file():
                    raise PublishWorkflowError("PUBLISH_CONTENT_CHANGED", "게시할 파일이 누락되었거나 변경되었습니다.", 409)
                try:
                    with path.open("rb") as source:
                        files.append((file_id, hashlib.file_digest(source, "sha256").hexdigest()))
                except OSError as error:
                    raise PublishWorkflowError("PUBLISH_CONTENT_CHANGED", "게시할 파일을 다시 검토해주세요.", 409) from error
        text = campaign.state.instagram_caption if plan.platform is Platform.INSTAGRAM else campaign.state.thread_posts
        return self._hash(json.dumps([plan.platform.value, plan.format, files, text], ensure_ascii=False, separators=(",", ":")))

    def _require_prepared_fingerprint(self, campaign, plan, assets, expected: str | None) -> None:
        if not expected or self._publication_fingerprint(campaign, plan, assets) != expected:
            raise PublishWorkflowError("PUBLISH_CONTENT_CHANGED", "게시 준비 후 파일이나 문안이 변경되었습니다. 다시 준비해주세요.", 409)

    def readiness(self, campaign_id: str) -> PublishReadiness:
        return self.readiness_service.check(self.campaigns.get(campaign_id))

    def history(self, campaign_id: str) -> list[PublishAttempt]:
        self.campaigns.get(campaign_id)
        return self.attempts.list_for_campaign(campaign_id)

    def prepare(self, campaign_id: str, platforms: list[Platform] | None = None) -> PublishPreparation:
        selected = set(Platform) if platforms is None else set(platforms)
        if not selected or not selected.issubset(set(Platform)):
            raise PublishWorkflowError("INVALID_PLATFORMS", "게시할 플랫폼을 확인해주세요.", 422)
        campaign = self.campaigns.get(campaign_id)
        readiness = self.readiness_service.check(campaign)
        scoped_blocked = any(issue.level == "blocked" and any(issue_applies(issue, platform) for platform in selected) for issue in readiness.issues)
        if scoped_blocked or (not readiness.issues and readiness.status in {PublishReadinessStatus.BLOCKED, PublishReadinessStatus.PUBLISHING_CAPABILITY_BLOCKED}):
            raise PublishWorkflowError("READINESS_BLOCKED", "게시 준비를 먼저 완료해주세요.", 409)
        self.attempts.expire_stale(campaign_id, datetime.now(timezone.utc))
        if self.attempts.has_unresolved(campaign_id, selected):
            raise PublishWorkflowError(
                "PUBLISH_OUTCOME_UNKNOWN",
                "이전 게시 결과를 확인해야 합니다. 중복 게시를 막기 위해 재게시를 보류합니다.",
                409,
            )
        if self.attempts.has_active(campaign_id):
            raise PublishWorkflowError("PUBLISH_IN_PROGRESS", "이미 게시 준비 또는 게시가 진행 중입니다.", 409)
        if not self.instagram.media.configured_for(campaign.id):
            raise PublishWorkflowError(
                "PUBLIC_MEDIA_REQUIRED",
                "Meta가 가져올 수 있는 임시 public media URL을 먼저 설정해주세요.",
                503,
            )

        tokens = {platform: self._required_token(platform) for platform in selected}
        unpublished_plans = [
            plan for plan in readiness.plans
            if plan.platform in selected and not self.attempts.has_published(campaign_id, plan.platform)
        ]
        if not unpublished_plans:
            raise PublishWorkflowError("ALREADY_PUBLISHED", "이미 두 플랫폼에 게시된 캠페인입니다." if platforms is None else "선택한 플랫폼에 이미 게시된 캠페인입니다.", 409)

        fingerprints = {plan.platform: self._publication_fingerprint(campaign, plan, readiness.assets) for plan in unpublished_plans}
        for plan in unpublished_plans:
            self._require_media_delivery(campaign, plan, readiness.assets)

        if self.campaigns.get(campaign_id).updated_at != campaign.updated_at:
            raise PublishWorkflowError("CAMPAIGN_CHANGED", "파일 확인 중 캠페인이 변경됐습니다. 다시 검토해주세요.", 409)
        for plan in unpublished_plans:
            self._require_prepared_fingerprint(campaign, plan, readiness.assets, fingerprints[plan.platform])

        approval_token = secrets.token_urlsafe(32)
        approval_hash = self._hash(approval_token)
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(minutes=10)
        prepared: list[PublishAttempt] = []
        for plan in unpublished_plans:
            snapshot = {
                "campaign_updated_at": campaign.updated_at.isoformat(),
                "content_fingerprint": fingerprints[plan.platform],
                "plan": plan.model_dump(mode="json"),
                "assets": [asset.model_dump(mode="json") for asset in readiness.assets],
            }
            attempt = PublishAttempt(
                id=uuid4().hex,
                campaign_id=campaign_id,
                platform=plan.platform,
                account_id=tokens[plan.platform].account_id,
                status="PREPARED",
                plan_json=json.dumps(snapshot, separators=(",", ":")),
                approval_hash=approval_hash,
                approval_expires_at=expires_at,
                created_at=now,
                updated_at=now,
            )
            try:
                prepared.append(self.attempts.save(attempt))
            except PublishRepositoryError as error:
                raise PublishWorkflowError("DUPLICATE_REQUEST", "중복 게시 준비 요청을 차단했습니다.", 409) from error
        return PublishPreparation(
            campaign_id=campaign_id,
            approval_token=approval_token,
            expires_at=expires_at,
            attempts=prepared,
        )

    def cancel_preparation(self, campaign_id: str, approval_token: str) -> None:
        self.campaigns.get(campaign_id)
        if not self.attempts.cancel_prepared(campaign_id, self._hash(approval_token), datetime.now(timezone.utc)):
            raise PublishWorkflowError("APPROVAL_NOT_ACTIVE", "취소할 게시 준비가 없거나 이미 실행 중입니다. 게시 이력을 확인해주세요.", 409)

    def confirm(self, campaign_id: str, confirmation: PublishConfirmation) -> PublishRunResult:
        campaign = self.campaigns.get(campaign_id)
        candidates = [
            attempt for attempt in self.attempts.list_for_campaign(campaign_id)
            if attempt.status == "PREPARED"
            and attempt.approval_hash == self._hash(confirmation.approval_token)
        ]
        if not candidates:
            raise PublishWorkflowError("APPROVAL_REQUIRED", "유효한 최종 게시 승인이 필요합니다.", 403)
        now = datetime.now(timezone.utc)
        if any(not attempt.approval_expires_at or attempt.approval_expires_at <= now for attempt in candidates):
            raise PublishWorkflowError("APPROVAL_EXPIRED", "최종 게시 승인이 만료되었습니다. 다시 준비해주세요.", 403)

        parsed: list[tuple[PublishAttempt, PlatformPublishPlan, list[PublishAsset], str]] = []
        for attempt in candidates:
            snapshot = json.loads(attempt.plan_json)
            if snapshot.get("campaign_updated_at") != campaign.updated_at.isoformat():
                raise PublishWorkflowError("CAMPAIGN_CHANGED", "승인 후 캠페인이 변경되었습니다. 다시 검토해주세요.", 409)
            parsed.append((
                attempt,
                PlatformPublishPlan.model_validate(snapshot["plan"]),
                [PublishAsset.model_validate(value) for value in snapshot["assets"]],
                snapshot.get("content_fingerprint", ""),
            ))
        # Check before remote delivery verification, then again before claiming.
        for _, plan, assets, fingerprint in parsed:
            self._require_prepared_fingerprint(campaign, plan, assets, fingerprint)
            self._require_media_delivery(campaign, plan, assets)
        now = datetime.now(timezone.utc)
        if any(not attempt.approval_expires_at or attempt.approval_expires_at <= now for attempt in candidates):
            raise PublishWorkflowError("APPROVAL_EXPIRED", "최종 게시 승인이 만료되었습니다. 다시 준비해주세요.", 403)
        if self.campaigns.get(campaign_id).updated_at != campaign.updated_at:
            raise PublishWorkflowError("CAMPAIGN_CHANGED", "파일 확인 중 캠페인이 변경됐습니다. 다시 검토해주세요.", 409)
        for _, plan, assets, fingerprint in parsed:
            self._require_prepared_fingerprint(campaign, plan, assets, fingerprint)
        if not self.attempts.claim_all([attempt.id for attempt in candidates], now):
            raise PublishWorkflowError("DUPLICATE_REQUEST", "중복 게시 요청을 차단했습니다.", 409)

        results: list[PublishAttempt] = []
        for attempt, plan, assets, _ in sorted(parsed, key=lambda item: item[0].platform.value):
            publishing = attempt.model_copy(update={"status": "PUBLISHING", "updated_at": now})
            self.attempts.save(publishing)

            def persist_instagram_progress(event: dict[str, object]) -> None:
                nonlocal publishing
                metadata = self._merge_provider_progress(
                    publishing.provider_metadata_json,
                    attempt.id,
                    event,
                )
                publishing = publishing.model_copy(update={
                    "provider_metadata_json": json.dumps(metadata, separators=(",", ":")),
                    "updated_at": datetime.now(timezone.utc),
                })
                self.attempts.save(publishing)

            try:
                token = self.auth.require_token(attempt.platform)
                if token.account_id != attempt.account_id:
                    raise MetaProviderError(PublishErrorCategory.AUTH_REQUIRED)
                publisher = self.instagram if attempt.platform is Platform.INSTAGRAM else self.threads
                result = publisher.publish(
                    campaign, token, plan, assets, progress=persist_instagram_progress,
                )
                completed_at = datetime.now(timezone.utc)
                finished = publishing.model_copy(update={
                    "status": "PUBLISHED",
                    "external_container_id": result.container_id,
                    "external_post_id": result.post_id,
                    "published_at": completed_at,
                    "approval_hash": None,
                    "updated_at": completed_at,
                })
            except MetaProviderError as error:
                metadata = json.loads(publishing.provider_metadata_json)
                if not metadata.get("failure"):
                    persist_instagram_progress({
                        "event": "operation_failed",
                        "operation": f"{attempt.platform.value}.publish",
                        "provider_error": {**error.diagnostic, "ambiguous": error.ambiguous},
                        "error_category": error.category.value,
                    })
                outcome_unknown = error.ambiguous or bool(metadata.get("final_media_id"))
                logger.warning(
                    "Meta publish failed platform=%s category=%s code=%s subcode=%s ambiguous=%s",
                    attempt.platform.value,
                    error.category.value,
                    error.code,
                    error.subcode,
                    error.ambiguous,
                )
                failed_at = datetime.now(timezone.utc)
                finished = publishing.model_copy(update={
                    "status": "UNKNOWN" if outcome_unknown else "FAILED",
                    "error_category": error.category,
                    "approval_hash": None,
                    "updated_at": failed_at,
                })
            except Exception:
                logger.warning("Publish boundary interrupted attempt=%s", attempt.id)
                finished = publishing.model_copy(update={
                    "status": "UNKNOWN",
                    "error_category": PublishErrorCategory.PUBLISH_FAILED,
                    "approval_hash": None,
                    "updated_at": datetime.now(timezone.utc),
                })
            results.append(self.attempts.save(finished))
        return PublishRunResult(campaign_id=campaign_id, attempts=results)

    @staticmethod
    def _merge_provider_progress(
        raw_metadata: str,
        attempt_id: str,
        event: dict[str, object],
    ) -> dict[str, object]:
        try:
            decoded = json.loads(raw_metadata)
        except (TypeError, ValueError):
            decoded = {}
        metadata = decoded if isinstance(decoded, dict) else {}
        metadata.setdefault("schema", "dbai.meta-provider-progress.v1")
        metadata["provider_attempt_id"] = attempt_id
        timestamp = datetime.now(timezone.utc).isoformat()
        safe_event = {**event, "recorded_at": timestamp}
        events = metadata.get("events")
        event_list = events if isinstance(events, list) else []
        metadata["events"] = [*event_list, safe_event][-100:]
        metadata["updated_at"] = timestamp
        metadata["current_operation"] = {
            "operation": event.get("operation"),
            "media_index": event.get("media_index"),
            "media_role": event.get("media_role"),
            "event": event.get("event"),
        }
        if event.get("event") == "operation_succeeded" and event.get("media_index"):
            children = metadata.get("children")
            child_list = children if isinstance(children, list) else []
            child = {
                "media_index": event.get("media_index"),
                "media_role": event.get("media_role"),
                "provider_container_id": event.get("provider_container_id"),
                "provider_status": event.get("provider_status"),
            }
            child_list = [
                value for value in child_list
                if not isinstance(value, dict)
                or value.get("media_index") != event.get("media_index")
            ]
            metadata["children"] = [*child_list, child]
        if (
            event.get("event") == "operation_succeeded"
            and event.get("operation") == "instagram.create_carousel_parent"
        ):
            metadata["parent_container_id"] = event.get("provider_container_id")
        if event.get("event") == "publish_succeeded":
            metadata["final_media_id"] = event.get("provider_media_id")
        if event.get("event") == "operation_failed":
            metadata["failure"] = safe_event
        return metadata

    def _required_token(self, platform: Platform):
        try:
            return self.auth.require_token(platform)
        except MetaProviderError as error:
            raise PublishWorkflowError(error.category, "Meta 계정 연결을 확인해주세요.", 401) from error

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()
