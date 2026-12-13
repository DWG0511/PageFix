"""证件拼版：把矫正后的证件照片按真实毫米尺寸排到 A4 纸上。

尺寸取自证件标准规格，输出 300dpi，可直接打印。
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

DPI = 300
A4_MM = (210.0, 297.0)

# 名称: (单张宽mm, 高mm, 每页张数提示)
TEMPLATES: dict[str, dict] = {
    "idcard": {"label": "身份证", "size": (85.6, 54.0), "per_row": 1, "gap_mm": 14.0},
    "passport": {"label": "护照", "size": (125.0, 88.0), "per_row": 1, "gap_mm": 12.0},
    "hukou": {"label": "户口本", "size": (143.0, 105.0), "per_row": 1, "gap_mm": 10.0},
    "driver": {"label": "驾驶证", "size": (88.0, 60.0), "per_row": 1, "gap_mm": 12.0},
    "bankcard": {"label": "银行卡", "size": (85.6, 54.0), "per_row": 1, "gap_mm": 12.0},
    "custom": {"label": "自定义", "size": (100.0, 70.0), "per_row": 1, "gap_mm": 12.0},
}


def _mm2px(mm: float) -> int:
    return int(round(mm / 25.4 * DPI))


def _load(path: Path | str) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法读取图片: {path}")
    return img


def compose_sheet(
    images: list[Path | str],
    out_path: Path,
    template: str = "idcard",
    size_mm: tuple[float, float] | None = None,
    margin_mm: float = 15.0,
    add_label: bool = False,
) -> Path:
    """按模板把 1~N 张证件图排版到 A4，纵向居中排列。"""
    tpl = TEMPLATES.get(template, TEMPLATES["idcard"])
    w_mm, h_mm = size_mm or tpl["size"]
    gap_mm = float(tpl["gap_mm"])

    pw, ph = _mm2px(A4_MM[0]), _mm2px(A4_MM[1])
    canvas = np.full((ph, pw, 3), 255, dtype=np.uint8)

    cell_w, cell_h = _mm2px(w_mm), _mm2px(h_mm)
    gap = _mm2px(gap_mm)
    margin = _mm2px(margin_mm)

    n = len(images)
    # 超出单列容量则自动缩小间距
    total_h = n * cell_h + max(0, n - 1) * gap
    avail_h = ph - 2 * margin
    if total_h > avail_h and n > 1:
        gap = max(_mm2px(2), (avail_h - n * cell_h) // (n - 1))
        total_h = n * cell_h + (n - 1) * gap
    if total_h > avail_h:
        # 单张仍超页：等比缩小
        s = avail_h / total_h
        cell_h, cell_w = int(cell_h * s), int(cell_w * s)
        total_h = n * cell_h + max(0, n - 1) * gap

    y = max(margin, (ph - total_h) // 2)
    for p in images:
        img = _load(p)
        h, w = img.shape[:2]
        s = min(cell_w / w, cell_h / h)
        nw, nh = max(1, int(w * s)), max(1, int(h * s))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
        x = (pw - nw) // 2
        oy = y + (cell_h - nh) // 2
        canvas[oy : oy + nh, x : x + nw] = resized
        # 细边框，便于裁切
        cv2.rectangle(canvas, (x - 1, oy - 1), (x + nw, oy + nh), (200, 200, 200), 1)
        y += cell_h + gap

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() == ".pdf":
        from .pdf import build_pdf

        ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            raise RuntimeError("编码失败")
        build_pdf([buf.tobytes()], out_path, mode="original", dpi=DPI)
    else:
        ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 94])
        if not ok:
            raise RuntimeError("编码失败")
        buf.tofile(str(out_path))
    return out_path
