import asyncio
from contextlib import aclosing
from pathlib import Path

import numpy as np
import typer
import uvicorn

from .actions import ActionRunner
from .classifier import RegionClassifier, append_samples, read_samples, train as train_model
from .config import load_config
from .dashboard.server import Dashboard, create_app
from .grouper import SequenceStats, grouped_readings
from .models import REGIONS
from .pipeline import Pipeline
from .sources.serial import SerialSource, scan_ports
from .sources.sim import SimSource, sample_tap

app = typer.Typer(no_args_is_help=True, help="机を叩いて API を実行する DeskAPI")


def _source(config, kind=None, keyboard=False, autoplay=True, stats=None):
    kind = kind or config.source_type
    if kind == "sim":
        return SimSource(keyboard=keyboard, autoplay=autoplay)
    if kind == "serial":
        return SerialSource(config.ports, stats=stats)
    raise typer.BadParameter("source must be serial or sim; BLE is Phase 2")


def _execute(coroutine):
    try:
        return asyncio.run(coroutine)
    except (ValueError, RuntimeError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1)
    except KeyboardInterrupt:
        pass


@app.command()
def scan(config: Path | None = typer.Option(None), timeout: float = typer.Option(3., min=.1)):
    """HELLO を送るセンサーと COM ポートの対応を表示。"""
    mapping = scan_ports(load_config(config).ports, timeout)
    for port, sensor_id in sorted(mapping.items()):
        typer.echo(f"{port}: sensor_id={sensor_id}")
    if not mapping:
        typer.echo("DeskTap sensor not found")


@app.command()
def monitor(sim: bool = False, source: str | None = None, config: Path | None = None,
            limit: int = typer.Option(0, min=0), keyboard: bool = False):
    """4 センサーのピーク・欠番率・欠測率を表示。limit=0 は無制限。"""
    cfg = load_config(config)
    stats = SequenceStats()
    sensor = _source(cfg, "sim" if sim else source, keyboard, stats=stats)

    async def watch():
        count = missing = 0
        async with aclosing(grouped_readings(sensor, cfg.group_window_ms, stats)) as stream:
            async for tap in stream:
                count += 1
                missing += 4 - sum(tap.present)
                typer.echo(f"peaks={tap.peaks} present={sum(tap.present)}/4 seq_loss={stats.snapshot()['loss_rate']:.1%} missing_sensors={missing/(count*4):.1%}")
                if limit and count >= limit:
                    break
    _execute(watch())


@app.command()
def calibrate(region: str = typer.Option(...), taps: int = typer.Option(20, min=1), source: str | None = None,
              config: Path | None = None, keyboard: bool = False):
    """指定領域を叩いてラベル付きサンプルを CSV に追記。"""
    if region not in REGIONS:
        raise typer.BadParameter(f"region must be one of {REGIONS}")
    cfg = load_config(config)
    sensor = _source(cfg, source, keyboard, autoplay=False)

    async def collect():
        if sensor.kind == "sim":
            # Calibration simulation always uses the requested label.
            async def trigger():
                for _ in range(taps):
                    sensor.tap(region)
                    await asyncio.sleep(.2)
            task = asyncio.create_task(trigger()) if not keyboard else None
        else:
            task = None
        typer.echo(f"Tap {region} {taps} times (spacing >= 150 ms)")
        try:
            count = 0
            async with aclosing(grouped_readings(sensor, cfg.group_window_ms)) as stream:
                async for tap in stream:
                    append_samples(cfg.samples, [(region, tap)])
                    count += 1
                    typer.echo(f"{count}/{taps}: {tap.peaks}")
                    if count >= taps:
                        break
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    _execute(collect())


@app.command("generate-sim-data")
def generate_sim_data(taps: int = typer.Option(100, min=5), seed: int = 42,
                      dropout: float = typer.Option(0., min=0, max=1),
                      output: Path | None = None, config: Path | None = None):
    """各領域 taps 個の再現可能な sim 学習データを追記。既存データは保持。"""
    cfg = load_config(config)
    destination = output or cfg.samples
    rng = np.random.default_rng(seed)
    append_samples(destination, [(r, sample_tap(r, rng, dropout)) for r in REGIONS for _ in range(taps)])
    typer.echo(f"Generated {4*taps} samples (source=sim, seed={seed}): {destination}")


@app.command()
def train(config: Path | None = None, algorithm: str = "knn", samples: Path | None = None,
          model: Path | None = None):
    """5-fold CV・混同行列を表示して分類器を保存。"""
    cfg = load_config(config)
    try:
        classifier, report = train_model(read_samples(samples or cfg.samples), algorithm, cfg.min_confidence)
        classifier.save(model or cfg.model)
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc))
    typer.echo(f"5-fold CV accuracy: {report.accuracy:.2%} ({report.samples} samples, sources={','.join(report.sources)})")
    typer.echo("Confusion matrix (rows=true, columns=predicted): " + ", ".join(REGIONS))
    typer.echo(str(report.matrix))
    typer.echo(f"Model saved: {model or cfg.model}")


@app.command()
def run(source: str | None = None, dry_run: bool = False,
        port: int = typer.Option(8000, min=1, max=65535), config: Path | None = None,
        keyboard: bool = False):
    """パイプラインとローカル Web ダッシュボードを起動。Ctrl+C で終了。"""
    cfg = load_config(config)
    if not cfg.model.exists():
        raise typer.BadParameter("Model missing. Run generate-sim-data and train, or calibrate and train first.")
    classifier = RegionClassifier.load(cfg.model, cfg.min_confidence)
    stats = SequenceStats()
    sensor = _source(cfg, source, keyboard, stats=stats)
    dashboard = Dashboard()
    dashboard.publish("status", dict(sensors=sensor.status, sequence=stats.snapshot(), taps=0,
                                     missing_sensors=0, missing_sensor_rate=0, queue_drops=0))
    pipeline = Pipeline(sensor, classifier, ActionRunner(cfg.actions, dry_run), cfg, dashboard.publish, stats)
    typer.echo(f"Dashboard: http://127.0.0.1:{port} source={sensor.kind} dry_run={dry_run}")
    if keyboard:
        typer.echo("Keys 1/2/3/4 = top_left/top_right/bottom_left/bottom_right (Unix: Enter).")
    uvicorn.run(create_app(dashboard, pipeline, sensor), host="127.0.0.1", port=port)


if __name__ == "__main__":
    app()
