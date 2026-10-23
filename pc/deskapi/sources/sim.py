import asyncio
import os
import select
import sys
from time import monotonic

import numpy as np

from ..models import REGIONS, SensorReading, TapEvent

# Cross-coupling matters: the nearest sensor need not be the strongest.
PROFILES = np.array([[900, 420, 300, 180], [600, 1000, 200, 360],
                     [480, 260, 1050, 430], [220, 500, 540, 950]], dtype=float)


def sample_tap(region: str, rng: np.random.Generator, dropout=0., noise=.06) -> TapEvent:
    strength = rng.uniform(.55, 1.6)
    peaks = np.clip(PROFILES[REGIONS.index(region)] * strength *
                    rng.normal(1, noise, 4), 1, 4095).astype(int)
    energies = np.clip(peaks.astype(float) ** 2 * rng.uniform(.008, .014, 4), 1, 65535).astype(int)
    present = rng.random(4) >= dropout
    return TapEvent(tuple(int(v) for v in peaks * present),
                    tuple(int(v) for v in energies * present), monotonic(), "sim",
                    tuple(bool(v) for v in present))


class SimSource:
    kind = "sim"

    def __init__(self, seed=42, dropout=0., noise=.06, keyboard=False, autoplay=True):
        if not 0 <= dropout <= 1 or noise < 0:
            raise ValueError("dropout must be 0..1 and noise nonnegative")
        self.rng = np.random.default_rng(seed)
        self.dropout, self.noise = dropout, noise
        self.keyboard, self.autoplay = keyboard, autoplay and not keyboard
        self.commands: asyncio.Queue[str] = asyncio.Queue(maxsize=128)
        self.status = {i: "connected" for i in range(4)}
        self.sequences = [0] * 4

    def tap(self, region):
        if region not in REGIONS:
            raise ValueError("unknown region")
        self.commands.put_nowait(region)

    async def _keyboard(self):
        # No blocking input worker is left behind on Ctrl+C.
        while True:
            key = ""
            if os.name == "nt":
                import msvcrt
                if msvcrt.kbhit():
                    key = msvcrt.getwch()
            elif select.select([sys.stdin], [], [], 0)[0]:
                key = sys.stdin.readline().strip()
            if key in ("1", "2", "3", "4"):
                self.tap(REGIONS[int(key) - 1])
            await asyncio.sleep(.01)

    async def _demo(self):
        await asyncio.sleep(.2)
        while True:
            for region, count in ((REGIONS[0], 1), (REGIONS[0], 2),
                                  (REGIONS[1], 1), (REGIONS[2], 1), (REGIONS[3], 3)):
                for _ in range(count):
                    self.tap(region)
                    await asyncio.sleep(.2)
                await asyncio.sleep(.8)

    async def readings(self):
        tasks = []
        if self.keyboard:
            tasks.append(asyncio.create_task(self._keyboard()))
        if self.autoplay:
            tasks.append(asyncio.create_task(self._demo()))
        try:
            while True:
                region = await self.commands.get()
                tap = sample_tap(region, self.rng, self.dropout, self.noise)
                # Emit one USB-like batch. Windows timer resolution can stretch
                # four sub-ms sleeps beyond the entire 40 ms grouping window.
                await asyncio.sleep(float(self.rng.uniform(.001, .004)))
                for i in self.rng.permutation(4):
                    i = int(i)
                    seq = self.sequences[i]
                    self.sequences[i] = (seq + 1) % 65536
                    if tap.present[i]:
                        yield SensorReading(i, seq, int(monotonic() * 1000) & 0xFFFFFFFF,
                                            tap.peaks[i], tap.energies[i])
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
