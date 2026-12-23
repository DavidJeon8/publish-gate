from types import SimpleNamespace
import pytest
from test_orchestrator import make_orchestrator
from publish_gate.models import Platform, PublishConfirmation
from publish_gate.orchestrator import PublishWorkflowError


class DeliveryGate:
    def __init__(self):
        self.blocked = True
        self.calls = []
    def check_media_delivery(self, campaign, platform, assets):
        self.calls.append((platform, [a.asset_id for a in assets]))
        return [SimpleNamespace(status="BLOCKED" if self.blocked else "PASS",
                                code="PUBLIC_HTTPS_FETCH_FAILED", message="delivery stopped")]


@pytest.mark.parametrize("platform", list(Platform))
def test_delivery_failure_blocks_prepare_and_confirmation_without_consuming_approval(tmp_path, platform):
    service, campaign, _, _ = make_orchestrator(tmp_path)
    gate = DeliveryGate()
    service.media_preflight = gate
    with pytest.raises(PublishWorkflowError) as e:
        service.prepare(campaign.id, [platform])
    assert e.value.category == "PUBLIC_HTTPS_FETCH_FAILED"
    assert not service.history(campaign.id)
    gate.blocked = False
    approval = service.prepare(campaign.id, [platform])
    gate.blocked = True
    confirmation = PublishConfirmation(approval_token=approval.approval_token, approved=True)
    with pytest.raises(PublishWorkflowError) as e:
        service.confirm(campaign.id, confirmation)
    assert e.value.category == "PUBLIC_HTTPS_FETCH_FAILED"
    assert service.history(campaign.id)[0].status == "PREPARED"
    assert service.instagram.calls == service.threads.calls == 0
    gate.blocked = False
    result = service.confirm(campaign.id, confirmation)
    assert result.attempts[0].status == "PUBLISHED"
    assert all(p == platform for p, _ in gate.calls)


@pytest.mark.parametrize("stage", ["prepare", "confirm"])
def test_campaign_changes_during_delivery_check_cannot_publish_stale_content(tmp_path, stage):
    service, campaign, _, _ = make_orchestrator(tmp_path)
    approval = service.prepare(campaign.id, [Platform.THREADS]) if stage == "confirm" else None
    gate = DeliveryGate()
    gate.blocked = False
    def check(*args):
        original_get = service.campaigns.get
        from datetime import timedelta
        service.campaigns.get = lambda key: original_get(key).model_copy(update={"updated_at": campaign.updated_at + timedelta(seconds=1)})
        return []
    gate.check_media_delivery = check
    service.media_preflight = gate
    with pytest.raises(PublishWorkflowError) as e:
        if stage == "prepare": service.prepare(campaign.id, [Platform.THREADS])
        else: service.confirm(campaign.id, PublishConfirmation(approval_token=approval.approval_token, approved=True))
    assert e.value.category == "CAMPAIGN_CHANGED"
    assert service.instagram.calls == service.threads.calls == 0
