"""Write the brand SVGs into <repo>/assets: python3 assets/make_assets.py . (PNGs: render the SVGs with a headless browser at their own size; the logo at 512 px). Three colours only: navy, amber, mist."""
import sys
from pathlib import Path

INK, AMBER, MIST = "#14213D", "#FCA311", "#E5E5E5"
FONT = "Inter, 'Segoe UI', 'Helvetica Neue', Arial, 'Noto Sans', sans-serif"
MONO = "'JetBrains Mono', SFMono-Regular, Menlo, Consolas, 'DejaVu Sans Mono', monospace"
OUT = Path(sys.argv[1]) / "assets"
_ids = [0]


def uid(p):
    _ids[0] += 1
    return f"{p}{_ids[0]}"


def svg(w, h, body, label):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'role="img" aria-label="{label}">\n<title>{label}</title>\n{body}\n</svg>\n')


def text(x, y, s, size, fill, weight=400, anchor="start", family=FONT):
    return (f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
            f'fill="{fill}" text-anchor="{anchor}" xml:space="preserve">{s}</text>')


def logo(x, y, size, ring=False):
    s = size / 256
    edge = f' stroke="{MIST}" stroke-width="{2 / s:.1f}"' if ring else ""
    a, b = uid("a"), uid("b")
    return f'''<g transform="translate({x} {y}) scale({s})">
  <defs><clipPath id="{a}"><rect width="256" height="100"/></clipPath><clipPath id="{b}"><rect y="100" width="256" height="156"/></clipPath></defs>
  <rect width="256" height="256" rx="56" fill="{INK}"{edge}/>
  <g fill="{MIST}"><rect x="44" y="196" width="28" height="16" rx="4"/><rect x="80" y="196" width="28" height="16" rx="4"/><rect x="116" y="196" width="28" height="16" rx="4"/><rect x="152" y="196" width="28" height="16" rx="4"/></g>
  <rect x="188" y="196" width="24" height="16" rx="4" fill="{AMBER}"/>
  <line x1="40" y1="100" x2="216" y2="100" stroke="{AMBER}" stroke-width="6" stroke-linecap="round" stroke-dasharray="2 14"/>
  <g fill="none" stroke-width="14" stroke-linecap="round" stroke-linejoin="round">
    <polyline clip-path="url(#{b})" stroke="{MIST}" points="40,160 70,160 88,138 106,156 128,52 150,156 168,132 186,160 216,160"/>
    <polyline clip-path="url(#{a})" stroke="{AMBER}" points="40,160 70,160 88,138 106,156 128,52 150,156 168,132 186,160 216,160"/>
  </g>
</g>'''


def rate_chart(x, y, w, h, fg, label_fill, window=True, width=6):
    """A write-rate line that turns amber above the 2 GB/h threshold; points in a 0..1 box."""
    pts = [(0, .90), (.07, .86), (.14, .92), (.21, .83), (.28, .88), (.36, .76), (.44, .80), (.52, .55),
           (.58, .30), (.64, .36), (.70, .24), (.76, .32), (.82, .20), (.88, .28), (.94, .18), (1, .24)]
    ty = y + h * .42
    p = " ".join(f"{x + px * w:.0f},{y + py * h:.0f}" for px, py in pts)
    a, b = uid("ca"), uid("cb")
    out = [f'<defs><clipPath id="{a}"><rect x="{x - 10}" y="{y - 20}" width="{w + 20}" height="{ty - y + 20}"/></clipPath>'
           f'<clipPath id="{b}"><rect x="{x - 10}" y="{ty}" width="{w + 20}" height="{h}"/></clipPath></defs>',
           f'<line x1="{x}" y1="{y + h}" x2="{x + w}" y2="{y + h}" stroke="{fg}" stroke-width="2"/>']
    if window:
        wx = x + w * .62
        out += [f'<rect x="{wx:.0f}" y="{y - 6}" width="{x + w - wx:.0f}" height="{h + 6}" rx="10" fill="none" '
                f'stroke="{fg}" stroke-width="2" stroke-dasharray="6 8"/>',
                text(f"{(wx + x + w) / 2:.0f}", y + h + 34, "15-min average", 18, fg, 600, "middle")]
    out += [f'<line x1="{x}" y1="{ty:.0f}" x2="{x + w}" y2="{ty:.0f}" stroke="{AMBER}" stroke-width="3" '
            f'stroke-dasharray="3 9" stroke-linecap="round"/>',
            text(x, f"{ty - 12:.0f}", "2 GB/h", 18, label_fill, 700),
            f'<g fill="none" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round">'
            f'<polyline clip-path="url(#{b})" stroke="{fg}" points="{p}"/>'
            f'<polyline clip-path="url(#{a})" stroke="{AMBER}" points="{p}"/></g>']
    return "\n".join(out)


