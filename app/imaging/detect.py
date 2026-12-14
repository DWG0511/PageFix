"""文档边缘检测。

策略（2.0.2 修正）：多通道多方法并行生成候选四边形，按几何合理性排序，
再用「图像证据」做硬性否决——这是这次最关键的一处改动：

旧版只看几何（面积、直角、长宽比），而纸上印刷的表格框更接近矩形、面积也不小，
于是白纸在深色桌面上、纸张又占满画面时，经常把表格框当成纸张边界，
结果标题和签名区被裁掉。现在额外做一次页面区域分割（带光照归一化，
阴影/反光不影响阈值），然后沿每条候选边取「外侧→内侧」亮度剖面：

* 页边：外侧是桌面/键盘，亮度与内侧差异明显；
* 表格框：外侧仍是白纸，亮度接近且带印刷起伏 → 直接否决。

全部候选都被否决时返回整图四角（不裁切），宁可少裁也不裁掉内容。
"""
from __future__ import annotations

import cv2
import numpy as np

# 候选必须覆盖的最小面积比例，避免把纸张上的表格框当成文档边缘
MIN_AREA_RATIO = 0.12
MAX_AREA_RATIO = 0.999
# 页面区域已占满画面时的处理阈值（几乎无背景才守整图）
WHOLE_FRAME_RATIO = 0.985
# 一条画面边界上超过该比例的像素属于页面区域，认为纸张在这里出画
FRAME_TOUCH_RATIO = 0.45
# 候选边外侧「像纸」的比例超过该值就否决
INSIDE_PAGE_VETO = 0.3
# 裁掉的页面面积超过该比例，判为裁进纸里，改用外接旋转矩形
MAX_CUT_RATIO = 0.06

FULL_QUAD = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]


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
        if peri <= 0:
            continue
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


def _page_mask(gray: np.ndarray) -> tuple[np.ndarray | None, float]:
    """页面区域估计：光照归一化 + 最大亮连通块，返回 (掩膜, 画面占比)。"""
    h, w = gray.shape
    short = min(h, w)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    # 除以大尺度光照：阴影渐变、反光被压平，Otsu 才不会只切到半张纸
    base = cv2.GaussianBlur(blur, (0, 0), max(8.0, short * 0.16))
    rel = cv2.divide(blur, base, scale=128)

    k = max(9, int(round(short * 0.045)) | 1)
    closed = cv2.morphologyEx(
        rel, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)), iterations=2
    )
    _, mask = cv2.threshold(closed, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))

    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if n <= 1:
        return None, 0.0
    idx = int(np.argmax(stats[1:, cv2.CC_STAT_AREA])) + 1
    area = float(stats[idx, cv2.CC_STAT_AREA])
    ratio = area / float(h * w)
    if ratio < 0.12:
        return None, 0.0
    comp = (labels == idx).astype(np.uint8) * 255
    cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(comp)
    cv2.drawContours(filled, cnts, -1, 255, -1)
    return filled, float(np.count_nonzero(filled)) / float(h * w)


def _edge_profile(grayf: np.ndarray, quad: np.ndarray, dist: float) -> list[dict | None]:
    """每条边「外侧→内侧」的亮度剖面统计。"""
    h, w = grayf.shape
    c = quad.mean(axis=0)
    out: list[dict | None] = []
    d = float(max(4.0, dist))
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        e = b - a
        length = float(np.linalg.norm(e))
        if length < 16:
            out.append(None)
            continue
        u = e / length
        nrm = np.array([-u[1], u[0]], dtype=np.float32)
        if np.dot((a + b) / 2 - c, nrm) < 0:
            nrm = -nrm  # 统一指向外侧
        n = int(np.clip(length / 5.0, 16, 96))
        t = np.linspace(0.08, 0.92, n)
        pts = a[None, :] + e[None, :] * t[:, None]
        offs = np.arange(-d, d + 0.5, 1.0)
        xs = np.clip((pts[:, 0][None, :] + nrm[0] * offs[:, None]).round().astype(np.int32), 0, w - 1)
        ys = np.clip((pts[:, 1][None, :] + nrm[1] * offs[:, None]).round().astype(np.int32), 0, h - 1)
        vals = grayf[ys, xs]
        half = max(2, int(d * 0.5))
        out_zone, in_zone = vals[:half], vals[-half:]
        prof = vals.mean(axis=1)
        dprof = np.abs(np.diff(prof))
        out.append(
            {
                "in_mean": float(in_zone.mean()),
                "out_mean": float(out_zone.mean()),
                "out_std": float(out_zone.std()),
                "peak": float(dprof.max()) if dprof.size else 0.0,
                "pos": int(np.argmax(dprof)) - int(d) if dprof.size else 0,
            }
        )
    return out


