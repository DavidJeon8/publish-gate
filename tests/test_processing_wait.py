from publish_gate.publishers import InstagramPublisher
from fixtures import FakeMedia
from publish_gate.models import PublishErrorCategory
from publish_gate.transport import MetaProviderError
import pytest


class ProcessingTransport:
    def __init__(self, finished_after=None, terminal=None):
        self.finished_after = finished_after
        self.terminal = terminal
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append(method)
        status = self.terminal or ("FINISHED" if self.finished_after is not None and len(self.calls) > self.finished_after else "IN_PROGRESS")
        return {"status_code": status, "status": status}


def poll(publisher):
    publisher._poll("https://graph.instagram.com/v26.0", "test-container", {}, operation="instagram.poll_carousel_child", progress=None)


def test_processing_can_finish_after_old_sixty_second_window():
    transport = ProcessingTransport(finished_after=25)
    sleeps = []
    publisher = InstagramPublisher(transport, FakeMedia(), sleep=sleeps.append)
    poll(publisher)
    assert transport.calls == ["GET"] * 26
    assert sleeps == [3] * 25


def test_processing_wait_is_bounded_and_preserves_safe_last_status():
    transport = ProcessingTransport()
    sleeps = []
    publisher = InstagramPublisher(transport, FakeMedia(), sleep=sleeps.append)
    with pytest.raises(MetaProviderError) as caught:
        poll(publisher)
    assert transport.calls == ["GET"] * 60
    assert sleeps == [3] * 59
    assert caught.value.category is PublishErrorCategory.MEDIA_NOT_READY
    assert caught.value.ambiguous is False
    assert caught.value.diagnostic["error_type"] == "container_processing_timeout"
    assert "IN_PROGRESS" in caught.value.diagnostic["error_message"]


def test_terminal_processing_error_stops_without_waiting_or_posting():
    transport = ProcessingTransport(terminal="ERROR")
    sleeps = []
    publisher = InstagramPublisher(transport, FakeMedia(), sleep=sleeps.append)
    with pytest.raises(MetaProviderError) as caught:
        poll(publisher)
    assert caught.value.category is PublishErrorCategory.MEDIA_UPLOAD_FAILED
    assert transport.calls == ["GET"]
    assert sleeps == []
