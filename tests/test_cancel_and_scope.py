import pytest
from publish_gate.models import Platform, PublishConfirmation, ReadinessIssue, PublishReadinessStatus
from publish_gate.orchestrator import PublishWorkflowError
from test_orchestrator import make_orchestrator


def test_cancel_preparation_invalidates_token_without_publishing_and_allows_reprepare(tmp_path):
    owner,c,ig,threads=make_orchestrator(tmp_path)
    old=owner.prepare(c.id,[Platform.THREADS])
    owner.cancel_preparation(c.id,old.approval_token)
    assert owner.history(c.id)[0].approval_cancelled is True
    assert owner.history(c.id)[0].approval_hash is None
    with pytest.raises(PublishWorkflowError):
        owner.confirm(c.id,PublishConfirmation(approval_token=old.approval_token,approved=True))
    again=owner.prepare(c.id,[Platform.INSTAGRAM])
    assert [a.platform for a in again.attempts]==[Platform.INSTAGRAM]
    assert ig.calls==threads.calls==0


@pytest.mark.parametrize("status",["PUBLISHING","PUBLISHED","UNKNOWN"])
def test_cancel_never_changes_executing_published_or_unknown_outcomes(tmp_path,status):
    owner,c,ig,threads=make_orchestrator(tmp_path)
    old=owner.prepare(c.id,[Platform.THREADS])
    attempt=old.attempts[0].model_copy(update={"status":status})
    owner.attempts.save(attempt)
    with pytest.raises(PublishWorkflowError):owner.cancel_preparation(c.id,old.approval_token)
    assert owner.attempts.get(attempt.id).status==status
    assert ig.calls==threads.calls==0


def test_cancel_wrong_token_does_not_revoke_prepared_approval(tmp_path):
    owner,c,ig,threads=make_orchestrator(tmp_path)
    old=owner.prepare(c.id,[Platform.THREADS])
    with pytest.raises(PublishWorkflowError):owner.cancel_preparation(c.id,"x"*43)
    assert owner.attempts.get(old.attempts[0].id).status=="PREPARED"


@pytest.mark.parametrize("selected,other_issue",[(Platform.INSTAGRAM,"THREADS_POST_TOO_LONG"),(Platform.THREADS,"INSTAGRAM_CAPTION_TOO_LONG")])
def test_prepare_uses_same_platform_issue_scope_as_preflight(tmp_path,monkeypatch,selected,other_issue):
    owner,c,ig,threads=make_orchestrator(tmp_path)
    ready=owner.readiness(c.id)
    problem=ReadinessIssue(code=other_issue,message="Other platform issue",level="blocked")
    monkeypatch.setattr(owner.readiness_service,"check",lambda _:ready.model_copy(update={"status":PublishReadinessStatus.BLOCKED,"issues":[problem]}))
    prepared=owner.prepare(c.id,[selected])
    assert [a.platform for a in prepared.attempts]==[selected]
    owner.cancel_preparation(c.id,prepared.approval_token)
    with pytest.raises(PublishWorkflowError):owner.prepare(c.id,list(Platform))
    shared=ReadinessIssue(code="QC_FAILED",message="Shared issue",level="blocked")
    monkeypatch.setattr(owner.readiness_service,"check",lambda _:ready.model_copy(update={"status":PublishReadinessStatus.BLOCKED,"issues":[shared]}))
    with pytest.raises(PublishWorkflowError):owner.prepare(c.id,[selected])


def test_empty_instagram_media_plan_blocks_before_transport(tmp_path):
    from publish_gate.publishers import assets_for_plan
    from publish_gate.models import PlatformPublishPlan
    from publish_gate.transport import MetaProviderError
    plan=PlatformPublishPlan(platform=Platform.INSTAGRAM,format="image",post_count=1,summary="Invalid empty media")
    with pytest.raises(MetaProviderError):assets_for_plan(plan,[])