def _inside_page_ratio(quad: np.ndarray, grayf: np.ndarray) -> float:
    """边界外侧「仍然像纸」的比例。纸内表格框会被这条判据否决。"""
    stats = [s for s in _edge_profile(grayf, quad, max(5.0, min(grayf.shape) * 0.018)) if s]
    if not stats:
        return 1.0
    hits = 0.0
    for s in stats:
        if abs(s["in_mean"] - s["out_mean"]) < 28 and s["out_mean"] > 120 and s["out_std"] > 8:
            hits += 1.0
    return hits / len(stats)


def _refine(quad: np.ndarray, grayf: np.ndarray) -> np.ndarray:
    """把四条边吸附到附近的真实梯度峰上，再做相邻边求交。"""
    h, w = grayf.shape
    r = max(4.0, min(h, w) * 0.02)
    stats = _edge_profile(grayf, quad, r)
    c = quad.mean(axis=0)
    lines = []
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        st = stats[i]
        if not st or st["peak"] < 14 or abs(st["pos"]) > r * 0.9:
            lines.append((a.copy(), b.copy()))
            continue
        e = b - a
        length = float(np.linalg.norm(e)) or 1.0
        u = e / length
        nrm = np.array([-u[1], u[0]], dtype=np.float32)
        if np.dot((a + b) / 2 - c, nrm) < 0:
            nrm = -nrm
        shift = float(np.clip(st["pos"], -r, r))
        lines.append((a + nrm * shift, b + nrm * shift))

    pts = []
    for i in range(4):
        p1, p2 = lines[(i - 1) % 4]
        p3, p4 = lines[i]
        d1, d2 = p2 - p1, p4 - p3
        den = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(den) < 1e-6:
            pts.append(quad[i])
            continue
        t = ((p3[0] - p1[0]) * d2[1] - (p3[1] - p1[1]) * d2[0]) / den
        pts.append(p1 + d1 * t)
    q = order_points(np.array(pts, np.float32))
    q[:, 0] = np.clip(q[:, 0], 0, w - 1)
    q[:, 1] = np.clip(q[:, 1], 0, h - 1)
    # 吸附后面积突变说明跳到了别的线上，放弃这次吸附
    if abs(cv2.contourArea(q)) < abs(cv2.contourArea(quad)) * 0.75:
        return quad
    return q


def _approx_quad(cnt: np.ndarray) -> np.ndarray | None:
    """把轮廓近似成四点，近似不出来返回 None。"""
    peri = cv2.arcLength(cnt, True)
    if peri <= 0:
        return None
    for eps in (0.01, 0.015, 0.02, 0.03, 0.05, 0.08):
        ap = cv2.approxPolyDP(cnt, eps * peri, True)
        if len(ap) == 4 and cv2.isContourConvex(ap):
            return order_points(ap.reshape(4, 2).astype(np.float32))
        if 5 <= len(ap) <= 10:
            hull = cv2.convexHull(ap)
            a2 = cv2.approxPolyDP(hull, 0.05 * cv2.arcLength(hull, True), True)
            if len(a2) == 4:
                return order_points(a2.reshape(4, 2).astype(np.float32))
    return None


def _bbox_quad(mask: np.ndarray) -> np.ndarray:
    """页面区域的外接旋转矩形（一定覆盖整片纸，不会裁进纸里）。"""
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cnt = max(cnts, key=cv2.contourArea)
    (cx, cy), (rw, rh), ang = cv2.minAreaRect(cnt)
    return order_points(cv2.boxPoints(((cx, cy), (rw, rh), ang)).astype(np.float32))


def _cut_bright(quad: np.ndarray, mask: np.ndarray) -> float:
    """四边形之外还剩多少页面面积（越大说明裁进了纸里）。"""
    m = np.zeros(mask.shape[:2], np.uint8)
    cv2.fillPoly(m, [quad.astype(np.int32)], 255)
    total = float(np.count_nonzero(mask))
    if total <= 0:
        return 1.0
    return float(np.count_nonzero((mask > 0) & (m == 0))) / total


