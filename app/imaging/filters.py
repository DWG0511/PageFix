"""扫描滤镜：模拟实体扫描仪的清洁感。

实现要点：
- 去阴影 = 光照估计 + 逐通道除法补偿（比简单阈值法更保色）
- 黑白 = Sauvola 局部自适应二值化（低对比、阴影区不糊）
- 增强 = 去阴影 → 白平衡 → CLAHE → 轻锐化
"""
from __future__ import annotations

import logging

import cv2
import numpy as np

logger = logging.getLogger("pagefix")

FILTER_KEYS = ("original", "enhance", "bw", "gray", "shadow", "contract", "sharpen")


def _blur3(img: np.ndarray, sigma: float) -> np.ndarray:
    return cv2.GaussianBlur(img, (0, 0), sigma)


def _bg_kernel(img: np.ndarray) -> float:
    h, w = img.shape[:2]
    return max(9.0, min(h, w) / 22.0)


def illumination_correct(bgr: np.ndarray, target: int = 238) -> np.ndarray:
    """逐通道光照补偿：估计低频背景后做除法，消除阴影与渐晕。

    背景在 1/4 分辨率上估计再上采样，精度无损但速度快一个数量级。
    """
    h, w = bgr.shape[:2]
    small = cv2.resize(
        bgr, (max(1, w // 4), max(1, h // 4)), interpolation=cv2.INTER_AREA
    ).astype(np.float32)
    sigma = max(3.0, min(small.shape[:2]) / 22.0)
    bg_small = cv2.GaussianBlur(small, (0, 0), sigma)
    bg = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR)
    bg = np.maximum(bg, 1.0)
    out = bgr.astype(np.float32) / bg * target
    return np.clip(out, 0, 255).astype(np.uint8)


def denoise(bgr: np.ndarray, strength: float = 1.0) -> np.ndarray:
    """边缘保留降噪。去阴影的除法会放大高频噪声，必须先降噪。"""
    d = int(5 + 2 * strength)
    return cv2.bilateralFilter(bgr, d, 18 * strength, 5 * strength)


def levels(
    bgr: np.ndarray,
    black_pct: float = 1.5,
    white_pct: float = 90.0,
    out_black: int = 0,
    out_white: int = 252,
) -> np.ndarray:
    """按亮度分位数做色阶拉伸：纸白推到纯白，字黑压到纯黑，保持色彩。

    用统一的 LUT 作用于三通道，避免逐通道拉伸造成偏色。
    """
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    lo, hi = np.percentile(gray, [black_pct, white_pct])
    if hi - lo < 10:
        return bgr
    hi = max(hi, 120.0)
    lut = (np.arange(256, dtype=np.float32) - lo) * ((out_white - out_black) / (hi - lo)) + out_black
    lut = np.clip(lut, 0, 255).astype(np.uint8)
    return cv2.LUT(bgr, lut)


def white_balance(bgr: np.ndarray) -> np.ndarray:
    """灰度世界 + 亮度上限保护，避免纯色文档被拉偏。"""
    f = bgr.astype(np.float32)
    means = f.reshape(-1, 3).mean(axis=0)
    if np.min(means) < 12:
        return bgr
    gray_mean = float(means.mean())
    gain = gray_mean / np.maximum(means, 1e-3)
    gain = np.clip(gain, 0.85, 1.18)
    out = np.clip(f * gain.reshape(1, 1, 3), 0, 255).astype(np.uint8)
    return out


def clahe_color(bgr: np.ndarray, clip: float = 2.0) -> np.ndarray:
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8)).apply(l)
    return cv2.cvtColor(cv2.merge([l, a, b]), cv2.COLOR_LAB2BGR)


def unsharp(bgr: np.ndarray, amount: float = 0.6, sigma: float = 1.2) -> np.ndarray:
    f = bgr.astype(np.float32)
    blur = _blur3(f, sigma)
    out = f + amount * (f - blur)
    return np.clip(out, 0, 255).astype(np.uint8)


def whiten(bgr: np.ndarray, threshold: int = 218, target: int = 250) -> np.ndarray:
    """把接近白的纸面推到纯白，去掉灰蒙感。"""
    f = bgr.astype(np.float32)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    mask = gray >= threshold
    out = f.copy()
    out[mask] = out[mask] * 0.25 + np.array([target, target, target], dtype=np.float32) * 0.75
    return np.clip(out, 0, 255).astype(np.uint8)


