"""表格结构还原：文本行聚类 + 列区间合并，输出二维网格。

适用范围：有框线/无框线的常见表格（发票、报价单、统计表、课表）。
对跨行合并单元格不做语义还原，按物理位置归格，保证内容不丢。
"""
from __future__ import annotations

from statistics import median


def _row_clusters(items: list[dict], tol_ratio: float = 0.62) -> list[list[dict]]:
    """按竖直中心聚类成行。"""
    if not items:
        return []
    enriched = []
    for it in items:
        ys = [p[1] for p in it["box"]]
        xs = [p[0] for p in it["box"]]
        h = max(ys) - min(ys) or 1.0
        enriched.append({"it": it, "cy": (max(ys) + min(ys)) / 2, "h": h, "x0": min(xs), "x1": max(xs)})

    enriched.sort(key=lambda e: e["cy"])
    rows: list[list[dict]] = []
    cur: list[dict] = [enriched[0]]
    for e in enriched[1:]:
        ref = [c["cy"] for c in cur]
        ref_h = max([c["h"] for c in cur] or [e["h"]])
        if abs(e["cy"] - sum(ref) / len(ref)) <= max(ref_h, e["h"]) * tol_ratio:
            cur.append(e)
        else:
            rows.append(sorted(cur, key=lambda c: c["x0"]))
            cur = [e]
    rows.append(sorted(cur, key=lambda c: c["x0"]))
    return rows


def _column_spans(rows: list[list[dict]], page_w: float, gap_ratio: float = 0.02) -> list[tuple[float, float]]:
    """以单元格左边界聚类得到列起点，再用相邻起点切分列区间。

    相比「区间合并」，左边界聚类对跨列长文本更稳健：表格里同列文本左对齐是常态，
    即使某一格文字很长，其左边界仍落在列起点上，不会把相邻列吞掉。
    """
    starts = sorted(c["x0"] for row in rows for c in row)
    if not starts:
        return []

    tol = max(6.0, page_w * gap_ratio)
    edges: list[float] = [starts[0]]
    for s in starts[1:]:
        if s - edges[-1] > tol:
            edges.append(s)

    if len(edges) < 2:
        return [(0.0, float(page_w))]
    return [
        (edges[i], edges[i + 1] if i + 1 < len(edges) else float(page_w))
        for i in range(len(edges))
    ]


def _assign(row: list[dict], cols: list[tuple[float, float]]) -> list[str]:
    cells = [""] * len(cols)
    for c in row:
        cx = (c["x0"] + c["x1"]) / 2
        best_i, best_d = 0, float("inf")
        for i, (a, b) in enumerate(cols):
            if a - 2 <= cx <= b + 2:
                best_i, best_d = i, 0.0
                break
            d = min(abs(cx - a), abs(cx - b))
            if d < best_d:
                best_i, best_d = i, d
        cells[best_i] = (cells[best_i] + " " + c["it"]["text"]).strip() if cells[best_i] else c["it"]["text"]
    return cells


def build_table(items: list[dict], page_w: float) -> list[list[str]]:
    rows = _row_clusters(items)
    if not rows:
        return []
    cols = _column_spans(rows, page_w=page_w)
    if not cols:
        return []

    grid: list[list[str]] = []
    for row in rows:
        grid.append(_assign(row, cols))

    # 去掉全空行/列
    grid = [r for r in grid if any(c.strip() for c in r)]
    if not grid:
        return []
    ncol = max(len(r) for r in grid)
    grid = [r + [""] * (ncol - len(r)) for r in grid]

    keep = [i for i in range(ncol) if any(r[i].strip() for r in grid)]
    if len(keep) != ncol:
        grid = [[r[i] for i in keep] for r in grid]
    return grid


def grid_to_csv(grid: list[list[str]]) -> str:
    import csv
    import io

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for row in grid:
        w.writerow(row)
    return buf.getvalue()


def grid_to_markdown(grid: list[list[str]]) -> str:
    if not grid:
        return ""
    ncol = max(len(r) for r in grid)
    lines = ["| " + " | ".join((grid[0] + [""] * ncol)[:ncol]) + " |"]
    lines.append("| " + " | ".join(["---"] * ncol) + " |")
    for row in grid[1:]:
        lines.append("| " + " | ".join((row + [""] * ncol)[:ncol]) + " |")
    return "\n".join(lines)


def median_line_height(items: list[dict]) -> float:
    hs = []
    for it in items:
        ys = [p[1] for p in it["box"]]
        hs.append(max(ys) - min(ys))
    return median(hs) if hs else 0.0