def _side_lines(gray: np.ndarray) -> dict[str, tuple[float, float, float, float]] | None:
    """逐条边找「纸与背景的交界线」。

    思路：Hough 抽出长直线，按接近水平/垂直分类；四条边各自取最靠外的、
    且两侧亮度明显不同的一条。找不到的边不返回，由调用方退回画面边界。
    返回 {side: (x1, y1, x2, y2)}，side ∈ top/bottom/left/right。
    """
    h, w = gray.shape
    short = min(h, w)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    med = float(np.median(blur))
    edges = cv2.Canny(blur, max(30, int(med * 0.5)), min(255, int(med * 1.4)))
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=np.pi / 180,
        threshold=70,
        minLineLength=int(short * 0.32),
        maxLineGap=int(short * 0.03),
    )
    if lines is None:
        return None

    grayf = gray.astype(np.float32)
    best: dict[str, tuple[float, float, float, float, float]] = {}

    def evidence(x1, y1, x2, y2, nx, ny):
        """沿法向取两侧平均亮度，返回 (负侧, 正侧)。"""
        n = 40
        t = np.linspace(0.12, 0.88, n)
        xs = x1 + (x2 - x1) * t
        ys = y1 + (y2 - y1) * t
        off = max(4.0, short * 0.02)
        out = []
        for sign in (-1.0, 1.0):
            px = np.clip((xs + nx * off * sign).round().astype(np.int32), 0, w - 1)
            py = np.clip((ys + ny * off * sign).round().astype(np.int32), 0, h - 1)
            out.append(float(np.mean(grayf[py, px])))
        return out[0], out[1]

    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        ang = float(np.degrees(np.arctan2(y2 - y1, x2 - x1))) % 180.0
        length = float(np.hypot(x2 - x1, y2 - y1))
        if ang < 30 or ang > 150:  # 近水平
            nx, ny = 0.0, 1.0
            mid = (y1 + y2) / 2.0
            side = "top" if mid < h * 0.5 else "bottom"
            rank = mid if side == "top" else -mid
        elif 60 <= ang <= 120:  # 近垂直
            nx, ny = 1.0, 0.0
            mid = (x1 + x2) / 2.0
            side = "left" if mid < w * 0.5 else "right"
            rank = mid if side == "left" else -mid
        else:
            continue

        m_neg, m_pos = evidence(x1, y1, x2, y2, nx, ny)
        # 纸在四边形内侧：按边的朝向判断哪一侧该更亮
        inside, outside = (m_pos, m_neg) if side in ("top", "left") else (m_neg, m_pos)
        if inside - outside < 14:
            continue  # 内侧不比外侧亮，不是"纸与背景"的分界
        score = rank - length * 0.02
        prev = best.get(side)
        if prev is None or score < prev[0]:
            best[side] = (score, float(x1), float(y1), float(x2), float(y2))

    if len(best) < 3:
        return None
    return {k: v[1:] for k, v in best.items()}


def _quad_from_lines(lines: dict[str, tuple[float, float, float, float]], shape: tuple[int, int]):
    """用四条边所在直线求交，得到四角；缺的边用画面边界补齐。"""
    h, w = shape

    def as_line(side):
        if side in lines:
            x1, y1, x2, y2 = lines[side]
            return (np.array([x1, y1], np.float32), np.array([x2, y2], np.float32))
        if side == "top":
            return (np.array([0.0, 0.0], np.float32), np.array([float(w - 1), 0.0], np.float32))
        if side == "bottom":
            return (np.array([0.0, float(h - 1)], np.float32), np.array([float(w - 1), float(h - 1)], np.float32))
        if side == "left":
            return (np.array([0.0, 0.0], np.float32), np.array([0.0, float(h - 1)], np.float32))
        return (np.array([float(w - 1), 0.0], np.float32), np.array([float(w - 1), float(h - 1)], np.float32))

    def inter(l1, l2):
        p1, p2 = l1
        p3, p4 = l2
        d1, d2 = p2 - p1, p4 - p3
        den = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(den) < 1e-6:
            return None
        t = ((p3[0] - p1[0]) * d2[1] - (p3[1] - p1[1]) * d2[0]) / den
        return p1 + d1 * t

    top, bottom = as_line("top"), as_line("bottom")
    left, right = as_line("left"), as_line("right")
    pts = [inter(top, left), inter(top, right), inter(bottom, right), inter(bottom, left)]
    if any(p is None for p in pts):
        return None
    q = order_points(np.array(pts, np.float32))
    q[:, 0] = np.clip(q[:, 0], 0, w - 1)
    q[:, 1] = np.clip(q[:, 1], 0, h - 1)
    return q


