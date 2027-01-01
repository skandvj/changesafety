"""Turn the Mermaid subset used in the docs into theme-aligned SVG diagrams."""

from __future__ import annotations

import html
import re
from collections import defaultdict

NODE_DEF = re.compile(
    r"^([A-Za-z][\w]*)"
    r"(?:\[\(([^\]]+)\)\]|\[([^\]]+)\]|\(\(([^)]+)\)\)|\(([^)]+)\)|\{([^}]+)\})?$"
)
EDGE = re.compile(r"^(.+?)\s*(-->|---|-.->|==>)\s*(?:\|([^|]+)\|\s*)?(.+)$")
PARTICIPANT = re.compile(r"^participant\s+(\S+)(?:\s+as\s+(.+))?$")
SEQ_MSG = re.compile(r"^(\S+?)(--?>>?|--?\)|->>|-->>|->|-->)(\S+?):\s*(.+)$")
STATE_EDGE = re.compile(r"^(\S+)\s*-->\s*(\S+)(?:\s*:\s*(.+))?$")

NODE_H = 34
CHAR_W = 7.15
PAD_X = 14
RANK_GAP = 58
NODE_GAP = 16
MARGIN = 18
LABEL_CHAR = 6.6
LABEL_H = 14
_DIAGRAM_N = 0


def render_mermaid(source: str) -> str:
    text = html.unescape(source).strip()
    if not text:
        return _fallback(source)
    first = text.splitlines()[0].strip()
    try:
        if first.startswith(("flowchart", "graph")):
            return _flowchart(text)
        if first.startswith("sequenceDiagram"):
            return _sequence(text)
        if first.startswith("stateDiagram"):
            return _state(text)
    except (ValueError, KeyError, IndexError):
        return _fallback(source)
    return _fallback(source)


def _fallback(source: str) -> str:
    return (
        '<details class="diagram"><summary>Diagram source</summary>'
        f"<pre><code>{source}</code></pre></details>"
    )


def _next_id() -> str:
    global _DIAGRAM_N
    _DIAGRAM_N += 1
    return f"d{_DIAGRAM_N}"


def _parse_node(token: str) -> tuple[str, str, str]:
    token = token.strip().rstrip(";")
    match = NODE_DEF.match(token)
    if not match:
        ident = re.sub(r"[^\w]", "", token) or token
        return ident, token, "box"
    ident = match.group(1)
    if match.group(2) is not None:
        return ident, match.group(2), "store"
    for group in match.groups()[2:]:
        if group is not None:
            return ident, group, "box"
    return ident, ident, "box"


def _node_w(label: str) -> int:
    return max(112, int(len(label) * CHAR_W) + PAD_X * 2)


def _label_w(label: str) -> float:
    if not label:
        return 0.0
    return max(28.0, len(label) * LABEL_CHAR + 10)


def _wrap_label(label: str, max_chars: int) -> list[str]:
    if len(label) <= max_chars:
        return [label]
    words = label.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if current and len(trial) > max_chars:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)
    return lines or [label]


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _overlaps(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
    pad: float = 3,
) -> bool:
    ax, ay, aw, ah = left
    bx, by, bw, bh = right
    return not (
        ax + aw + pad <= bx or bx + bw + pad <= ax or ay + ah + pad <= by or by + bh + pad <= ay
    )


def _rank_gap(
    edges: list[tuple[str, str, str]],
    ranks: dict[str, int],
    back: set[tuple[str, str]],
    rank_index: int,
) -> float:
    widest = 0.0
    for src, dst, label in edges:
        if not label or (src, dst) in back or src not in ranks or dst not in ranks:
            continue
        if ranks[src] == rank_index and ranks[dst] == rank_index + 1:
            widest = max(widest, _label_w(label))
    return max(float(RANK_GAP), widest + 24)


