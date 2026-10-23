import json

import httpx
import pytest

from deskapi.actions import ActionRunner
from deskapi.models import Gesture

WHEN = {"region": "top_left", "taps": 1}
GESTURE = Gesture("top_left", 1, 0)


@pytest.mark.parametrize("kind", ["slack_webhook", "github_dispatch", "webhook"])
async def test_request_contents(kind, monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://slack.test/private")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(204)

    action = dict(when=WHEN, type=kind, text="休憩", repo="owner/repo", workflow="deploy.yml",
                  ref="main", inputs={"mode": "test"}, url="https://custom.test/hook",
                  method="PATCH", json={"ok": True}, headers={"X-Test": "yes"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result = await ActionRunner([action], client=client).run(GESTURE)
    assert result["status"] == "ok"
    [request] = requests
    payload = json.loads(request.content)
    if kind == "slack_webhook":
        assert str(request.url) == "https://slack.test/private"
        assert request.method == "POST"
        assert payload == {"text": "休憩"}
    elif kind == "github_dispatch":
        assert request.url.path == "/repos/owner/repo/actions/workflows/deploy.yml/dispatches"
        assert request.method == "POST"
        assert request.headers["authorization"] == "Bearer secret-token"
        assert payload == {"ref": "main", "inputs": {"mode": "test"}}
    else:
        assert request.method == "PATCH"
        assert request.headers["X-Test"] == "yes"
        assert payload == {"ok": True}


async def test_dry_run_never_requests_even_without_credentials(monkeypatch):
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)

    def forbidden(request):
        pytest.fail("dry-run sent a request")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        runner = ActionRunner([dict(when=WHEN, type="slack_webhook")], True, client)
        assert (await runner.run(GESTURE))["status"] == "dry-run"
        assert (await runner.run(Gesture("top_left", 2, 0)))["status"] == "unmapped"


@pytest.mark.parametrize("failure", ["http", "timeout", "config"])
async def test_failures_do_not_leak_secrets(failure):
    def handler(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("secret-url", request=request)
        return httpx.Response(500, text="private-response")

    action = dict(when=WHEN, type="webhook", url="${SECRET}" if failure == "config" else "https://example.test/secret-url")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await ActionRunner([action], client=client).run(GESTURE)
    assert result["status"] == "error"
    assert "secret" not in str(result).lower()
    assert "private-response" not in str(result)