def _page_quad(mask: np.ndarray, shape: tuple[int, int]) -> np.ndarray | None:
    """把页面区域变成可信的四角。

    轮廓近似出来的四边形先过一遍几何校验（凸、面积对得上掩膜、边长不退化），
    不合格就退回外接旋转矩形——宁可少贴合一点，也不给退化四边形。
    """
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    cnt = max(cnts, key=cv2.contourArea)
    mask_area = float(cv2.contourArea(cnt))
    if mask_area <= 0:
        return None

    x, y, bw, bh = cv2.boundingRect(cnt)
    cand = _approx_quad(cnt)
    if cand is not None:
        area = abs(cv2.contourArea(cand))
        ok_area = 0.78 <= area / mask_area <= 1.12
        ok_edge = True
        for i in range(4):
            a, b = cand[i], cand[(i + 1) % 4]
            if float(np.linalg.norm(b - a)) < 0.22 * max(8.0, min(bw, bh)):
                ok_edge = False
                break
        if ok_area and ok_edge:
            return order_points(cand)

    (cx, cy), (rw, rh), ang = cv2.minAreaRect(cnt)
    if rw < 8 or rh < 8:
        return None
    return order_points(cv2.boxPoints(((cx, cy), (rw, rh), ang)).astype(np.float32))


def _cover(quad: np.ndarray, mask: np.ndarray) -> float:
    """四边形覆盖了页面区域的多大比例。"""
    m = np.zeros(mask.shape[:2], np.uint8)
    cv2.fillPoly(m, [quad.astype(np.int32)], 255)
    total = float(np.count_nonzero(mask))
    if total <= 0:
        return 0.0
    return float(np.count_nonzero((m > 0) & (mask > 0))) / total


def _margins(quad: np.ndarray, shape: tuple[int, int]) -> list[float]:
    """四边到画面边界的相对距离：上 / 右 / 下 / 左。"""
    h, w = shape
    return [
        float(quad[:, 1].min()) / h,
        float(w - 1 - quad[:, 0].max()) / w,
        float(h - 1 - quad[:, 1].max()) / h,
        float(quad[:, 0].min()) / w,
    ]


def _quad_ok(quad: np.ndarray, shape: tuple[int, int]) -> bool:
    """四边形是否可用于透视变换：凸、面积合理、没有退化边。"""
    h, w = shape
    pts = quad.reshape(4, 2).astype(np.float32)
    if not cv2.isContourConvex(pts.reshape(-1, 1, 2)):
        return False
    area = abs(cv2.contourArea(pts))
    if not (MIN_AREA_RATIO <= area / float(h * w) <= 0.999):
        return False
    for i in range(4):
        if float(np.linalg.norm(pts[(i + 1) % 4] - pts[i])) < 24:
            return False
    return True


def _snap(quad: np.ndarray, touches: tuple[bool, bool, bool, bool], shape: tuple[int, int]) -> np.ndarray:
    """页面区域出画的那一侧直接贴到画面边界。"""
    h, w = shape
    q = quad.copy()
    if touches[0]:
        q[q[:, 1] < h * 0.15, 1] = 0
    if touches[1]:
        q[q[:, 0] > w * 0.85, 0] = w - 1
    if touches[2]:
        q[q[:, 1] > h * 0.85, 1] = h - 1
    if touches[3]:
        q[q[:, 0] < w * 0.15, 0] = 0
    return order_points(q)


def _side_touch(mask: np.ndarray) -> tuple[bool, bool, bool, bool]:
    """页面区域是否在四条画面边界上出画：上 / 右 / 下 / 左。"""
    h, w = mask.shape
    return (
        np.count_nonzero(mask[0, :]) / w >= FRAME_TOUCH_RATIO,
        np.count_nonzero(mask[:, w - 1]) / h >= FRAME_TOUCH_RATIO,
        np.count_nonzero(mask[h - 1, :]) / w >= FRAME_TOUCH_RATIO,
        np.count_nonzero(mask[:, 0]) / h >= FRAME_TOUCH_RATIO,
    )