def warn(x, y, s=26):
    return (f'<g transform="translate({x} {y})"><path d="M{s / 2} 0 L{s} {s * .9} L0 {s * .9} Z" fill="{AMBER}" '
            f'stroke="{AMBER}" stroke-width="3" stroke-linejoin="round"/>'
            f'<rect x="{s / 2 - 1.75}" y="{s * .28}" width="3.5" height="{s * .34}" rx="1.5" fill="{INK}"/>'
            f'<circle cx="{s / 2}" cy="{s * .75}" r="2.2" fill="{INK}"/></g>')


def alert_card(x, y, w, card, ink, sub="pid 41873 · ~/work/app · 5 files open for writing"):
    return "\n".join([
        f'<rect x="{x}" y="{y}" width="{w}" height="86" rx="16" fill="{card}"/>',
        warn(x + 22, y + 20),
        text(x + 62, y + 40, "claude is writing 3.4 GB/h", 22, ink, 700),
        text(x + 62, y + 68, sub, 16, ink, 400),
    ])


def banner(name, bg, fg, card, card_ink, w=1280, h=640):
    lx = 80
    hi = (f'<tspan fill="{AMBER}" font-weight="800">too much</tspan>' if bg == INK
          else f'<tspan font-weight="800" text-decoration="underline" text-decoration-color="{AMBER}">too much</tspan>')
    bullets = ["Counts each agent session, children included", "Telegram alert at 2 GB/h over 15 minutes",
               "Read-only: /proc and /sys, stdlib Python"]
    body = [f'<rect width="{w}" height="{h}" fill="{bg}"/>', logo(lx, 80, 112, ring=bg == INK),
            text(lx, 285, "agent-io-monitor", 66, fg, 800),
            text(lx, 345, "Alert early when an AI coding agent", 31, fg, 500),
            text(lx, 391, f"writes {hi} to your SSD.", 31, fg, 500)]
    for i, b in enumerate(bullets):
        yy = 468 + i * 42
        body += [f'<circle cx="{lx + 7}" cy="{yy - 7}" r="7" fill="{AMBER}"/>', text(lx + 28, yy, b, 22, fg, 500)]
    body += [f'<rect x="700" y="72" width="500" height="496" rx="28" fill="none" stroke="{fg}" stroke-width="2"/>',
             alert_card(730, 102, 440, card, card_ink),
             rate_chart(740, 262, 420, 230, fg, fg if bg == MIST else AMBER)]
    (OUT / name).write_text(svg(w, h, "\n".join(body), "agent-io-monitor: alert early when an AI coding agent writes too much to your SSD"))


def wide():
    w, h = 1500, 500
    body = [f'<rect width="{w}" height="{h}" fill="{INK}"/>', logo(90, 90, 120, ring=True),
            text(90, 300, "agent-io-monitor", 64, MIST, 800),
            text(90, 352, "Alert early when an AI coding agent", 28, MIST, 500),
            text(90, 392, f'writes <tspan fill="{AMBER}" font-weight="800">too much</tspan> to your SSD.', 28, MIST, 500),
            rate_chart(900, 150, 500, 210, MIST, AMBER, window=True, width=7)]
    (OUT / "banner-wide.svg").write_text(svg(w, h, "\n".join(body), "agent-io-monitor banner"))


def frame(n, title, sub, inner, w=1200, h=520):
    return svg(w, h, "\n".join([
        f'<rect width="{w}" height="{h}" rx="24" fill="{INK}"/>',
        f'<circle cx="70" cy="66" r="22" fill="{AMBER}"/>', text(70, 74, str(n), 22, INK, 800, "middle"),
        text(108, 76, title, 32, MIST, 800), text(108, 112, sub, 19, MIST, 400), inner]), title)


def box(x, y, w, label, fill, ink, bar, bar_fill):
    return "\n".join([f'<rect x="{x}" y="{y}" width="{w}" height="54" rx="12" fill="{fill}" stroke="{MIST}" stroke-width="2"/>',
                      text(x + 18, y + 34, label, 20, ink, 700, family=MONO),
                      f'<rect x="{x + w - 18 - bar}" y="{y + 20}" width="{bar}" height="14" rx="4" fill="{bar_fill}"/>'])


