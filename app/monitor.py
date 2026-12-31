from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any

from .db import add_monitor_sample
from .metrics import overview


class Monitor:
    def __init__(self, interval: int = 5, points: int = 60):
        self.interval = interval
        self.points = points
        self.history: deque[dict[str, Any]] = deque(maxlen=points)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def sample(self) -> dict[str, Any]:
        data = overview()
        point = {
            "t": data["time"],
            "cpu": data["cpu"]["usage"],
            "mem": data["memory"]["percent"],
            "rx": data["network"]["rx_speed"],
            "tx": data["network"]["tx_speed"],
        }
        self.history.append(point)
        add_monitor_sample(point["cpu"], point["mem"], point["rx"], point["tx"])
        return data

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.sample()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="panel-monitor")
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.sample()
            except Exception:
                # Sampling must never kill the server; the next tick can retry.
                pass

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> dict[str, Any]:
        return {"current": overview(), "history": list(self.history)}
