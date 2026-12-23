"""Local JSONL log: one samples file per local day, one alerts file. Kept 30 days."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from pathlib import Path

SESSIONS = "sessions.json"  # what each session id has held, kept over a restart in the same boot
MAX_SESSIONS_BYTES = 1024 * 1024  # the state file is refused unparsed above this (AIM-11, AIM-12): parsing a hand-made
# file of deep nested lists or one-key objects peaks at about 52 MB at 1 MiB against about 209 MB at 4 MiB (macOS,
# Python 3.9.6 and 3.15.2), under MemoryMax=100M with the service's own about 25 MB. A real file: 1,020 bytes for 16
# session ids, about 60 bytes per id, so 1 MiB holds about 17,000 (macOS, 2026-12-22)
SAMPLE_RE = re.compile(r"^samples-(\d{4}-\d{2}-\d{2})\.jsonl$")


def default_dir(home: Path | str | None = None) -> Path:
    """<home>/.local/state/agent-io-monitor, the user's home by default; asked when needed, never at import
    (Path.home() raises RuntimeError when HOME is unset and the user has no password entry)."""
    return (Path.home() if home is None else Path(home)) / ".local" / "state" / "agent-io-monitor"


def state_dir() -> Path:
    return Path(os.environ.get("AIM_STATE") or default_dir())


class Store:
    def __init__(self, folder: Path | str) -> None:
        self.dir = Path(folder)

    def _samples(self, day: str) -> Path:
        return self.dir / f"samples-{day}.jsonl"

    def _append(self, path: Path, row: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", errors="replace") as f:  # a stray surrogate never blocks a row
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def append_sample(self, t: float, disk_delta: int, sessions: list[dict]) -> None:
        rows = [s for s in sessions if s["self"] or s["children"]]
        day = time.strftime("%Y-%m-%d", time.localtime(t))
        self._append(self._samples(day), {"t": int(t), "disk": int(disk_delta), "sessions": rows})

    def append_alert(self, row: dict) -> None:
        self._append(self.dir / "alerts.jsonl", row)

    def save_sessions(self, data: dict) -> None:
        """What each session id has held, kept over a restart: {"boot": id, "seen": {sid: [[agent, pid, start]]}};
        at a clean stop also "listed": [[pid, start, sid]], the last listing (AIM-10). Written whole to a temporary
        file readable by the owner only, then renamed over the old one."""
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / SESSIONS
        tmp = path.with_name(f".{SESSIONS}.{os.getpid()}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(self.encode_sessions(data))
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()

    @staticmethod
    def encode_sessions(data: dict) -> bytes:
        """The bytes save_sessions writes for this state."""
        return json.dumps(data, separators=(",", ":")).encode("utf-8")

    def load_sessions(self) -> dict | None:
        """The saved session state, None when there is none; ValueError when it is malformed or over
        MAX_SESSIONS_BYTES (then it is not parsed, and at most one byte past the cap is read)."""
        try:
            with open(self.dir / SESSIONS, "rb") as f:
                raw = f.read(MAX_SESSIONS_BYTES + 1)
        except FileNotFoundError:
            return None
        if len(raw) > MAX_SESSIONS_BYTES:
            raise ValueError(f"over {MAX_SESSIONS_BYTES} bytes")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValueError(str(e)) from e
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(str(e)) from e
        if not (isinstance(data, dict) and isinstance(data.get("boot"), str) and isinstance(data.get("seen"), dict)):
            raise ValueError("not a session state")
        for sid, sessions in data["seen"].items():
            if not (sid.isascii() and sid.isdigit() and len(sid) <= 10 and isinstance(sessions, list) and all(
                    isinstance(x, list) and len(x) == 3 and isinstance(x[0], str)
                    and all(type(v) is int for v in x[1:]) for x in sessions)):
                raise ValueError(f"bad entry for session id {sid!r}")
        listed = data.get("listed", [])
        if not (isinstance(listed, list) and all(
                isinstance(x, list) and len(x) == 3 and all(type(v) is int for v in x) for x in listed)):
            raise ValueError("bad last listing")
        return data

    @staticmethod
    def _lines(path: Path):
        """Parsed JSON objects of a log file; torn or foreign lines (a crash mid-write) are skipped."""
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        yield row
        except FileNotFoundError:
            return

    def _rows(self, day: str):
        """(t, disk, [(agent, bytes)]) per valid sample line."""
        for r in self._lines(self._samples(day)):
            try:
                sessions = [(str(x["agent"]), int(x["self"]) + int(x["children"])) for x in r.get("sessions", [])]
                yield int(r["t"]), int(r.get("disk", 0)), sessions
            except (KeyError, TypeError, ValueError):
                continue

    def day_total(self, day: str) -> int:
        return sum(b for _, _, sessions in self._rows(day) for _, b in sessions)

    def report(self, day: str) -> dict | None:
        agents: dict[str, int] = {}
        disk = samples = 0
        first = last = None
        for t, d, sessions in self._rows(day):
            samples += 1
            disk += d
            first = t if first is None else min(first, t)
            last = t if last is None else max(last, t)
            for agent, b in sessions:
                agents[agent] = agents.get(agent, 0) + b
        if not samples:
            return None
        return {"day": day, "agents": agents, "disk": disk, "samples": samples, "first": first, "last": last}

    def sent_state(self) -> tuple[dict, set]:
        """From the alert log: last sent time per rate session key, and the days whose daily alert was sent."""
        last: dict[tuple, float] = {}
        days: set[str] = set()
        for r in self._lines(self.dir / "alerts.jsonl"):
            if r.get("sent") is not True:
                continue
            try:
                if r.get("rule") == "rate":
                    key = (str(r["agent"]), int(r["pid"]), int(r["start"]))
                    last[key] = max(last.get(key, 0), float(r["t"]))
                elif r.get("rule") == "daily":
                    days.add(str(r["day"]))
            except (KeyError, TypeError, ValueError):
                continue
        return last, days

    def prune(self, today: str, keep_days: int = 30) -> None:
        cutoff = dt.date.fromisoformat(today) - dt.timedelta(days=keep_days)
        try:
            names = os.listdir(self.dir)
        except OSError:
            return
        for name in names:
            m = SAMPLE_RE.match(name)
            try:
                old = bool(m) and dt.date.fromisoformat(m.group(1)) < cutoff
            except ValueError:  # samples-2026-13-45.jsonl: not ours to judge
                continue
            if old:
                try:
                    os.unlink(self.dir / name)
                except OSError:
                    pass
        self._prune_alerts(time.mktime(cutoff.timetuple()))

    def _prune_alerts(self, cutoff_t: float) -> None:
        path = self.dir / "alerts.jsonl"
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return
        keep = []
        for line in lines:
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or float(row.get("t", cutoff_t)) >= cutoff_t:
                    keep.append(line)
            except (ValueError, TypeError):
                continue
        if len(keep) != len(lines):
            tmp = path.with_suffix(".tmp")
            tmp.write_text("".join(x + "\n" for x in keep), encoding="utf-8")
            os.replace(tmp, path)
