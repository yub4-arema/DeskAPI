import os
from urllib.parse import quote, urlsplit

import httpx

from .models import Gesture


class ActionRunner:
    def __init__(self, actions, dry_run=False, client: httpx.AsyncClient | None = None):
        self.actions, self.dry_run = actions, dry_run
        self.client = client

    async def run(self, gesture: Gesture):
        action = next((a for a in self.actions if a["when"] ==
                       {"region": gesture.region, "taps": gesture.count}), None)
        result = dict(region=gesture.region, count=gesture.count,
                      type=action["type"] if action else None)
        if action is None:
            return result | {"status": "unmapped"}
        if self.dry_run:
            # No client is even constructed; absent credentials are fine for a demo.
            return result | {"status": "dry-run"}
        try:
            method, url, kwargs = self._request(action)
            if self.client is None:
                async with httpx.AsyncClient(timeout=10., follow_redirects=False) as client:
                    response = await client.request(method, url, **kwargs)
            else:
                response = await self.client.request(method, url, timeout=10., **kwargs)
            response.raise_for_status()
            return result | {"status": "ok", "http_status": response.status_code}
        except (ValueError, KeyError):
            return result | {"status": "error", "error": "invalid action configuration or missing credential"}
        except httpx.HTTPStatusError as exc:
            return result | {"status": "error", "http_status": exc.response.status_code, "error": "HTTP error"}
        except httpx.RequestError:
            # Exception text/URLs can contain webhook secrets, so never expose them.
            return result | {"status": "error", "error": "network request failed"}

    @staticmethod
    def _request(action):
        kind = action["type"]
        if kind == "slack_webhook":
            method, url = "POST", os.environ.get("SLACK_WEBHOOK_URL", "")
            kwargs = {"json": {"text": action.get("text", "")}}
        elif kind == "github_dispatch":
            token = os.environ.get("GITHUB_TOKEN")
            if not token:
                raise ValueError("missing token")
            owner, repo = action["repo"].split("/")
            workflow = quote(action["workflow"], safe="")
            url = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/actions/workflows/{workflow}/dispatches"
            method = "POST"
            payload = {"ref": action.get("ref", "main")}
            if "inputs" in action:
                payload["inputs"] = action["inputs"]
            kwargs = {"json": payload, "headers": {
                "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"}}
        elif kind == "webhook":
            method, url = action.get("method", "POST").upper(), action["url"]
            kwargs = {}
            if "json" in action:
                kwargs["json"] = action["json"]
            if "headers" in action:
                kwargs["headers"] = action["headers"]
        else:
            raise ValueError("unsupported action")
        if "${" in url or urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
            raise ValueError("missing URL")
        return method, url, kwargs