def _flowchart(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    direction = "lr" if "LR" in lines[0] or "RL" in lines[0] else "td"
    nodes: dict[str, tuple[str, str]] = {}
    edges: list[tuple[str, str, str]] = []
    groups: list[tuple[str, list[str]]] = []
    current_group: list[str] | None = None
    group_name = ""

    def remember(token: str) -> str:
        ident, label, kind = _parse_node(token)
        if ident not in nodes or label != ident:
            nodes[ident] = (label, kind)
        if current_group is not None and ident not in current_group:
            current_group.append(ident)
        return ident

    for line in lines[1:]:
        if line.startswith("subgraph "):
            group_name = line[len("subgraph ") :].strip()
            current_group = []
            continue
        if line == "end":
            if current_group is not None:
                groups.append((group_name, current_group))
            current_group = None
            continue
        edge = EDGE.match(line)
        if edge:
            left, _, label, right = edge.groups()
            src = remember(left)
            dst = remember(right)
            edges.append((src, dst, (label or "").strip()))
            continue
        remember(line)

    if not nodes:
        raise ValueError("empty flowchart")
    return _draw_graph(nodes, edges, direction, groups)


def _state(text: str) -> str:
    lines = [line.strip() for line in text.splitlines()[1:] if line.strip()]
    nodes: dict[str, tuple[str, str]] = {}
    edges: list[tuple[str, str, str]] = []
    for line in lines:
        match = STATE_EDGE.match(line)
        if not match:
            continue
        src, dst, label = match.groups()
        nodes.setdefault(src, (src, "box"))
        nodes.setdefault(dst, (dst, "box"))
        edges.append((src, dst, (label or "").strip()))
    if not nodes:
        raise ValueError("empty state diagram")
    return _draw_graph(nodes, edges, "td", [])


def _rank_nodes(
    nodes: dict[str, tuple[str, str]],
    edges: list[tuple[str, str, str]],
) -> tuple[dict[str, int], set[tuple[str, str]]]:
    incoming: dict[str, set[str]] = defaultdict(set)
    outgoing: dict[str, list[str]] = defaultdict(list)
    for src, dst, _ in edges:
        incoming[dst].add(src)
        if dst not in outgoing[src]:
            outgoing[src].append(dst)

    back: set[tuple[str, str]] = set()
    visiting: set[str] = set()
    visited: set[str] = set()

    def walk(node: str) -> None:
        visiting.add(node)
        for dst in outgoing[node]:
            if dst in visiting:
                back.add((node, dst))
            elif dst not in visited:
                walk(dst)
        visiting.remove(node)
        visited.add(node)

    roots = [ident for ident in nodes if not incoming[ident]]
    for ident in roots or list(nodes):
        if ident not in visited:
            walk(ident)
    for ident in nodes:
        if ident not in visited:
            walk(ident)

    ranks: dict[str, int] = dict.fromkeys(nodes, 0)
    for _ in range(len(nodes) + 1):
        changed = False
        for src, dst, _ in edges:
            if src == dst or (src, dst) in back:
                continue
            nxt = ranks[src] + 1
            if nxt > ranks[dst]:
                ranks[dst] = nxt
                changed = True
        if not changed:
            break
    return ranks, back


def _order_ranks(
    nodes: dict[str, tuple[str, str]],
    edges: list[tuple[str, str, str]],
    ranks: dict[str, int],
    back: set[tuple[str, str]],
) -> dict[int, list[str]]:
    columns: dict[int, list[str]] = defaultdict(list)
    for ident in nodes:
        columns[ranks[ident]].append(ident)

    preds: dict[str, list[str]] = defaultdict(list)
    succs: dict[str, list[str]] = defaultdict(list)
    for src, dst, _ in edges:
        if (src, dst) in back or src == dst:
            continue
        preds[dst].append(src)
        succs[src].append(dst)

    def barycenter(ident: str, neighbors: dict[str, list[str]], placed: dict[str, int]) -> float:
        vals = [placed[n] for n in neighbors[ident] if n in placed]
        return sum(vals) / len(vals) if vals else placed.get(ident, 0)

    for _ in range(2):
        placed = {ident: i for rank in columns.values() for i, ident in enumerate(rank)}
        for index in sorted(columns):
            columns[index].sort(key=lambda ident: barycenter(ident, preds, placed))
            placed.update({ident: i for i, ident in enumerate(columns[index])})
        for index in sorted(columns, reverse=True):
            columns[index].sort(key=lambda ident: barycenter(ident, succs, placed))
            placed.update({ident: i for i, ident in enumerate(columns[index])})
    return columns


def _draw_graph(
    nodes: dict[str, tuple[str, str]],
    edges: list[tuple[str, str, str]],
    direction: str,
    groups: list[tuple[str, list[str]]],
) -> str:
    ranks, back = _rank_nodes(nodes, edges)
    columns = _order_ranks(nodes, edges, ranks, back)
    sizes = {ident: _node_w(label) for ident, (label, _) in nodes.items()}
    boxes: dict[str, tuple[float, float, float, float]] = {}
    rank_ids = sorted(columns)
    gaps = {index: _rank_gap(edges, ranks, back, index) for index in rank_ids[:-1]}
    labeled = any(label for _, _, label in edges)
    top = MARGIN + (22 if groups or labeled else 0)
    if direction == "lr":
        lr_width = (
            MARGIN * 2
            + sum(max(sizes[ident] for ident in columns[index]) for index in columns)
            + sum(gaps.values())
        )
        if lr_width > 860:
            direction = "td"

    if direction == "lr":
        rank_w = {index: max(sizes[ident] for ident in columns[index]) for index in columns}
        rank_h = {
            index: len(columns[index]) * NODE_H + (len(columns[index]) - 1) * NODE_GAP
            for index in columns
        }
        height = max(rank_h.values()) + top + MARGIN
        x = float(MARGIN)
        for index in rank_ids:
            y = top + (height - top - MARGIN - rank_h[index]) / 2
            for ident in columns[index]:
                w = sizes[ident]
                boxes[ident] = (x + (rank_w[index] - w) / 2, y, w, NODE_H)
                y += NODE_H + NODE_GAP
            x += rank_w[index] + gaps.get(index, 0)
        width = MARGIN * 2
        if rank_ids:
            last = rank_ids[-1]
            width = boxes[columns[last][0]][0] + rank_w[last] + MARGIN
    else:
        rank_w = {
            index: sum(sizes[ident] for ident in columns[index])
            + (len(columns[index]) - 1) * NODE_GAP
            for index in columns
        }
        width = max(rank_w.values()) + MARGIN * 2
        y = float(top)
        td_gap = RANK_GAP + (10 if labeled else 0)
        for index in rank_ids:
            x = MARGIN + (width - MARGIN * 2 - rank_w[index]) / 2
            for ident in columns[index]:
                w = sizes[ident]
                boxes[ident] = (x, y, w, NODE_H)
                x += w + NODE_GAP
            y += NODE_H + td_gap
        height = y - td_gap + MARGIN

    extra_bottom = 22 if labeled else 0
    skip_any = any(
        src in ranks and dst in ranks and abs(ranks[dst] - ranks[src]) > 1 for src, dst, _ in edges
    )
    extra_side = 36 if back or skip_any else 0
    if skip_any or back:
        extra_bottom += 28
    width += extra_side
    height += extra_bottom

    did = _next_id()
    body: list[str] = []
    bounds = [0.0, 0.0, width, height]

    def note(x: float, y: float, w: float = 0, h: float = 0) -> None:
        bounds[0] = min(bounds[0], x)
        bounds[1] = min(bounds[1], y)
        bounds[2] = max(bounds[2], x + w)
        bounds[3] = max(bounds[3], y + h)

    for name, members in groups:
        present = [ident for ident in members if ident in boxes]
        if not present:
            continue
        xs = [boxes[ident][0] for ident in present]
        ys = [boxes[ident][1] for ident in present]
        rights = [boxes[ident][0] + boxes[ident][2] for ident in present]
        bottoms = [boxes[ident][1] + boxes[ident][3] for ident in present]
        gx, gy = min(xs) - 12, min(ys) - 22
        gw, gh = max(rights) - gx + 12, max(bottoms) - gy + 12
        note(gx, gy, gw, gh)
        body.append(
            f'<rect class="diag-group" x="{gx:.1f}" y="{gy:.1f}" '
            f'width="{gw:.1f}" height="{gh:.1f}"/>'
        )
        if name:
            body.append(
                f'<text class="diag-group-label" x="{gx + 8:.1f}" y="{gy + 14:.1f}">'
                f"{_esc(name)}</text>"
            )

    placed_labels: list[tuple[float, float, float, float]] = []
    node_boxes = list(boxes.values())
    for src, dst, label in edges:
        if src not in boxes or dst not in boxes:
            continue
        skip = abs(ranks[dst] - ranks[src]) > 1
        path, lx, ly = _edge_path(
            boxes[src],
            boxes[dst],
            direction,
            (src, dst) in back,
            skip,
            width,
        )
        klass = "diag-edge back" if (src, dst) in back else "diag-edge"
        body.append(f'<path class="{klass}" d="{path}" marker-end="url(#{did}-arrow)"/>')
        if not label:
            continue
        lx, ly = _label_anchor(
            boxes[src],
            boxes[dst],
            direction,
            (src, dst) in back or skip,
            lx,
            ly,
        )
        lw = _label_w(label)
        lx, ly = _avoid_label(lx, ly, lw, node_boxes, placed_labels)
        rect = (lx - lw / 2, ly - 11, lw, LABEL_H)
        placed_labels.append(rect)
        note(*rect)
        body.append(
            f'<rect class="diag-label-bg" x="{rect[0]:.1f}" y="{rect[1]:.1f}" '
            f'width="{lw:.1f}" height="{LABEL_H}"/>'
        )
        body.append(f'<text class="diag-edge-label" x="{lx:.1f}" y="{ly:.1f}">{_esc(label)}</text>')

    for ident, (label, kind) in nodes.items():
        x, y, w, h = boxes[ident]
        note(x, y, w, h)
        body.append(f'<g class="diag-node {kind}">')
        body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}"/>')
        body.append(f'<text x="{x + w / 2:.1f}" y="{y + h / 2 + 4:.1f}">{_esc(label)}</text>')
        body.append("</g>")

    pad = 8
    shift_x = pad - bounds[0] if bounds[0] < pad else 0
    shift_y = pad - bounds[1] if bounds[1] < pad else 0
    width = bounds[2] + shift_x + pad
    height = bounds[3] + shift_y + pad
    if shift_x or shift_y:
        body = [
            f'<g transform="translate({shift_x:.1f} {shift_y:.1f})">',
            *body,
            "</g>",
        ]

    parts = [
        '<figure class="diag">',
        f'<svg class="diag-svg" viewBox="0 0 {width:.0f} {height:.0f}" '
        f'width="{width:.0f}" height="{height:.0f}" '
        f'role="img" aria-label="Diagram">',
        "<defs>",
        f'<marker id="{did}-arrow" viewBox="0 0 8 8" refX="7" refY="4" '
        'markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '<path d="M0 0.6 L8 4 L0 7.4 Z" class="diag-arrow"/>',
        "</marker>",
        "</defs>",
        *body,
        "</svg></figure>",
    ]
    return "".join(parts)


