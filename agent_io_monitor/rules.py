"""Alert rules: one session writing too fast, and all agents writing too much in one day.

Changing a default here is an owner decision; the README lists the defaults.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from agent_io_monitor.attribution import Delta, SKey

THRESHOLD_BPH = 2e9  # bytes per hour, one session
WINDOW_S = 15 * 60
REPEAT_S = 6 * 3600
DAILY_LIMIT = 50e9  # bytes per local day, all agents


def local_day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


@dataclass(frozen=True)
class Alert:
    rule: str  # "rate" or "daily"
    key: SKey | None
    bytes: int
    rate_bph: float
    self_bytes: int
    children_bytes: int
    day: str | None = None


class Evaluator:
    def __init__(self, threshold_bph: float = THRESHOLD_BPH, window_s: int = WINDOW_S, repeat_s: int = REPEAT_S,
                 daily_limit: float = DAILY_LIMIT, day_fn: Callable[[float], str] = local_day,
                 day_base: dict[str, int] | None = None, last_sent: dict[SKey, float] | None = None,
                 daily_sent_for: str | None = None) -> None:
        self.threshold_bph = threshold_bph
        self.window_s = window_s
        self.repeat_s = repeat_s
        self.daily_limit = daily_limit
        self.day_fn = day_fn
        self.day_base = dict(day_base or {})
        self.history: dict[SKey, deque] = {}
        self.last_sent: dict[SKey, float] = dict(last_sent or {})  # restored from the alert log on start
        self.day = None
        self.day_total = 0
        self.daily_sent_for: str | None = daily_sent_for

    def feed(self, t0: float, t1: float, deltas: dict[SKey, Delta],
             m0: float | None = None, m1: float | None = None) -> list[Alert]:
        """Deltas cover (t0, t1] in wall time, (m0, m1] on a steady clock when given (the service uses the boot
        clock, which counts suspend). The rate window uses the steady times, so a wall-clock step neither delays
        nor brings forward an alert; repeats and the day
        use wall time, since they are restored from the log after a restart. Returns the alerts due now; call
        mark_sent for each one delivered."""
        if m0 is None or m1 is None:
            m0, m1 = t0, t1
        due: list[Alert] = []
        for k in [k for k in self.history if k not in deltas]:  # session ended
            del self.history[k]
            self.last_sent.pop(k, None)
        for k, d in deltas.items():
            h = self.history.setdefault(k, deque())
            h.append((m0, d.self_bytes, d.children_bytes))
            # keep the shortest run of samples that still spans the window, and divide by its real length
            while len(h) > 1 and m1 - h[1][0] >= self.window_s:
                h.popleft()
            span = m1 - h[0][0]
            if span < self.window_s:
                continue
            own = sum(x[1] for x in h)
            kids = sum(x[2] for x in h)
            rate = (own + kids) * 3600 / span
            if rate < self.threshold_bph:
                continue
            last = self.last_sent.get(k)
            if last is not None and t1 - last < self.repeat_s:
                continue
            due.append(Alert("rate", k, own + kids, rate, own, kids))

        day = self.day_fn(t1)
        if day != self.day:
            self.day = day
            self.day_total = self.day_base.get(day, 0)
        self.day_total += sum(d.total for d in deltas.values())
        if self.day_total >= self.daily_limit and self.daily_sent_for != day:
            due.append(Alert("daily", None, self.day_total, 0.0, 0, 0, day=day))
        return due

    def mark_sent(self, alert: Alert, t: float) -> None:
        if alert.rule == "rate" and alert.key is not None:
            self.last_sent[alert.key] = t
        elif alert.rule == "daily":
            self.daily_sent_for = alert.day
