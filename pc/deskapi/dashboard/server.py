import asyncio
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from ..models import REGIONS


class Dashboard:
    def __init__(self):
        self.clients = set()
        self.events = deque(maxlen=100)
        self.latest = {}

    def publish(self, kind, data):
        event = {"type": kind, "data": data}
        self.latest[kind] = data
        self.events.append(event)
        for queue in self.clients:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(event)


def create_app(dashboard: Dashboard, pipeline=None, source=None):
    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(pipeline.run()) if pipeline else None
        app.state.pipeline_task = task
        try:
            yield
        finally:
            if task:
                task.cancel()
                result = await asyncio.gather(task, return_exceptions=True)
                if isinstance(result[0], Exception):
                    print(f"Pipeline error: {result[0]}", flush=True)

    app = FastAPI(lifespan=lifespan)

    @app.get("/")
    async def index():
        return FileResponse(Path(__file__).parent / "static/index.html")

    @app.get("/health")
    async def health():
        task = getattr(app.state, "pipeline_task", None)
        failed = task is not None and task.done()
        return JSONResponse({"status": "error" if failed else "ok", "source": getattr(source, "kind", None)},
                            status_code=503 if failed else 200)

    @app.get("/state")
    async def state():
        return {"latest": dashboard.latest, "events": list(dashboard.events),
                "source": getattr(source, "kind", None)}

    @app.post("/sim/{region}")
    async def simulate(region: str):
        if source is None or source.kind != "sim":
            raise HTTPException(409, "sim source is not active")
        if region not in REGIONS:
            raise HTTPException(422, "invalid region")
        try:
            source.tap(region)
        except asyncio.QueueFull:
            raise HTTPException(429, "sim queue full")
        return {"queued": region}

    @app.websocket("/ws")
    async def websocket(socket: WebSocket):
        await socket.accept()
        queue = asyncio.Queue(maxsize=128)
        dashboard.clients.add(queue)
        async def send():
            await socket.send_json({"type": "snapshot", "data": {"latest": dashboard.latest,
                                        "events": list(dashboard.events), "source": getattr(source, "kind", None)}})
            while True:
                await socket.send_json(await queue.get())

        async def receive():
            while True:
                await socket.receive_text()

        tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
            pass
        finally:
            dashboard.clients.discard(queue)
            for task in tasks:
                task.cancel()
            # ASGI servers may cancel the request scope on disconnect. Shield
            # cleanup so neither websocket worker survives that scope.
            with anyio.CancelScope(shield=True):
                await asyncio.gather(*tasks, return_exceptions=True)

    return app
