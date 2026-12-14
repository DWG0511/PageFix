"""PDF 导出：A4 版式 / 原尺寸，可选 OCR 文本层（可搜索 PDF）。"""
from __future__ import annotations

import io
import logging
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger("pagefix")

A4_MM = (210.0, 297.0)


def _load(path) -> np.ndarray:
    """读取图像，支持文件路径或已编码的图像字节。"""
    if isinstance(path, (bytes, bytearray, memoryview)):
        data = np.frombuffer(bytes(path), dtype=np.uint8)
    else:
        data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法读取图片: {path if not isinstance(path, (bytes, bytearray)) else '<bytes>'}")
    return img


def _to_jpeg_bytes(img: np.ndarray, dpi: int, quality: int = 88) -> bytes:
    """编码为 JPEG 并写入 DPI 元数据（img2pdf 依赖该信息定页面尺寸）。"""
    from PIL import Image

    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    im = Image.fromarray(rgb)
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=quality, dpi=(dpi, dpi), optimize=True, progressive=True)
    return out.getvalue()


def compose_a4(img: np.ndarray, dpi: int = 200, margin_mm: float = 8.0) -> tuple[np.ndarray, tuple[float, float, float]]:
    """把整页图等比缩放到 A4 白底上。

    返回 (a4画布, (offset_x, offset_y, scale))，scale 表示 1 像素图对应多少画布像素。
    """
    pw = int(round(A4_MM[0] / 25.4 * dpi))
    ph = int(round(A4_MM[1] / 25.4 * dpi))
    m = int(round(margin_mm / 25.4 * dpi))
    canvas = np.full((ph, pw, 3), 255, dtype=np.uint8)

    h, w = img.shape[:2]
    avail_w, avail_h = pw - 2 * m, ph - 2 * m
    s = min(avail_w / w, avail_h / h)
    nw, nh = max(1, int(w * s)), max(1, int(h * s))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    # 水平、垂直都居中：旧版只居中横向，页面总贴在顶部页边距上
    ox, oy = (pw - nw) // 2, m + (avail_h - nh) // 2
    canvas[oy : oy + nh, ox : ox + nw] = resized
    return canvas, (float(ox), float(oy), float(s))


def build_pdf(
    images: list,
    out_path: Path,
    mode: str = "a4",
    dpi: int = 200,
    ocr_pages: list[list[dict]] | None = None,
    font_path: str | None = None,
) -> dict:
    """生成 PDF。ocr_pages 与 images 等长，元素为该页 OCR 结果，用于文本层。

    使用 Pillow 原生 PDF 输出：JPEG 直接以 DCTDecode 嵌入，不二次压缩，
    也不依赖 img2pdf / pikepdf 这类在部分平台需要编译的库。
    """
    from PIL import Image

    out_path.parent.mkdir(parents=True, exist_ok=True)
    imgs = []
    layout: list[tuple[float, float, float]] = []  # (ox, oy, scale) 仅 A4 模式有意义

    for p in images:
        img = _load(p)
        if mode == "a4":
            page, meta = compose_a4(img, dpi=dpi)
            blob = _to_jpeg_bytes(page, dpi, quality=82)
            layout.append(meta)
        else:
            blob = _to_jpeg_bytes(img, dpi, quality=82)
            layout.append((0.0, 0.0, 1.0))
        im = Image.open(io.BytesIO(blob))
        im.load()
        imgs.append(im)

    if not imgs:
        raise ValueError("没有可导出的页面")

    imgs[0].save(
        str(out_path),
        format="PDF",
        resolution=float(dpi),
        save_all=True,
        append_images=imgs[1:],
        quality=88,
    )

    text_added = 0
    # 注意：不能以 font_path 是否存在作为前置条件。
    # 没有系统字体时由 _add_text_layer 内部回退到内置 CJK 字体，
    # 否则 NAS 这类精简系统上的可搜索 PDF 会静默丢失文字层。
    if ocr_pages:
        try:
            text_added = _add_text_layer(out_path, ocr_pages, layout, dpi, font_path)
        except Exception:
            # 文字层失败不应连带整个 PDF 导出失败：图已经是可用的
            logger.warning("可搜索 PDF 的文字层写入失败，已只导出图像", exc_info=True)

    return {
        "path": str(out_path),
        "pages": len(images),
        "text_layer": text_added > 0,
        "text_pages": text_added,
    }


def _add_text_layer(
    pdf_path: Path,
    ocr_pages: list[list[dict]],
    layout: list[tuple[float, float, float]],
    dpi: int,
    font_path: str,
) -> int:
    """在图片上叠加不可见文本层，使 PDF 可搜索/可复制。"""
    try:
        import pymupdf as fitz  # PyMuPDF >= 1.24
    except ImportError:  # 兼容旧版
        try:
            import fitz  # type: ignore
        except ImportError:
            return 0

    doc = fitz.open(str(pdf_path))
    added = 0
    px2pt = 72.0 / dpi  # 每像素对应的 PDF 点

    # 字体只加载一次：优先系统字体，没有则用 MuPDF 内置 CJK 字体
    # （Droid Sans Fallback）。NAS 类精简系统通常不带中文字体文件，
    # 内置字体保证文字层仍然可检索；随后由 subset_fonts() 裁剪到实际字形。
    try:
        if font_path and Path(font_path).exists():
            cjk_font = fitz.Font(fontfile=str(font_path))
        else:
            cjk_font = fitz.Font("cjk")
    except Exception:
        cjk_font = None

    for i, page in enumerate(doc):
        if i >= len(ocr_pages) or not ocr_pages[i]:
            continue
        ox, oy, s = layout[i]
        writer = fitz.TextWriter(page.rect)
        wrote = 0
        for item in ocr_pages[i]:
            box = item["box"]
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            if x1 - x0 < 1 or y1 - y0 < 1:
                continue
            if s <= 0:
                continue
            # 图像像素 -> 页面点
            bx0 = ox * px2pt + (x0 * s) * px2pt
            by0 = oy * px2pt + (y0 * s) * px2pt
            bh = (y1 - y0) * s * px2pt
            fontsize = max(1.5, bh * 0.82)
            pt = (bx0, by0 + bh * 0.82)
            try:
                if cjk_font is not None:
                    writer.append(pt, item["text"], font=cjk_font, fontsize=fontsize)
                else:
                    writer.append(pt, item["text"], fontsize=fontsize)
                wrote += 1
            except Exception:
                continue
        if wrote:
            try:
                writer.write_text(page, render_mode=3)  # 3 = 不可见，仅用于检索
                added += 1
            except Exception:
                pass

    # 只保留实际用到的字形。中文字体全量嵌入会让单页 PDF 膨胀到 10MB 以上
    try:
        doc.subset_fonts()
    except Exception:
        pass

    # PyMuPDF 不允许非增量方式覆盖原文件，先写临时文件再替换
    tmp_path = pdf_path.with_suffix(".layer.tmp")
    try:
        doc.save(str(tmp_path), deflate=True, garbage=3, deflate_images=True)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        doc.close()
    tmp_path.replace(pdf_path)
    return added
