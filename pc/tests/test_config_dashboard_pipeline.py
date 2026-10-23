import asyncio

from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest
from typer.testing import CliRunner

from deskapi.actions import ActionRunner
from deskapi.classifier import train
from deskapi.cli import app
from deskapi.config import Config, load_config
from deskapi.dashboard.server import Dashboard, create_app
from deskapi.models import REGIONS
from deskapi.pipeline import Pipeline
from deskapi.sources.sim import SimSource, sample_tap


def test_config_env_paths_and_binding_validation(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_HOOK", raising=False)
    (tmp_path / ".env").write_text("TEST_HOOK=https://example.test/hook\n", encoding="utf-8")
    path = tmp_path / "config.yaml"
    path.write_text("actions:\n  - when: {region: top_left, taps: 1}\n    type: webhook\n    url: ${TEST_HOOK}\n", encoding="utf-8")
    cfg = load_config(path)
    assert cfg.actions[0]["url"] == "https://example.test/hook"
    assert cfg.model == tmp_path / "data/model.joblib"
    path.write_text("gesture: {group_window_ms: 500, tap_gap_ms: 400}", encoding="utf-8")
    with pytest.raises(ValueError, match="less than"):
        load_config(path)
    path.write_text("actions: [{when: {region: top_left, taps: 0}, type: webhook}]", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid action"):
        load_config(path)


def test_dashboard_websocket_snapshot_updates_and_cleanup():
    dashboard = Dashboard()
    source = SimSource(autoplay=False)
    dashboard.publish("status", {"sensors": source.status})
    with TestClient(create_app(dashboard, source=source)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/health").json()["status"] == "ok"
        assert client.post("/sim/bogus").status_code == 422
        assert client.post("/sim/top_left").status_code == 200
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "snapshot"
            assert len(dashboard.clients) == 1
            client.portal.call(dashboard.publish, "action", {"status": "dry-run"})
            assert ws.receive_json() == {"type": "action", "data": {"status": "dry-run"}}
        assert len(dashboard.clients) == 0
        assert client.get("/state").json()["source"] == "sim"
    with TestClient(create_app(Dashboard())) as client:
        assert client.post("/sim/top_left").status_code == 409


async def test_end_to_end_sim_double_triple_and_nonblocking_actions():
    rng = np.random.default_rng(42)
    classifier, _ = train([(r, sample_tap(r, rng)) for r in REGIONS for _ in range(30)])
    actions = [dict(when={"region": r, "taps": n}, type="webhook", url="https://example.test")
               for r, n in [("top_left", 2), ("bottom_right", 3), ("top_right", 1)]]
    cfg = Config(tap_gap_ms=300, actions=actions)
    source = SimSource(autoplay=False)
    events = []
    completed = asyncio.Event()

    def publish(kind, data):
        events.append((kind, data))
        if sum(k == "action" for k, _ in events) == 3:
            completed.set()

    def forbidden(request):
        pytest.fail("integration dry-run sent HTTP")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        pipeline = Pipeline(source, classifier, ActionRunner(actions, True, client), cfg, publish)
        task = asyncio.create_task(pipeline.run())
        try:
            for region, count in [("top_left", 2), ("bottom_right", 3), ("top_right", 1)]:
                for _ in range(count):
                    source.tap(region)
                    await asyncio.sleep(.16)
                await asyncio.sleep(.4)
            await asyncio.wait_for(completed.wait(), 3)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert [(d["region"], d["count"]) for k, d in events if k == "gesture"] == [("top_left", 2), ("bottom_right", 3), ("top_right", 1)]
    assert all(d["status"] == "dry-run" for k, d in events if k == "action")
    assert len([1 for k, _ in events if k == "tap"]) == 6


async def test_slow_mock_http_does_not_block_next_tap():
    from deskapi.models import Prediction

    class Classifier:
        def predict(self, tap):
            return Prediction("top_left", 1.)

    source = SimSource(autoplay=False)
    started, release, second = asyncio.Event(), asyncio.Event(), asyncio.Event()
    seen = []

    async def slow(request):
        started.set()
        await release.wait()
        return httpx.Response(204)

    def publish(kind, data):
        if kind == "tap":
            seen.append(data)
            if len(seen) == 2:
                second.set()

    actions = [dict(when={"region": "top_left", "taps": 1}, type="webhook", url="https://example.test")]
    async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
        pipeline = Pipeline(source, Classifier(), ActionRunner(actions, client=client), Config(actions=actions), publish)
        task = asyncio.create_task(pipeline.run())
        try:
            source.tap("top_left")
            await asyncio.wait_for(started.wait(), 2)
            source.tap("top_left")
            await asyncio.wait_for(second.wait(), 2)
            assert not release.is_set()
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def test_cli_generate_train_monitor_and_calibrate(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("source: {type: sim}\n", encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(app, ["generate-sim-data", "--taps", "20", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["train", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "CV accuracy:" in result.output
    assert (tmp_path / "data/model.joblib").exists()
    result = runner.invoke(app, ["monitor", "--sim", "--limit", "1", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "present=4/4" in result.output
    result = runner.invoke(app, ["calibrate", "--region", "bottom_left", "--taps", "2", "--source", "sim", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "2/2" in result.output
