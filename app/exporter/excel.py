"""表格导出：二维网格 -> Excel / CSV。"""
from __future__ import annotations

from pathlib import Path


def grid_to_xlsx(grid: list[list[str]], out_path: Path, sheet_title: str = "识别结果", bold_header: bool = True) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title[:31] or "Sheet1"

    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for r, row in enumerate(grid, 1):
        for c, val in enumerate(row, 1):
            cell = ws.cell(row=r, column=c, value=val)
            cell.border = border
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            if r == 1 and bold_header:
                cell.font = Font(bold=True)
                cell.fill = PatternFill("solid", fgColor="EFF4FB")

    ncol = max((len(r) for r in grid), default=0)
    for c in range(1, ncol + 1):
        width = 8
        for r in range(1, len(grid) + 1):
            v = grid[r - 1][c - 1] if c - 1 < len(grid[r - 1]) else ""
            # 中文按 2 个字符宽估算
            est = sum(2 if ord(ch) > 127 else 1 for ch in str(v))
            width = min(60, max(width, est + 2))
        ws.column_dimensions[get_column_letter(c)].width = width

    ws.freeze_panes = "A2"
    wb.save(str(out_path))
    return out_path


def grid_to_csv_file(grid: list[list[str]], out_path: Path) -> Path:
    import csv

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        for row in grid:
            w.writerow(row)
    return out_path
