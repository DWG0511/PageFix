"""图片类导出：单页图、批量 ZIP、纵向长图。"""
from __future__ import annotations

import zipfile
from pathlib import Path

import cv2
import numpy as np


def _load(path: Path | str) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法读取图片: {path}")
    return img


def _save(img: np.ndarray, path: Path, quality: int = 92) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = path.suffix.lower()
    if ext == ".png":
        ok, buf = cv2.imencode(".png", img, [int(cv2.IMWRITE_PNG_COMPRESSION), 6])
    else:
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("图像编码失败")
    buf.tofile(str(path))


def export_zip(images: list[Path | str], out_zip: Path, fmt: str = "jpg", prefix: str = "page") -> Path:
    """逐页导出为独立图片并打包 ZIP（全程在内存完成，不留临时文件）。"""
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    if fmt.lower() == "png":
        params = [int(cv2.IMWRITE_PNG_COMPRESSION), 6]
        ext = "png"
    else:
        params = [int(cv2.IMWRITE_JPEG_QUALITY), 92]
        ext = "jpg"

    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for i, p in enumerate(images, 1):
            img = _load(p)
            ok, buf = cv2.imencode(f".{ext}", img, params)
            if not ok:
                raise RuntimeError("图像编码失败")
            z.writestr(f"{prefix}_{i:03d}.{ext}", buf.tobytes())
    return out_zip


def export_long_image(
    images: list[Path | str],
    out_path: Path,
    target_width: int = 1400,
    gap: int = 0,
) -> Path:
    """纵向拼接长图。所有页统一宽度，保持比例。"""
    imgs = [_load(p) for p in images]
    if not imgs:
        raise ValueError("没有可拼接的页面")

    tw = target_width
    resized = []
    for im in imgs:
        h, w = im.shape[:2]
        s = tw / w
        resized.append(cv2.resize(im, (tw, max(1, int(h * s))), interpolation=cv2.INTER_AREA))

    total_h = sum(r.shape[0] for r in resized) + gap * max(0, len(resized) - 1)
    canvas = np.full((total_h, tw, 3), 255, dtype=np.uint8)
    y = 0
    for r in resized:
        canvas[y : y + r.shape[0], : r.shape[1]] = r
        y += r.shape[0] + gap

    _save(canvas, out_path)
    return out_path