def detect_document(bgr: np.ndarray, work_side: int = 1000) -> tuple[list[list[float]], float]:
    """检测文档四角。

    返回 (corners, confidence)。corners 为相对坐标 [[x,y], ...] 顺序 左上/右上/右下/左下。
    未检出、或判断「整张画面就是纸」时返回整图四角，confidence=0。
    """
    h0, w0 = bgr.shape[:2]
    if h0 < 24 or w0 < 24:
        return [c[:] for c in FULL_QUAD], 0.0

    scale = min(1.0, work_side / max(h0, w0))
    small = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else bgr.copy()
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    grayf = gray.astype(np.float32)
    area_img = float(gray.shape[0] * gray.shape[1])
    shape = gray.shape[:2]

    # 路线一：逐条边找「纸与背景的分界线」。这是纸拍得很大、只露出部分纸边时
    # 唯一靠谱的做法——亮度分割在这种图上会把背景一起算进纸里。
    side_lines = _side_lines(gray)
    if side_lines:
        lq = _quad_from_lines(side_lines, shape)
        if lq is not None and _quad_ok(lq, shape):
            trims = _margins(lq, shape)
            if max(trims) >= 0.015:
                rel = lq / np.array([shape[1], shape[0]], dtype=np.float32)
                conf = 0.55 + 0.1 * len(side_lines)
                return [[float(x), float(y)] for x, y in rel], float(min(0.95, conf))

    # 路线二：页面区域本身就是答案。纸被拍满画面时也照样按纸边裁，
    # 裁掉的是桌面/键盘那一条背景；只有四边都裁不动时才退回整图。
    page, coverage = _page_mask(gray)
    # 整张画面都是纸（拍得太近）：没有可裁的背景，直接不给四角
    if coverage >= WHOLE_FRAME_RATIO:
        return [c[:] for c in FULL_QUAD], 0.0

    if page is not None:
        pq = _page_quad(page, shape)
        if pq is not None:
            pq = _snap(pq, _side_touch(page), shape)
            pq = _refine(pq, grayf)
            # 裁进去的纸面面积太多时，改用页面区域的外接旋转矩形
            if _cut_bright(pq, page) > MAX_CUT_RATIO:
                pq = _snap(_bbox_quad(page), _side_touch(page), shape)
            ok = _quad_ok(pq, shape) and _cover(pq, page) >= 0.9
            trims = _margins(pq, shape)
            if ok and max(trims) >= 0.015 and _cut_bright(pq, page) <= MAX_CUT_RATIO:
                rel = pq / np.array([shape[1], shape[0]], dtype=np.float32)
                return [[float(x), float(y)] for x, y in rel], float(np.clip(0.55 + 2.0 * max(trims), 0, 1))

    candidates: list[np.ndarray] = []
    for mask in _masks(gray):
        candidates.extend(_candidates_from_mask(mask))
    if page is not None:
        candidates.extend(_candidates_from_mask(page))

    scored: list[tuple[float, np.ndarray]] = []
    for quad in candidates:
        quad = order_points(quad)
        s = _score(quad, area_img, shape)
        if s <= 0:
            continue
        # 硬性否决：边界外侧还是纸，说明这条"边"在纸里面（典型是印刷表格框）
        if _inside_page_ratio(quad, grayf) > INSIDE_PAGE_VETO:
            continue
        # 有页面掩膜时，候选不能只覆盖页面的一小块
        if page is not None:
            m = np.zeros(shape, np.uint8)
            cv2.fillPoly(m, [quad.astype(np.int32)], 255)
            inter = np.count_nonzero((m > 0) & (page > 0))
            cover = inter / max(1.0, float(np.count_nonzero(page)))
            if cover < 0.68:
                continue
            s *= 0.6 + 0.4 * cover
        scored.append((s, quad))

    if not scored:
        return [c[:] for c in FULL_QUAD], 0.0

    scored.sort(key=lambda t: t[0], reverse=True)
    best_score, quad = scored[0]

    refined = _refine(quad, grayf)
    if _inside_page_ratio(refined, grayf) <= INSIDE_PAGE_VETO and _score(refined, area_img, shape) > 0:
        quad = refined

    quad[:, 0] = np.clip(quad[:, 0], 0, shape[1] - 1)
    quad[:, 1] = np.clip(quad[:, 1], 0, shape[0] - 1)
    quad = order_points(quad)

    # 四边几乎贴满画面：等同整图，交给后续按整图渲染
    margins = [
        float(quad[:, 1].min()) / shape[0],
        float(shape[1] - 1 - quad[:, 0].max()) / shape[1],
        float(shape[0] - 1 - quad[:, 1].max()) / shape[0],
        float(quad[:, 0].min()) / shape[1],
    ]
    if max(margins) < 0.015:
        return [c[:] for c in FULL_QUAD], 0.0

    rel = quad / np.array([shape[1], shape[0]], dtype=np.float32)
    conf = float(np.clip(best_score / 4.0, 0, 1))
    return [[float(x), float(y)] for x, y in rel], conf
