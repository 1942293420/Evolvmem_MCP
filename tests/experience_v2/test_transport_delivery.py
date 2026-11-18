from contextlib import nullcontext
from types import SimpleNamespace
import uuid

import pytest

from evolvmem.experience_v2 import delivery
from evolvmem.history_pg.unified_mcp_host import UnifiedMcpHost


def test_only_successful_direct_responses_can_be_replayed(tmp_path, monkeypatch):
    receipts = delivery.TransportReceipts(tmp_path, lambda: "configured")
    # Drive the spool deterministically with the same method as the worker.
    monkeypatch.setattr(delivery.TransportReceipts, "start", lambda self: None)
    host = UnifiedMcpHost.__new__(UnifiedMcpHost)
    host.delivery = receipts
    host.request_timeout_seconds, host.allow_sleep_probe = 5, False
    token = str(uuid.uuid4())
    host._resolve_user_id = lambda identity, **kw: "alice"
    host._handle_tool = lambda *a, **kw: {"results": [{"delivery_id": token}]}
    request = dict(id=1, method="tools/call", params=dict(name="experience_recall",
                   arguments=dict(query="current problem", session_id="chat")))
    identity = SimpleNamespace(principal_id="principal")
    def disconnect(response):
        assert not list(tmp_path.glob("*.ready"))
        raise BrokenPipeError()
    with pytest.raises(BrokenPipeError):
        host.serve_rpc(identity, request, publish=disconnect)
    assert not list(tmp_path.iterdir())
    published = []
    host.serve_rpc(identity, request, publish=published.append)
    assert len(published) == 1 and not published[0]["result"]["isError"]
    ready, = tmp_path.glob("*.ready")
    def unavailable(*a, **kw):
        raise ConnectionError()
    monkeypatch.setattr(delivery, "open_experience_conn", unavailable)
    receipts.drain()
    assert ready.is_file()
    restarted = delivery.TransportReceipts(tmp_path, lambda: "configured")
    confirmed = []
    monkeypatch.setattr(delivery, "open_experience_conn", lambda *a, **kw: nullcontext(object()))
    monkeypatch.setattr(delivery, "confirm", lambda c, user, args, transport:
                        confirmed.append((user, args, transport)))
    restarted.drain()
    restarted.drain()
    assert len(confirmed) == 1 and not ready.exists()
    user, args, transport = confirmed[0]
    assert (user, args["session_id"], args["surface"], args["delivery_ids"], transport) == (
        "alice", "chat", "mcp", [token], True)
