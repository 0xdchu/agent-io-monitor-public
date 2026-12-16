"""Alert text (Vietnamese, for the owner) and delivery through the CoS Telegram sender."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from agent_io_monitor.rules import Alert

DEFAULT_SENDER = str(Path.home() / ".local" / "bin" / "cos-tg-send")
MAX_FILES = 5


def sender_path() -> str:
    return os.environ.get("AIM_SEND") or DEFAULT_SENDER


def human(n: float) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.1f} GB"
    return f"{n / 1e6:.0f} MB"


def format_rate(a: Alert, cwd: str, files: list[str]) -> str:
    agent, pid, _ = a.key
    lines = [
        f"⚠ agent-io-monitor: {agent} (pid {pid}) đang ghi ổ đĩa {a.rate_bph / 1e9:.1f} GB/h "
        f"trong 15 phút qua ({human(a.bytes)}).",
        f"Thư mục: {cwd}",
        f"Tự agent ghi: {human(a.self_bytes)}; các tiến trình nó chạy: {human(a.children_bytes)}.",
    ]
    if files:
        lines.append("File đang mở để ghi:")
        lines += [f"- {f}" for f in files[:MAX_FILES]]
        if len(files) > MAX_FILES:
            lines.append(f"- … và {len(files) - MAX_FILES} file khác")
    lines.append("Xem thêm: python3 -m agent_io_monitor report")
    return "\n".join(lines)


def format_daily(a: Alert, day: str, top: list[tuple[str, int]], limit: float = 50e9) -> str:
    lines = [f"⚠ agent-io-monitor: các agent đã ghi {human(a.bytes)} xuống ổ đĩa trong ngày {day} "
             f"(ngưỡng {human(limit)}/ngày)."]
    lines += [f"- {agent}: {human(b)}" for agent, b in top[:5]]
    return "\n".join(lines)


def send(text: str, sender: str | None = None, run=subprocess.run) -> tuple[bool, str | None]:
    sender = sender or sender_path()
    try:
        p = run([sender, "-"], input=text, text=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError, ValueError) as e:  # ValueError: text that cannot be encoded
        return False, f"{type(e).__name__}: {e}"[:300]
    if p.returncode != 0:
        return False, f"exit {p.returncode}: {(p.stderr or '').strip()[-300:]}"
    return True, None
