import asyncio
from contextlib import aclosing
from dataclasses import asdict
from time import monotonic

from .grouper import SequenceStats, grouped_readings
from .gestures import GestureFSM


class Pipeline:
    def __init__(self, source, classifier, runner, config, publish, stats=None):
        self.source, self.classifier, self.runner = source, classifier, runner
        self.config, self.publish = config, publish
        self.stats = stats or SequenceStats()
        self.fsm = GestureFSM(config.tap_gap_ms, config.actions)
        self.action_tasks = set()
        self.taps = self.missing_sensors = 0

    async def _action(self, gesture):
        self.publish("gesture", asdict(gesture))
        result = await self.runner.run(gesture)
        self.publish("action", result)
        print(f"ACTION {result}", flush=True)

    def _dispatch(self, gestures):
        for gesture in gestures:
            task = asyncio.create_task(self._action(gesture))
            self.action_tasks.add(task)
            task.add_done_callback(self.action_tasks.discard)

    async def run(self):
        queue = asyncio.Queue(maxsize=1024)

        async def taps():
            try:
                async with aclosing(grouped_readings(self.source, self.config.group_window_ms, self.stats)) as stream:
                    async for tap in stream:
                        await queue.put(tap)
            except Exception as exc:
                await queue.put(exc)
            else:
                await queue.put(None)

        producer = asyncio.create_task(taps())
        try:
            while True:
                timeout = 1.
                if self.fsm.deadline is not None:
                    # A tap at the gap boundary needs time to finish its grouping window.
                    timeout = min(timeout, max(.001, self.fsm.deadline + self.config.group_window_ms / 1000 - monotonic()))
                try:
                    tap = await asyncio.wait_for(queue.get(), timeout)
                except TimeoutError:
                    self._dispatch(self.fsm.flush(monotonic() - self.config.group_window_ms / 1000))
                else:
                    if isinstance(tap, Exception):
                        raise tap
                    if tap is None:
                        self._dispatch(self.fsm.flush(float("inf")))
                        await asyncio.gather(*self.action_tasks)
                        break
                    prediction = self.classifier.predict(tap)
                    self.taps += 1
                    self.missing_sensors += 4 - sum(tap.present)
                    self.publish("tap", asdict(tap) | {"prediction": asdict(prediction)})
                    self._dispatch(self.fsm.add(prediction, tap))
                self.publish("status", dict(sensors=self.source.status, sequence=self.stats.snapshot(),
                                            taps=self.taps, missing_sensors=self.missing_sensors,
                                            missing_sensor_rate=self.missing_sensors / max(1, 4 * self.taps),
                                            queue_drops=getattr(self.source, "queue_drops", 0)))
        except Exception:
            self.publish("error", {"message": "Sensor pipeline stopped; check source connection and console."})
            raise
        finally:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
            for task in self.action_tasks:
                task.cancel()
            await asyncio.gather(*self.action_tasks, return_exceptions=True)