def feature_session():
    edge = lambda x1, y1, x2, y2: (f'<path d="M{x1} {y1} V{(y1 + y2) / 2} H{x2} V{y2}" fill="none" stroke="{MIST}" '
                                   f'stroke-width="2"/>')
    g = [box(70, 170, 240, "claude", MIST, INK, 50, INK),
         edge(190, 224, 120, 290), edge(190, 224, 300, 290), edge(190, 224, 480, 290),
         box(40, 290, 160, "bash", INK, MIST, 20, AMBER), box(220, 290, 160, "node", INK, MIST, 40, AMBER),
         box(400, 290, 160, "cargo", INK, MIST, 16, AMBER),
         edge(480, 344, 480, 400), box(400, 400, 160, "rustc", INK, MIST, 44, AMBER),
         text(330, 205, "the agent: self", 18, MIST, 600),
         text(40, 480, "everything it starts: children (stays after setsid)", 18, AMBER, 600)]
    sx, sy = 680, 210
    g += [text(sx, sy, "one session", 24, MIST, 800),
          f'<rect x="{sx}" y="{sy + 24}" width="440" height="44" rx="10" fill="none" stroke="{MIST}" stroke-width="2"/>',
          f'<rect x="{sx + 6}" y="{sy + 30}" width="150" height="32" rx="6" fill="{MIST}"/>',
          f'<rect x="{sx + 162}" y="{sy + 30}" width="272" height="32" rx="6" fill="{AMBER}"/>',
          text(sx, sy + 104, "self 0.4 GB", 20, MIST, 700), text(sx + 440, sy + 104, "children 0.7 GB", 20, AMBER, 700, "end"),
          text(sx, sy + 160, "A big children share usually means a build or", 18, MIST),
          text(sx, sy + 186, "an install, not a bug in the agent itself.", 18, MIST),
          text(sx, sy + 228, "An agent started by another agent", 18, MIST),
          text(sx, sy + 254, "is its own session.", 18, MIST)]
    (OUT / "feature-session.svg").write_text(frame(1, "Counts the whole session",
                                                   "An agent's own writes plus every process it starts, read from per-thread kernel counters.",
                                                   "\n".join(g)))


def feature_alert():
    g = [rate_chart(70, 200, 620, 220, MIST, AMBER, window=True, width=6),
         text(70, 180, "write rate of one session", 18, MIST, 600),
         alert_card(760, 190, 380, MIST, INK, sub="pid 41873 · ~/work/app"),
         text(760, 330, "Sent to Telegram with the agent, pid,", 18, MIST),
         text(760, 356, "working folder and the files it holds", 18, MIST),
         text(760, 382, "open for writing, newest first.", 18, MIST),
         text(760, 432, "Repeats at most every 6 hours", 18, AMBER, 700),
         text(760, 458, "while the burst lasts.", 18, AMBER, 700)]
    (OUT / "feature-alert.svg").write_text(frame(2, "Alerts on a sustained burst",
                                                 "One session at 2 GB/h or more, averaged over the last 15 minutes.",
                                                 "\n".join(g)))


def feature_daily():
    x, y, w = 70, 230, 620
    segs = [("claude", 19.0, MIST), ("codex", 13.5, AMBER), ("hermes", 10.0, MIST), ("gemini", 9.1, AMBER)]
    g = [text(x, y - 24, "all agents, one local day", 18, MIST, 600),
         f'<rect x="{x}" y="{y}" width="{w}" height="64" rx="12" fill="none" stroke="{MIST}" stroke-width="2"/>']
    cx = x + 6
    for name, frac, fill in segs:
        sw = (w - 12) * frac / 50 * .9
        g += [f'<rect x="{cx:.0f}" y="{y + 6}" width="{sw - 4:.0f}" height="52" rx="6" fill="{fill}"/>',
              text(f"{cx + (sw - 4) / 2:.0f}", y + 96, name, 17, MIST, 600, "middle")]
        cx += sw
    lim = x + (w - 12) * .9 + 6
    g += [f'<line x1="{lim:.0f}" y1="{y - 14}" x2="{lim:.0f}" y2="{y + 78}" stroke="{AMBER}" stroke-width="4" stroke-linecap="round"/>',
          text(x + w, y + 130, "50 GB: one alert that day", 18, AMBER, 700, "end")]
    tx, ty = 760, 150
    term = ["$ python3 -m agent_io_monitor report", "2026-12-16: 1440 samples (24.0 h)",
            "  claude        19.0 GB", "  codex         13.5 GB", "  hermes        10.0 GB",
            "  gemini         9.1 GB", "  all agents    51.6 GB"]
    g += [f'<rect x="{tx}" y="{ty}" width="380" height="276" rx="14" fill="none" stroke="{MIST}" stroke-width="2"/>']
    for i, line in enumerate(term):
        g.append(text(tx + 20, ty + 40 + i * 35, line, 16, AMBER if i == 0 else MIST, 700 if i in (0, 6) else 400, family=MONO))
    g.append(text(tx, ty + 318, "A local log, kept 30 days. No command lines.", 17, MIST))
    (OUT / "feature-daily.svg").write_text(frame(3, "Keeps a daily budget",
                                                 "All agents together, 50 GB in one local day; every minute logged for the report.",
                                                 "\n".join(g)))


OUT.mkdir(exist_ok=True)
banner("social-dark.svg", INK, MIST, MIST, INK)
banner("social-light.svg", MIST, INK, INK, MIST)
wide()
feature_session()
feature_alert()
feature_daily()
print("ok", sorted(p.name for p in OUT.iterdir()))
