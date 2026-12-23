import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest

from fixtures import FakeMedia
from test_orchestrator import AmbiguousFailurePublisher, make_orchestrator
from test_publishers import PublishTransport, token
from publish_gate.models import Platform, PlatformPublishPlan, PublishAsset, PublishConfirmation, PublishErrorCategory
from publish_gate.orchestrator import PublishWorkflowError
from publish_gate.publishers import InstagramPublisher, ThreadsPublisher
from publish_gate.repository import PublishAttemptRepository, PublishRepositoryError
from publish_gate.transport import MetaProviderError, MetaTransport


@pytest.mark.parametrize('platform', list(Platform))
def test_ambiguous_outcome_blocks_new_approval_after_repository_reopen(tmp_path, platform):
    svc, campaign, _, _ = make_orchestrator(tmp_path)
    publisher = AmbiguousFailurePublisher()
    setattr(svc, platform.value, publisher)
    approval = svc.prepare(campaign.id, [platform])
    result = svc.confirm(campaign.id, PublishConfirmation(approval_token=approval.approval_token, approved=True))
    assert result.attempts[0].status == 'UNKNOWN'
    svc.attempts = PublishAttemptRepository(tmp_path / 'studio.db')
    for _ in range(2):
        with pytest.raises(PublishWorkflowError) as error:
            svc.prepare(campaign.id, [platform])
        assert error.value.category == 'PUBLISH_OUTCOME_UNKNOWN'
    assert publisher.calls == 1
    other = Platform.THREADS if platform == Platform.INSTAGRAM else Platform.INSTAGRAM
    assert svc.prepare(campaign.id, [other]).attempts[0].platform == other


def test_worker_interruption_and_legacy_unknown_do_not_expire_into_retry(tmp_path):
    svc, campaign, _, _ = make_orchestrator(tmp_path)
    approval = svc.prepare(campaign.id, [Platform.INSTAGRAM])
    old = datetime.now(timezone.utc) - timedelta(hours=1)
    assert svc.attempts.claim_all([approval.attempts[0].id], old)
    with pytest.raises(PublishWorkflowError) as error:
        svc.prepare(campaign.id, [Platform.INSTAGRAM])
    assert error.value.category == 'PUBLISH_OUTCOME_UNKNOWN'
    attempt = svc.attempts.get(approval.attempts[0].id)
    assert attempt.status == 'UNKNOWN'
    # Old FAILED records still have the original ambiguity evidence.
    legacy = attempt.model_copy(update={'status': 'FAILED', 'provider_metadata_json': json.dumps({'failure': {'provider_error': {'ambiguous': True}}})})
    svc.attempts.save(legacy)
    with pytest.raises(PublishWorkflowError) as error:
        svc.prepare(campaign.id, [Platform.INSTAGRAM])
    assert error.value.category == 'PUBLISH_OUTCOME_UNKNOWN'
    # Repository also guards a new approval even if a caller bypasses prepare's read.
    with pytest.raises(PublishRepositoryError):
        svc.attempts.save(approval.attempts[0].model_copy(update={'id': uuid4().hex}))


def test_partial_claim_rolls_back_all_rows(tmp_path):
    svc, campaign, _, _ = make_orchestrator(tmp_path)
    approval = svc.prepare(campaign.id)
    assert not svc.attempts.claim_all([approval.attempts[0].id, uuid4().hex], datetime.now(timezone.utc))
    assert svc.attempts.get(approval.attempts[0].id).status == 'PREPARED'


def test_real_threads_publisher_partial_success_blocks_whole_thread_restart(tmp_path):
    svc, campaign, _, _ = make_orchestrator(tmp_path)
    class Transport(PublishTransport):
        published = 0
        def request(self, method, url, **kwargs):
            if url.endswith('/threads_publish'):
                self.published += 1
                if self.published == 2:
                    raise MetaProviderError(PublishErrorCategory.PUBLISH_FAILED, code=100)
            return super().request(method, url, **kwargs)
    transport = Transport()
    svc.threads = ThreadsPublisher(transport, FakeMedia(), sleep=lambda _: None)
    assert len(campaign.state.thread_posts) > 1
    approval = svc.prepare(campaign.id, [Platform.THREADS])
    result = svc.confirm(campaign.id, PublishConfirmation(approval_token=approval.approval_token, approved=True))
    assert result.attempts[0].status == 'UNKNOWN'
    assert json.loads(svc.attempts.get(result.attempts[0].id).provider_metadata_json)['final_media_id']
    with pytest.raises(PublishWorkflowError):
        svc.prepare(campaign.id, [Platform.THREADS])
    assert transport.published == 2


@pytest.mark.parametrize('status,method,ambiguous', [(503,'POST',True),(502,'POST',True),(400,'POST',False),(503,'GET',False)])
def test_transport_distinguishes_unknown_writes_from_rejected_reads(status, method, ambiguous):
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(status, json={'error': {'message':'test', 'code':100}})))
    with pytest.raises(MetaProviderError) as error:
        MetaTransport(client).request(method, 'https://example.test/endpoint')
    assert error.value.ambiguous is ambiguous


def test_missing_post_id_is_unknown_for_both_real_publishers(tmp_path):
    _,campaign,_,_=make_orchestrator(tmp_path)
    class Transport(PublishTransport):
        def request(self,method,url,**kwargs):
            if url.endswith('/media_publish') or url.endswith('/threads_publish'):
                return {'id':None}
            return super().request(method,url,**kwargs)
    media=FakeMedia()
    for platform,cls in [(Platform.INSTAGRAM,InstagramPublisher),(Platform.THREADS,ThreadsPublisher)]:
        publisher=cls(Transport(),media,sleep=lambda _:None)
        plan=PlatformPublishPlan(platform=platform,format='image' if platform==Platform.INSTAGRAM else 'text',asset_ids=['00000000-0000-0000-0000-000000000001.jpg'] if platform==Platform.INSTAGRAM else [],post_count=1,summary='isolated publisher check')
        asset=PublishAsset(item_id='cover',asset_id='00000000-0000-0000-0000-000000000001.jpg',kind='image',mime_type='image/jpeg')
        with pytest.raises(MetaProviderError) as error:
            publisher.publish(campaign,token(platform),plan,[asset])
        assert error.value.ambiguous


def test_concurrent_approvals_only_send_once(tmp_path):
    svc,campaign,instagram,threads=make_orchestrator(tmp_path)
    approval=svc.prepare(campaign.id)
    confirmation=PublishConfirmation(approval_token=approval.approval_token,approved=True)
    def confirm():
        try:
            return svc.confirm(campaign.id,confirmation)
        except PublishWorkflowError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:confirm(),range(2)))
    assert len([r for r in results if r is not None])==1
    assert instagram.calls==threads.calls==1
