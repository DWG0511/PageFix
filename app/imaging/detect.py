"""文档边缘检测。

策略：多通道多方法并行生成候选四边形，按几何合理性打分择优。
比单一 Canny 更稳，在低对比、带阴影、背景杂乱的手机拍摄图上命中率明显更高。
"""
from __future__ import annotations

import cv2
import numpy as np

# 候选必须覆盖的最小面积比例，避免把纸张上的表格框当成文档边缘
MIN_AREA_RATIO = 0.12
MAX_AREA_RATIO = 0.999


def order_points(pts: np.ndarray) -> np.ndarray:
    """将四点排序为 左上 / 右上 / 右下 / 左下。"""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    rect = np.zeros((4, 2), dtype=np.float32)
    rect[0] = pts[np.argmin(s)]
    rect[2] = pts[np.argmax(s)]
    rect[1] = pts[np.argmin(d)]
    rect[3] = pts[np.argmax(d)]
    # 退化校验：四点若重复，回退为外接矩形
    if len({tuple(np.round(p, 1)) for p in rect}) < 4:
        x, y, w, h = cv2.boundingRect(pts)
        return np.array([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], dtype=np.float32)
    return rect


def _score(quad: np.ndarray, area_img: float, shape: tuple[int, int] | None = None) -> float:
    """几何评分：面积占比 + 直角程度 + 长宽比合理性 + 贴边惩罚。"""
    area = cv2.contourArea(quad)
    if area <= 0:
        return -1.0
    ratio = area / area_img
    if not (MIN_AREA_RATIO <= ratio <= MAX_AREA_RATIO):
        return -1.0

    # 贴边惩罚：几乎是整个画面边界的候选属于「底图轮廓」，不是纸张
    if shape is not None:
        h, w = shape
        tol_x, tol_y = w * 0.015, h * 0.015
        on_border = 0
        for x, y in quad:
            if x <= tol_x or x >= w - tol_x or y <= tol_y or y >= h - tol_y:
                on_border += 1
        if on_border >= 3:
            return -1.0
        if ratio > 0.97:
            return -1.0

    # 角度偏差（越接近 90° 越好）
    ang_err = 0.0
    for i in range(4):
        p0, p1, p2 = quad[i], quad[(i + 1) % 4], quad[(i + 2) % 4]
        v1, v2 = p1 - p0, p2 - p1
        n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
        if n1 < 1e-3 or n2 < 1e-3:
            return -1.0
        cos = float(np.clip(np.dot(v1, v2) / (n1 * n2), -1, 1))
        ang_err += abs(np.degrees(np.arccos(cos)) - 90.0)
    ang_score = max(0.0, 1.0 - ang_err / 90.0)

    w = (np.linalg.norm(quad[1] - quad[0]) + np.linalg.norm(quad[2] - quad[3])) / 2
    h = (np.linalg.norm(quad[3] - quad[0]) + np.linalg.norm(quad[2] - quad[1])) / 2
    if min(w, h) < 1:
        return -1.0
    ar = max(w, h) / min(w, h)
    ar_score = 1.0 if ar <= 2.2 else max(0.0, 2.2 / ar)

    return ratio * 2.0 + ang_score * 1.5 + ar_score * 0.5


def _candidates_from_mask(mask: np.ndarray) -> list[np.ndarray]:
    """从二值掩膜中提取近似四边形轮廓。"""
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    out: list[np.ndarray] = []
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
        peri = cv2.arcLength(c, True)
        for eps in (0.02, 0.03, 0.05, 0.08):
            approx = cv2.approxPolyDP(c, eps * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                out.append(approx.reshape(4, 2).astype(np.float32))
                break
            if 5 <= len(approx) <= 8:
                hull = cv2.convexHull(approx)
                peri2 = cv2.arcLength(hull, True)
                a2 = cv2.approxPolyDP(hull, 0.06 * peri2, True)
                if len(a2) == 4:
                    out.append(a2.reshape(4, 2).astype(np.float32))
                    break
    return out


def _masks(gray: np.ndarray) -> list[np.ndarray]:
    """生成多路二值掩膜，覆盖不同光照与对比度条件。"""
    h, w = gray.shape
    k = max(3, int(round(min(h, w) * 0.012)) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    masks: list[np.ndarray] = []

    blur = cv2.GaussianBlur(gray, (5, 5), 0)

    # 1) Canny 双阈值
    med = float(np.median(blur))
    lo, hi = max(10, int(med * 0.5)), min(255, int(med * 1.6))
    edges = cv2.Canny(blur, lo, hi)
    masks.append(cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel, iterations=2))

    # 2) 自适应阈值（对阴影敏感，但对低对比纸面有效）
    th = cv2.adaptiveThreshold(
        blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 51, 8
    )
    masks.append(cv2.morphologyEx(th, cv2.MORPH_CLOSE, kernel, iterations=2))

    # 3) Sobel 梯度幅值 + Otsu
    gx = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    mag = cv2.normalize(mag, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
    _, so = cv2.threshold(mag, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    masks.append(cv2.morphologyEx(so, cv2.MORPH_CLOSE, kernel, iterations=2))

    # 4) 亮度投影：纸张通常比背景亮，闭运算抹平整片纸面
    k2 = max(9, int(round(min(h, w) * 0.06)) | 1)
    big = cv2.getStructuringElement(cv2.MORPH_RECT, (k2, k2))
    closed = cv2.morphologyEx(blur, cv2.MORPH_CLOSE, big, iterations=2)
    _, bright = cv2.threshold(closed, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    masks.append(bright)

    return masks


def detect_document(bgr: np.ndarray, work_side: int = 900) -> tuple[list[list[float]], float]:
    """检测文档四角。

    返回 (corners, confidence)。corners 为相对坐标 [[x,y], ...] 顺序 左上/右上/右下/左下。
    未检出时返回整图四角，confidence=0。
    """
    h0, w0 = bgr.shape[:2]
    scale = min(1.0, work_side / max(h0, w0))
    small = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else bgr.copy()
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    area_img = float(gray.shape[0] * gray.shape[1])
    shape = gray.shape[:2]

    best: np.ndarray | None = None
    best_score = -1.0
    for mask in _masks(gray):
        for quad in _candidates_from_mask(mask):
            s = _score(quad, area_img, shape)
            if s > best_score:
                best, best_score = quad, s

    if best is None or best_score <= 0:
        return [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], 0.0

    quad = order_points(best)
    # 约束在画面内并留极小内缩，避免透视采样越界
    quad[:, 0] = np.clip(quad[:, 0], 0, gray.shape[1] - 1)
    quad[:, 1] = np.clip(quad[:, 1], 0, gray.shape[0] - 1)
    rel = quad / np.array([gray.shape[1], gray.shape[0]], dtype=np.float32)
    conf = float(np.clip(best_score / 4.0, 0, 1))
    return [[float(x), float(y)] for x, y in rel], conf
