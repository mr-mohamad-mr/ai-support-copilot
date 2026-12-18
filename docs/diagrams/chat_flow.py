"""Animate the POST /chat flow on top of architecture.svg.

Writes ``chat-flow.svg`` (SMIL animation, plays in a browser and on GitHub)
and ``chat-flow.gif`` (frames rendered with CairoSVG, encoded with ffmpeg).
Both are derived from the edge geometry in ``architecture.svg``, which is
rendered from ``architecture.json`` with the fireworks-tech-graph CLI, so the
animation can never drift from the static diagram.

Usage (free tools only)::

    pip install cairosvg        # plus ffmpeg on PATH
    python docs/diagrams/chat_flow.py
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE / "architecture.svg"
FONT = "'Helvetica Neue', Helvetica, Arial, sans-serif"
HIGHLIGHT = "#f59e0b"
STAGE_SECONDS = 1.6
HOLD_SECONDS = 1.2

# (edges lit in this stage, node pulsed, caption). Widget visitor path with
# the optional LLM step configured, then the no-hit handoff branch.
STAGES: list[tuple[list[str], str | None, str]] = [
    (["a-visitor"], "visitor", "1  Visitor asks in widget.js: X-Widget-Key + Origin"),
    (["a-gate"], "gate", "2  Key gives the tenant; origin allowlist; rate limit key + IP"),
    (["a-search"], "chat", "3  /chat checks the visitor token, searches this tenant only"),
    (["a-fts"], "sqlite", "4  SQLite FTS5 MATCH, re-scored with BM25"),
    (["a-hits"], "extractive", "5  Hits above MIN_SCORE: extractive answer with [n] citations"),
    (
        ["a-rewrite", "a-provider"],
        "provider",
        "6  Optional LLM: only the delimited chunks are sent",
    ),
    ([], "llmstep", "7  Reply checked: citations, no forged tags or unsourced links"),
    (["a-mode-llm"], "obs", "8  answer_mode counted: llm, extractive or handoff"),
    (["a-export"], "logs", "9  JSON log line + /metrics; X-Request-ID on the response"),
    (["a-nohit", "a-mode"], "handoff", "No hit above MIN_SCORE: needs_human = true (handoff)"),
]

CAPTION_BOX = (520, 786, 720, 44)  # x, y, width, height in diagram units


def _load() -> tuple[str, dict[str, str], dict[str, tuple[float, float, float, float]]]:
    svg = BASE.read_text()
    edges = {
        m.group(1): m.group(2)
        for m in re.finditer(
            r'<path id="([^"]+)" data-graph-role="edge"[^>]*? d="([^"]+)"', svg
        )
    }
    nodes = {}
    for m in re.finditer(r'data-node-id="([^"]+)"[^>]*data-graph-bounds="([^"]+)"', svg):
        x1, y1, x2, y2 = (float(v) for v in m.group(2).split(","))
        nodes[m.group(1)] = (x1, y1, x2, y2)
    for edge_ids, node, _ in STAGES:
        for edge in edge_ids:
            if edge not in edges:
                sys.exit(f"edge {edge!r} not found in {BASE.name}")
        if node and node not in nodes:
            sys.exit(f"node {node!r} not found in {BASE.name}")
    return svg, edges, nodes


def _points(d: str) -> list[tuple[float, float]]:
    """Polyline points of an orthogonal path (M/L, bridge arcs as lines)."""
    nums = re.findall(r"([MLA])\s*([^MLA]+)", d)
    pts: list[tuple[float, float]] = []
    for cmd, args in nums:
        vals = [float(v) for v in re.split(r"[\s,]+", args.strip()) if v]
        if cmd in "ML":
            pts.append((vals[0], vals[1]))
        else:  # arc: take its end point
            pts.append((vals[-2], vals[-1]))
    return pts


def _along(pts: list[tuple[float, float]], frac: float) -> tuple[float, float]:
    segs = list(zip(pts, pts[1:], strict=False))
    lengths = [math.dist(a, b) for a, b in segs]
    total = sum(lengths) or 1.0
    target = max(0.0, min(1.0, frac)) * total
    for (a, b), length in zip(segs, lengths, strict=True):
        if target <= length:
            t = target / length if length else 0.0
            return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        target -= length
    return pts[-1]


def _caption(text: str, opacity: str = "1") -> str:
    x, y, w, h = CAPTION_BOX
    return (
        f'<g opacity="{opacity}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" '
        f'fill="#111827"/><text x="{x + 16}" y="{y + h / 2 + 5}" font-family="{FONT}" '
        f'font-size="15" font-weight="600" fill="#ffffff">{text}</text></g>'
    )


def _pulse(bounds: tuple[float, float, float, float], extra: str = "") -> str:
    x1, y1, x2, y2 = bounds
    return (
        f'<rect x="{x1 - 5}" y="{y1 - 5}" width="{x2 - x1 + 10}" height="{y2 - y1 + 10}" '
        f'rx="12" fill="none" stroke="{HIGHLIGHT}" stroke-width="4"{extra}/>'
    )


def build_animated_svg(svg: str, edges: dict[str, str], nodes: dict) -> str:
    total = len(STAGES) * STAGE_SECONDS + HOLD_SECONDS
    parts = [f"<!-- chat flow overlay: {len(STAGES)} stages, {total:.1f}s loop -->"]
    parts.append('<g id="chat-flow-overlay">')
    for i, (edge_ids, node, caption) in enumerate(STAGES):
        start = i * STAGE_SECONDS / total
        end = (i + 1) * STAGE_SECONDS / total
        key_times = f"0;{start:.4f};{start:.4f};{end:.4f};{end:.4f};1"
        vis = (
            f'<animate attributeName="opacity" values="0;0;1;1;0;0" keyTimes="{key_times}" '
            f'dur="{total:.2f}s" repeatCount="indefinite" calcMode="discrete"/>'
        )
        parts.append(f'<g opacity="0">{vis}')
        for edge in edge_ids:
            parts.append(
                f'<path d="{edges[edge]}" fill="none" stroke="{HIGHLIGHT}" stroke-width="6" '
                'stroke-linecap="round" stroke-linejoin="round" opacity="0.85"/>'
            )
        if node:
            parts.append(_pulse(nodes[node]))
        parts.append(_caption(caption))
        parts.append("</g>")
        per_edge = STAGE_SECONDS / max(1, len(edge_ids))
        for j, edge in enumerate(edge_ids):
            begin = i * STAGE_SECONDS + j * per_edge
            parts.append(
                f'<circle r="7" fill="{HIGHLIGHT}" stroke="#ffffff" stroke-width="2" opacity="0">'
                f'<set attributeName="opacity" to="1" begin="{begin:.2f}s;loop.begin+{begin:.2f}s" '
                f'dur="{per_edge:.2f}s"/>'
                f'<animateMotion path="{edges[edge]}" begin="{begin:.2f}s;loop.begin+{begin:.2f}s" '
                f'dur="{per_edge:.2f}s" fill="freeze"/></circle>'
            )
    parts.append(
        f'<animate id="loop" attributeName="visibility" values="visible" '
        f'begin="0s;loop.end" dur="{total:.2f}s"/>'
    )
    parts.append("</g>")
    return svg.replace("</svg>", "\n".join(parts) + "\n</svg>")


def frame_svg(svg: str, edges: dict, nodes: dict, t: float) -> str:
    stage = int(t // STAGE_SECONDS)
    overlay = []
    if stage < len(STAGES):
        edge_ids, node, caption = STAGES[stage]
        local = (t - stage * STAGE_SECONDS) / STAGE_SECONDS
        for edge in edge_ids:
            overlay.append(
                f'<path d="{edges[edge]}" fill="none" stroke="{HIGHLIGHT}" stroke-width="6" '
                'stroke-linecap="round" stroke-linejoin="round" opacity="0.85"/>'
            )
        if node:
            overlay.append(_pulse(nodes[node]))
        if edge_ids:
            n = len(edge_ids)
            idx = min(n - 1, int(local * n))
            x, y = _along(_points(edges[edge_ids[idx]]), local * n - idx)
            overlay.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7" fill="{HIGHLIGHT}" '
                'stroke="#ffffff" stroke-width="2"/>'
            )
        overlay.append(_caption(caption))
    else:
        overlay.append(_caption("POST /chat: answer with citations, or a human handoff"))
    return svg.replace("</svg>", "\n".join(overlay) + "\n</svg>")


def build_gif(svg: str, edges: dict, nodes: dict, out: Path, fps: int = 10, width: int = 960):
    import cairosvg  # free, pip install cairosvg

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        sys.exit("ffmpeg is required for the GIF")
    total = len(STAGES) * STAGE_SECONDS + HOLD_SECONDS
    with tempfile.TemporaryDirectory() as tmp:
        frames = int(total * fps)
        for i in range(frames):
            png = Path(tmp) / f"f{i:04d}.png"
            cairosvg.svg2png(
                bytestring=frame_svg(svg, edges, nodes, i / fps).encode(),
                write_to=str(png),
                output_width=width,
                background_color="#ffffff",
            )
        palette = Path(tmp) / "palette.png"
        pattern = str(Path(tmp) / "f%04d.png")
        # Fixed argument lists, no shell, only our own temp paths.
        subprocess.run(  # noqa: S603
            [ffmpeg, "-y", "-loglevel", "error", "-framerate", str(fps), "-i", pattern,
             "-vf", "palettegen=max_colors=128", str(palette)],
            check=True,
        )
        subprocess.run(  # noqa: S603
            [ffmpeg, "-y", "-loglevel", "error", "-framerate", str(fps), "-i", pattern,
             "-i", str(palette), "-lavfi", "paletteuse=dither=none", "-loop", "0", str(out)],
            check=True,
        )
    return frames


def main() -> None:
    svg, edges, nodes = _load()
    (HERE / "chat-flow.svg").write_text(build_animated_svg(svg, edges, nodes))
    frames = build_gif(svg, edges, nodes, HERE / "chat-flow.gif")
    print(f"wrote chat-flow.svg and chat-flow.gif ({frames} frames)")


if __name__ == "__main__":
    main()
