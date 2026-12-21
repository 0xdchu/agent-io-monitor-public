"""Hint lines for a rate alert: what the writes most likely are and what to do.

Known agent bugs are matched by the path of a file the session holds open for writing, never by watching the writes.
Each entry names its public source; add one only with such a source.
"""
from __future__ import annotations

import math
import re

HOURS_PER_YEAR = 365 * 24
SHARE = 0.8  # a side that wrote at least this share of the window's bytes is named

# (agents it applies to, or None for any; pattern on the file path; line)
KNOWN_BUGS = (
    # openai/codex#28224 (closed 2026-07-12; the first fix in 0.143.0, the rest in 0.145.0; see
    # evidence/2026-12-17-aim-20/codex-28224.txt): TRACE-level logs written continuously into ~/.codex/logs_<n>.sqlite
    (None, re.compile(r"(^|/)\.codex/logs_[^/]*\.sqlite(-wal|-shm)?$"),
     "Known Codex bug: TRACE logs written continuously to ~/.codex/logs_*.sqlite (openai/codex#28224, closed "
     "07/2026). Update Codex to 0.145.0 or later; until then, quit Codex when you are not using it."),
    # Antigravity (Dec 2026): a background task's task-*.log truncated and rewritten in full about once a second while
    # the command prints output; https://discuss.ai.google.dev/t/bug-language-server-causes-extreme-disk-writes-when-
    # terminal-commands-emit-frequent-r-progress-updates/178195
    (("agy", "antigravity"), re.compile(r"(^|/)task-[^/]*\.log$"),
     "Known Antigravity bug: task-*.log is rewritten in full every second while a background command prints output "
     "(a progress bar). Stop that background command or update Antigravity."),
)

BUILD = "Mostly the processes the agent started (build, install, tests): usually normal, not an agent bug."
OWN = "Mostly the agent itself: check its logs and caches (log level, files that keep growing)."


def known_bugs(agent: str, files: list[str]) -> list[str]:
    """The line of each known bug that one of `files` matches, in table order, each once."""
    return [line for agents, pattern, line in KNOWN_BUGS
            if (agents is None or agent in agents) and any(pattern.search(f) for f in files)]


def yearly(rate_bph: float, tbw: float | None) -> str:
    tb_year = rate_bph * HOURS_PER_YEAR / 1e12
    line = f"At this rate: about {tb_year:.1f} TB/year"
    if tbw:
        line += f", {100 * tb_year / tbw:.1f}% of the drive's {tbw:g} TBW endurance per year"
    return line + "."


def lines(agent: str, files: list[str], self_bytes: int, children_bytes: int, rate_bph: float,
          tbw: float | None = None) -> list[str]:
    """At most three lines, in this order: the known bugs matched (two at most); the line naming the side that wrote
    at least 80% of the window's bytes, when fewer than two known bugs matched; the yearly volume at `rate_bph`, with
    the share of `tbw` (the drive's rated TB written) when given."""
    out = known_bugs(agent, files)
    total = self_bytes + children_bytes
    if len(out) < 2 and total > 0:
        if children_bytes >= SHARE * total:
            out.append(BUILD)
        elif self_bytes >= SHARE * total:
            out.append(OWN)
    out.append(yearly(rate_bph, tbw))
    return out


def tbw_from(env) -> float | None:
    """AIM_SSD_TBW (the drive's rated endurance, TB written) when it is a positive finite number, else None."""
    try:
        v = float((env.get("AIM_SSD_TBW") or "").strip())
    except ValueError:
        return None
    return v if v > 0 and math.isfinite(v) else None