def _label_anchor(
    src: tuple[float, float, float, float],
    dst: tuple[float, float, float, float],
    direction: str,
    routed: bool,
    fallback_x: float,
    fallback_y: float,
) -> tuple[float, float]:
    if routed:
        return fallback_x, fallback_y
    sx, sy, sw, sh = src
    dx, dy, dw, dh = dst
    if direction == "lr":
        gap_left = sx + sw
        gap_right = dx
        if gap_right < gap_left:
            gap_left, gap_right = dx + dw, sx
        return (gap_left + gap_right) / 2, dy + dh / 2 - 12
    return (sx + sw / 2 + dx + dw / 2) / 2, (sy + sh + dy) / 2 - 2


def _avoid_label(
    lx: float,
    ly: float,
    lw: float,
    nodes: list[tuple[float, float, float, float]],
    placed: list[tuple[float, float, float, float]],
) -> tuple[float, float]:
    def rect(x: float, y: float) -> tuple[float, float, float, float]:
        return (x - lw / 2, y - 11, lw, LABEL_H)

    def hits(x: float, y: float) -> bool:
        box = rect(x, y)
        return any(_overlaps(box, node, 2) for node in nodes) or any(
            _overlaps(box, other, 2) for other in placed
        )

    if not hits(lx, ly):
        return lx, ly
    for delta in (16, -16, 32, -32, 48, -48, 64, -64):
        if not hits(lx, ly + delta):
            return lx, ly + delta
    return lx, ly - 16