def sauvola(gray: np.ndarray, window: int = 25, k: float = 0.18, r: float = 128.0) -> np.ndarray:
    gf = gray.astype(np.float32)
    w = max(9, int(window) | 1)
    mean = cv2.boxFilter(gf, -1, (w, w), normalize=True)
    sq = cv2.boxFilter(gf * gf, -1, (w, w), normalize=True)
    std = np.sqrt(np.maximum(sq - mean * mean, 0.0))
    thresh = mean * (1.0 + k * (std / r - 1.0))
    out = np.where(gf > thresh, 255, 0).astype(np.uint8)
    # 极平坦区域（纯白纸面）直接置白，抑制噪点
    out[std < 6.0] = 255
    return out


def to_bw(bgr: np.ndarray) -> np.ndarray:
    g = cv2.cvtColor(illumination_correct(bgr), cv2.COLOR_BGR2GRAY)
    g = cv2.medianBlur(g, 3)
    binimg = sauvola(g, window=max(15, int(min(g.shape) / 28) | 1), k=0.17)
    return cv2.cvtColor(binimg, cv2.COLOR_GRAY2BGR)


def to_gray(bgr: np.ndarray) -> np.ndarray:
    g = cv2.cvtColor(illumination_correct(bgr), cv2.COLOR_BGR2GRAY)
    g = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(g)
    return cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)


def enhance(bgr: np.ndarray) -> np.ndarray:
    out = denoise(bgr, 1.0)
    out = illumination_correct(out, target=240)
    out = white_balance(out)
    out = levels(out, black_pct=1.5, white_pct=88, out_white=253)
    out = unsharp(out, 0.35, 1.0)
    return out


def shadow_free(bgr: np.ndarray) -> np.ndarray:
    out = denoise(bgr, 1.2)
    out = illumination_correct(out, target=232)
    out = white_balance(out)
    out = levels(out, black_pct=2.0, white_pct=86, out_white=250)
    return out


def contract(bgr: np.ndarray) -> np.ndarray:
    """合同/票据：白底更狠、笔画更实，适合打印与归档。"""
    out = denoise(bgr, 1.0)
    out = illumination_correct(out, target=245)
    out = white_balance(out)
    out = levels(out, black_pct=0.8, white_pct=92, out_white=254)
    out = unsharp(out, 0.6, 1.0)
    return out


def sharpen(bgr: np.ndarray) -> np.ndarray:
    out = denoise(bgr, 0.6)
    out = clahe_color(out, 1.4)
    return unsharp(out, 0.9, 1.0)


_DISPATCH = {
    "original": lambda x: x,
    "enhance": enhance,
    "bw": to_bw,
    "gray": to_gray,
    "shadow": shadow_free,
    "contract": contract,
    "sharpen": sharpen,
}


def apply_filter(bgr: np.ndarray, name: str) -> np.ndarray:
    fn = _DISPATCH.get(name or "original", _DISPATCH["original"])
    try:
        return fn(bgr)
    except Exception:
        # 不让单张图拖垮整个请求，但要留痕：否则用户只看到“滤镜没效果”
        logger.warning("滤镜 %s 执行失败，已回退原图", name, exc_info=True)
        return bgr


def add_watermark(
    bgr: np.ndarray,
    text: str,
    opacity: float = 0.16,
    angle: float = 24.0,
) -> np.ndarray:
    """平铺斜向文字水印。

    先把文字渲染成一张小图再旋转，而不是旋转整页图层：
    4000px 的页面若整层旋转，会多占上百 MB 内存，NAS 上很容易被 OOM。
    """
    if not text.strip():
        return bgr
    from PIL import Image, ImageDraw, ImageFont

    from ..config import find_font

    h, w = bgr.shape[:2]
    size = max(18, int(min(w, h) / 26))
    font_path = find_font()
    try:
        font = ImageFont.truetype(font_path, size) if font_path else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    bbox = probe.textbbox((0, 0), text, font=font)
    tw, th = max(1, bbox[2] - bbox[0]), max(1, bbox[3] - bbox[1])
    alpha = int(255 * max(0.02, min(0.6, opacity)))

    mark = Image.new("RGBA", (tw + 12, th + 12), (0, 0, 0, 0))
    ImageDraw.Draw(mark).text((6 - bbox[0], 6 - bbox[1]), text, font=font, fill=(120, 120, 120, alpha))
    mark = mark.rotate(angle, resample=Image.BICUBIC, expand=True)

    step_x = max(60, int(mark.width * 1.05) + 30)
    step_y = max(80, int(mark.height * 1.5) + 50)
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    # 只用非负坐标落图：既避免部分 Pillow 版本对负偏移报错，也保证左上角有覆盖
    for y in range(0, h, step_y):
        for x in range(0, w, step_x):
            layer.alpha_composite(mark, (x, y))

    base = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)).convert("RGBA")
    base.alpha_composite(layer)
    return cv2.cvtColor(np.array(base.convert("RGB")), cv2.COLOR_RGB2BGR)
