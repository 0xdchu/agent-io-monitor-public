"""Alert text and delivery through a sender program (`<sender> -`, the text on stdin)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from agent_io_monitor import hints
from agent_io_monitor.rules import Alert

BUNDLED = Path(__file__).resolve().parent.parent / "senders"
MAX_FILES = 5
NO_SENDER = "no sender: set AIM_SEND to a sender program (README, Senders)"


def resolve_sender(env=None, home: Path | None = None, which=None,
                   platform: str | None = None) -> tuple[str | None, str]:
    """(sender path or None, why): AIM_SEND when set; else the owner's ~/.local/bin/cos-tg-send when it exists;
    else the bundled desktop sender: on macOS with osascript (before a Homebrew notify-send, which has no D-Bus
    there and is not on the launchd agent's PATH), else when notify-send is on the PATH; else none."""
    env = os.environ if env is None else env
    which = shutil.which if which is None else which  # looked up now, so a patched shutil.which is used
    if env.get("AIM_SEND"):
        return env["AIM_SEND"], "AIM_SEND"
    try:
        cos = (Path.home() if home is None else Path(home)) / ".local" / "bin" / "cos-tg-send"
        found = cos.is_file()
    except (OSError, RuntimeError, KeyError):  # ~/.local not searchable, or no home folder at all: counts as absent
        found = False
    if found:
        return str(cos), "cos-tg-send found"
    mac = (sys.platform if platform is None else platform) == "darwin"
    if mac and which("osascript"):
        return str(BUNDLED / "aim-desktop-send"), "desktop popup (osascript found)"
    if which("notify-send"):
        return str(BUNDLED / "aim-desktop-send"), "desktop popup (notify-send found)"
    if mac:
        return None, "no AIM_SEND, no cos-tg-send, no osascript"
    return None, "no AIM_SEND, no cos-tg-send, no notify-send"


def human(n: float) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.1f} GB"
    return f"{n / 1e6:.0f} MB"


def format_rate(a: Alert, cwd: str, files: list[str], env=None, drive: str | None = None) -> str:
    agent, pid, _ = a.key
    lines = [
        f"⚠ agent-io-monitor: {agent} (pid {pid}) is writing {a.rate_bph / 1e9:.1f} GB/h to disk "
        f"over the last 15 minutes ({human(a.bytes)}).",
        f"Folder: {cwd}",
        f"Written by the agent itself: {human(a.self_bytes)}; by the processes it started: "
        f"{human(a.children_bytes)}.",
    ]
    if files:
        lines.append("Files open for writing:")
        lines += [f"- {f}" for f in files[:MAX_FILES]]
        if len(files) > MAX_FILES:
            lines.append(f"- … and {len(files) - MAX_FILES} more")
    tbw = hints.tbw_from(os.environ if env is None else env)
    lines += hints.lines(agent, files, a.self_bytes, a.children_bytes, a.rate_bph, tbw)
    if drive:
        lines.append(drive)  # the drive's SMART figures (AIM-28)
    lines.append("More: python3 -m agent_io_monitor report")
    return "\n".join(lines)


def format_daily(a: Alert, day: str, top: list[tuple[str, int]], limit: float = 50e9,
                 drive: str | None = None) -> str:
    lines = [f"⚠ agent-io-monitor: agents wrote {human(a.bytes)} to disk on {day} "
             f"(limit {human(limit)}/day)."]
    lines += [f"- {agent}: {human(b)}" for agent, b in top[:5]]
    if drive:
        lines.append(drive)  # the drive's SMART figures (AIM-28)
    return "\n".join(lines)


def send(text: str, sender: str | None = None, run=subprocess.run) -> tuple[bool, str | None]:
    if not sender:
        sender, _ = resolve_sender()
    if not sender:
        return False, NO_SENDER
    try:
        p = run([sender, "-"], input=text, text=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError, ValueError) as e:  # ValueError: text that cannot be encoded
        return False, f"{type(e).__name__}: {e}"[:300]
    if p.returncode != 0:
        return False, f"exit {p.returncode}: {(p.stderr or '').strip()[-300:]}"
    return True, None