def _edge_path(
    src: tuple[float, float, float, float],
    dst: tuple[float, float, float, float],
    direction: str,
    is_back: bool,
    skip: bool,
    canvas_w: float,
) -> tuple[str, float, float]:
    sx, sy, sw, sh = src
    dx, dy, dw, dh = dst
    if is_back or skip:
        if direction == "lr":
            x1, y1 = sx + sw / 2, sy + sh
            x2, y2 = dx + dw / 2, dy + dh
            mid = max(y1, y2) + 22
            return f"M{x1:.1f} {y1:.1f} V{mid:.1f} H{x2:.1f} V{y2:.1f}", (x1 + x2) / 2, mid - 4
        x1, y1 = sx + sw / 2, sy + sh
        x2, y2 = dx + dw / 2, dy
        channel = canvas_w - 12
        return (
            f"M{x1:.1f} {y1:.1f} V{y1 + 14:.1f} H{channel:.1f} V{y2 - 14:.1f} H{x2:.1f} V{y2:.1f}",
            channel - 8,
            (y1 + y2) / 2,
        )

    if direction == "lr":
        x1, y1 = sx + sw, sy + sh / 2
        x2, y2 = dx, dy + dh / 2
        mid = (x1 + x2) / 2
        return (
            f"M{x1:.1f} {y1:.1f} H{mid:.1f} V{y2:.1f} H{x2:.1f}",
            mid,
            min(y1, y2) - 6,
        )
    x1, y1 = sx + sw / 2, sy + sh
    x2, y2 = dx + dw / 2, dy
    mid = (y1 + y2) / 2
    return (
        f"M{x1:.1f} {y1:.1f} V{mid:.1f} H{x2:.1f} V{y2:.1f}",
        (x1 + x2) / 2,
        mid - 4,
    )


