"""透视矫正与几何变换。"""
from __future__ import annotations

import cv2
import numpy as np

from .detect import order_points


def _resize_max(img: np.ndarray, max_side: int) -> np.ndarray:
    h, w = img.shape[:2]
    m = max(h, w)
    if m <= max_side:
        return img
    s = max_side / m
    return cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)


def rel_to_px(corners: list[list[float]], w: int, h: int) -> np.ndarray:
    pts = np.array([[float(c[0]) * w, float(c[1]) * h] for c in corners], dtype=np.float32)
    return order_points(pts)


def _quad_usable(pts: np.ndarray, w: int, h: int) -> bool:
    """透视变换前的几何校验：不退化、面积够、长宽比不极端。"""
    area = 0.0
    for i in range(4):
        x1, y1 = float(pts[i][0]), float(pts[i][1])
        x2, y2 = float(pts[(i + 1) % 4][0]), float(pts[(i + 1) % 4][1])
        area += x1 * y2 - x2 * y1
    area = abs(area) / 2.0
    if area < max(64.0, w * h * 0.01):
        return False
    edges = [float(np.linalg.norm(pts[(i + 1) % 4] - pts[i])) for i in range(4)]
    if min(edges) < 8.0:
        return False
    return True


def warp_perspective(
    img: np.ndarray,
    corners: list[list[float]] | None,
    max_side: int = 4000,
) -> np.ndarray:
    """按四角（相对坐标）做透视矫正。corners 为 None 或几何无效时仅做尺寸限制。"""
    if corners is None:
        return _resize_max(img, max_side)

    h, w = img.shape[:2]
    src = rel_to_px(corners, w, h)
    if not _quad_usable(src, w, h):
        return _resize_max(img, max_side)

    wA = np.linalg.norm(src[1] - src[0])
    wB = np.linalg.norm(src[2] - src[3])
    hA = np.linalg.norm(src[3] - src[0])
    hB = np.linalg.norm(src[2] - src[1])
    out_w = max(int(round(max(wA, wB))), 8)
    out_h = max(int(round(max(hA, hB))), 8)
    if max(out_w, out_h) / max(1, min(out_w, out_h)) > 60:
        return _resize_max(img, max_side)

    dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], dtype=np.float32)
    try:
        M = cv2.getPerspectiveTransform(src, dst)
        out = cv2.warpPerspective(
            img, M, (out_w, out_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
        )
    except cv2.error:
        # 极端退化（三点共线等）时不让异常上抛，退回整图
        return _resize_max(img, max_side)
    return _resize_max(out, max_side)


def rotate(img: np.ndarray, degrees: int) -> np.ndarray:
    d = int(degrees) % 360
    if d == 0:
        return img
    if d == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if d == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if d == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), d, 1.0)
    cos, sin = abs(M[0, 0]), abs(M[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    M[0, 2] += nw / 2 - w / 2
    M[1, 2] += nh / 2 - h / 2
    return cv2.warpAffine(img, M, (nw, nh), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))


def shrink_corners(corners: list[list[float]], k: float = 0.006) -> list[list[float]]:
    """把四角沿中心方向内缩 k 比例。

    自动检测的四角通常落在纸张边缘外侧 1~3 像素，直接透视采样会把桌面背景
    带进成品。内缩千分之六（约 5~8 像素）可消除该边缘，且远小于正常页边距。
    """
    cx = sum(p[0] for p in corners) / 4.0
    cy = sum(p[1] for p in corners) / 4.0
    return [[cx + (p[0] - cx) * (1 - k), cy + (p[1] - cy) * (1 - k)] for p in corners]


def crop_margin(img: np.ndarray, ratio: float = 0.004) -> np.ndarray:
    """裁掉透视后常见的 1~3 像素黑/白边。"""
    h, w = img.shape[:2]
    dx, dy = int(w * ratio), int(h * ratio)
    if dx < 1 or dy < 1:
        return img
    return img[dy : h - dy, dx : w - dx]