def _sequence(text: str) -> str:
    lines = [line.rstrip() for line in text.splitlines()[1:] if line.strip()]
    names: dict[str, str] = {}
    order: list[str] = []
    events: list[tuple[str, str, str, str, int]] = []
    depth = 0

    def remember(ident: str) -> None:
        if ident not in names:
            names[ident] = ident
            order.append(ident)

    for raw in lines:
        line = raw.strip()
        part = PARTICIPANT.match(line)
        if part:
            ident, alias = part.group(1), part.group(2)
            names[ident] = alias or ident
            if ident not in order:
                order.append(ident)
            continue
        if line.startswith("loop "):
            events.append(("loop", "", "", line[5:], depth))
            depth += 1
            continue
        if line == "end":
            events.append(("end", "", "", "", depth))
            depth = max(0, depth - 1)
            continue
        msg = SEQ_MSG.match(line)
        if not msg:
            continue
        src, arrow, dst, label = msg.groups()
        remember(src)
        remember(dst)
        kind = "reply" if "--" in arrow else "call"
        events.append((kind, src, dst, label, depth))

    if not order or not events:
        raise ValueError("empty sequence")

    col_w = 148
    for ident in order:
        col_w = max(col_w, _node_w(names[ident]) + 20)
    index = {ident: i for i, ident in enumerate(order)}
    wrapped: dict[int, list[str]] = {}
    for event_i, (kind, src, dst, label, _depth) in enumerate(events):
        if kind not in ("call", "reply") or not label:
            continue
        lines = _wrap_label(label, 22)
        wrapped[event_i] = lines
        span = abs(index[dst] - index[src]) or 1
        need = max(_label_w(line) for line in lines) + 28
        if need > span * col_w:
            col_w = max(col_w, (need + span - 1) // span)
    head_h = 36
    top = 16
    left = 28 if any(kind == "loop" for kind, *_ in events) else 16
    width = left * 2 + col_w * len(order)
    height = top + head_h + 40
    for event_i, (kind, _src, _dst, _label, _depth) in enumerate(events):
        if kind == "loop":
            height += 28
        elif kind == "end":
            height += 10
        else:
            height += 40 + 12 * max(0, len(wrapped.get(event_i, [""])) - 1)
    height += 24
    xs = {ident: left + i * col_w + col_w / 2 for i, ident in enumerate(order)}
    did = _next_id()

    parts = [
        '<figure class="diag">',
        f'<svg class="diag-svg seq" viewBox="0 0 {width:.0f} {height:.0f}" '
        f'width="{width:.0f}" height="{height:.0f}" '
        'role="img" aria-label="Sequence diagram">',
        "<defs>",
        f'<marker id="{did}-arrow" viewBox="0 0 8 8" refX="7" refY="4" '
        'markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '<path d="M0 0.6 L8 4 L0 7.4 Z" class="diag-arrow"/>',
        "</marker>",
        "</defs>",
    ]

    for ident in order:
        x = xs[ident]
        label = names[ident]
        w = max(88, _node_w(label) - 12)
        parts.append(
            f'<rect class="diag-life-head" x="{x - w / 2:.1f}" y="{top}" '
            f'width="{w:.1f}" height="{head_h}"/>'
        )
        parts.append(
            f'<text class="diag-life-name" x="{x:.1f}" y="{top + 23:.1f}">{_esc(label)}</text>'
        )
        parts.append(
            f'<line class="diag-life" x1="{x:.1f}" y1="{top + head_h}" '
            f'x2="{x:.1f}" y2="{height - 12}"/>'
        )

    y = top + head_h + 40
    loop_stack: list[tuple[float, int]] = []
    for event_i, (kind, src, dst, label, depth) in enumerate(events):
        if kind == "loop":
            loop_stack.append((y - 16, depth))
            caption = f"loop {label}"
            lw = _label_w(caption)
            parts.append(
                f'<rect class="diag-label-bg" x="{left + 8:.1f}" y="{y - 14:.1f}" '
                f'width="{lw:.1f}" height="16"/>'
            )
            parts.append(
                f'<text class="diag-loop" x="{left + 12}" y="{y - 2:.1f}">{_esc(caption)}</text>'
            )
            y += 28
            continue
        if kind == "end":
            if loop_stack:
                start, _ = loop_stack.pop()
                parts.append(
                    f'<rect class="diag-loop-box" x="{left}" y="{start:.1f}" '
                    f'width="{width - left * 2:.1f}" height="{y - start + 6:.1f}"/>'
                )
            y += 10
            continue
        lines = wrapped.get(event_i, [label])
        x1, x2 = xs[src], xs[dst]
        klass = "diag-edge reply" if kind == "reply" else "diag-edge"
        parts.append(
            f'<line class="{klass}" x1="{x1:.1f}" y1="{y:.1f}" x2="{x2:.1f}" y2="{y:.1f}" '
            f'marker-end="url(#{did}-arrow)"/>'
        )
        mid = (x1 + x2) / 2
        line_h = 13
        block_h = line_h * len(lines)
        top_y = y - 8 - block_h
        lw = max(_label_w(line) for line in lines)
        parts.append(
            f'<rect class="diag-label-bg" x="{mid - lw / 2:.1f}" y="{top_y:.1f}" '
            f'width="{lw:.1f}" height="{block_h + 2:.1f}"/>'
        )
        for line_i, line in enumerate(lines):
            parts.append(
                f'<text class="diag-edge-label seq" x="{mid:.1f}" '
                f'y="{top_y + 11 + line_i * line_h:.1f}">{_esc(line)}</text>'
            )
        y += 40 + 12 * max(0, len(lines) - 1)

    parts.append("</svg></figure>")
    return "".join(parts)
