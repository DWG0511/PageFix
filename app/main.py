"""正页 PageFix —— 自托管文档扫描工作台。

一套服务同时服务 Windows 本地与飞牛 NAS（Docker）：
浏览器负责交互，服务端负责检测、矫正、滤镜、OCR 与导出。
"""
from __future__ import annotations

import base64
import hmac
import io
import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import cv2
import numpy as np
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config, storage
from .exporter import TEMPLATES, build_pdf, compose_sheet, export_long_image, export_zip, grid_to_xlsx
from .imaging import (
    add_watermark,
    apply_filter,
    crop_margin,
    detect_document,
    rotate,
    shrink_corners,
    warp_perspective,
)
from .ocr.engine import OcrEngine
from .ocr.table import build_table, grid_to_markdown

VERSION = "2.0.6"
APP_NAME = "正页 PageFix"

logger = logging.getLogger("pagefix")

app = FastAPI(title=APP_NAME, version=VERSION, docs_url="/api/docs", openapi_url="/api/openapi.json")
config.ensure_dirs()
storage.init()


def _unauthorized() -> JSONResponse:
    """统一的 401 响应，带 Basic 挑战，让浏览器弹出登录框。"""
    return JSONResponse(
        status_code=401,
        content={"error": "需要访问密码"},
        headers={"WWW-Authenticate": 'Basic realm="PageFix", charset="UTF-8"'},
    )


@app.middleware("http")
async def access_guard(request: Request, call_next):
    """访问鉴权：所有页面、静态资源与 API 均需密码。

    密码由 PAGEFIX_ACCESS_PASSWORD 提供（飞牛打包来自向导 wizard_access_password）。
    未配置密码时直接放行，兼容本地开发；打包环境由向导强制填写，不会出现空密码。
    /api/health 保持免鉴权，供生命周期脚本检测服务就绪。
    """
    password = config.ACCESS_PASSWORD
    if not password or request.url.path == "/api/health":
        return await call_next(request)

    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        return _unauthorized()
    try:
        decoded = base64.b64decode(header.split(" ", 1)[1], validate=True).decode("utf-8")
        _user, supplied = decoded.split(":", 1)
    except (ValueError, UnicodeDecodeError):
        return _unauthorized()
    if not hmac.compare_digest(supplied, password):
        return _unauthorized()
    return await call_next(request)


@app.get("/files/{file_path:path}", include_in_schema=False)
def serve_media(file_path: str) -> FileResponse:
    """提供数据目录内的图片与导出文件。显式路由以便做路径越界校验与缓存控制。"""
    base = config.DOCS_DIR
    target = (base / file_path).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise HTTPException(404, "文件不存在")
    if not target.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(target), headers={"Cache-Control": "public, max-age=604800"})


# ---------------------------------------------------------------- 图像处理流水线

def _imread(path: Path) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法解码图片: {path.name}")
    return img


def _imwrite(img: np.ndarray, path: Path, quality: int = 92) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("图像编码失败")
    buf.tofile(str(path))


def _resize_max(img: np.ndarray, side: int) -> np.ndarray:
    h, w = img.shape[:2]
    if max(h, w) <= side:
        return img
    s = side / max(h, w)
    return cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)


def _normalize_upload(raw: bytes) -> np.ndarray:
    """解码上传图，按 EXIF 方向摆正，透明区铺白，并限制最大边。"""
    from PIL import Image, ImageOps

    try:
        pil = Image.open(io.BytesIO(raw))
        pil = ImageOps.exif_transpose(pil)
        if pil.mode in ("RGBA", "LA") or (pil.mode == "P" and "transparency" in pil.info):
            # 透明区不能直接丢 alpha（会变成黑底），先合成到白纸上
            rgba = pil.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            pil = Image.alpha_composite(bg, rgba)
        pil = pil.convert("RGB")
        img = cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)
    except Exception:
        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(400, "不支持的图片格式（HEIC/HEIF 需先转成 JPG，或用系统「存储为」导出）")
    return _resize_max(img, config.FULL_MAX_SIDE)


def _valid_corners(cs: Any) -> bool:
    """四角是否可用于透视变换：四点互不重合，且归一化面积不小于 1%。"""
    try:
        pts = [(float(p[0]), float(p[1])) for p in cs]
    except (TypeError, ValueError, IndexError):
        return False
    if len(pts) != 4:
        return False
    if len({(round(x, 4), round(y, 4)) for x, y in pts}) < 4:
        return False
    area = 0.0
    for i in range(4):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % 4]
        area += x1 * y2 - x2 * y1
    return abs(area) / 2.0 >= 0.01


def _render_page(doc_id: str, page: dict) -> dict:
    """根据 source + corners + rotation + filter 重新生成 full / preview / thumb。"""
    pdir = storage.page_dir(doc_id, page["id"])
    src = pdir / page["src"]
    img = _imread(src)

    corners = page.get("corners")
    if corners and not _valid_corners(corners):
        # 四角被拖到重合/自交时退回整图，绝不让 cv2 抛异常打断整个请求
        logger.warning("页面 %s 的四角无效，回退为整图", page["id"])
        corners = None
    if corners:
        corners = shrink_corners(corners, 0.006)
    try:
        warped = warp_perspective(img, corners, max_side=config.FULL_MAX_SIDE)
    except Exception:
        logger.exception("透视矫正失败，回退为整图：%s", page["id"])
        warped = _resize_max(img, config.FULL_MAX_SIDE)
    warped = crop_margin(warped)
    if page.get("rotation"):
        warped = rotate(warped, int(page["rotation"]))
    out = apply_filter(warped, page.get("filter") or "original")

    _imwrite(out, pdir / "full.jpg", quality=93)
    _imwrite(_resize_max(out, config.PREVIEW_MAX_SIDE), pdir / "preview.jpg", quality=88)
    _imwrite(_resize_max(out, 420), pdir / "thumb.jpg", quality=82)

    h, w = out.shape[:2]
    return {
        "preview": f"/files/{doc_id}/pages/{page['id']}/preview.jpg",
        "thumb": f"/files/{doc_id}/pages/{page['id']}/thumb.jpg",
        "width": w,
        "height": h,
        "mtime": int(time.time() * 1000),
    }


# ---------------------------------------------------------------- 基础信息

@app.get("/api/meta")
def meta() -> dict:
    eng = OcrEngine.instance()
    return {
        "app": APP_NAME,
        "version": VERSION,
        "filters": [{"key": k, "label": v} for k, v in config.FILTERS],
        "templates": [{"key": k, **v} for k, v in TEMPLATES.items()],
        "ocr": {"ready": eng.ready, "backend": eng.backend, "error": eng.error},
        "limits": {"max_upload_mb": config.MAX_UPLOAD_MB},
    }


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "version": VERSION, "data_dir": str(config.DATA_DIR)}


# ---------------------------------------------------------------- 文档

@app.get("/api/documents")
def api_list_docs() -> list[dict]:
    return storage.list_docs()


@app.post("/api/documents")
def api_create_doc(payload: dict = Body(default={})) -> dict:
    name = (payload or {}).get("name") or time.strftime("扫描 %Y-%m-%d %H:%M")
    return storage.create_doc(name)


@app.get("/api/documents/{doc_id}")
def api_get_doc(doc_id: str) -> dict:
    d = storage.get_doc(doc_id, with_ocr=True)
    if not d:
        raise HTTPException(404, "文档不存在")
    for p in d["pages"]:
        pdir = f"/files/{doc_id}/pages/{p['id']}"
        p["preview"] = f"{pdir}/preview.jpg"
        p["thumb"] = f"{pdir}/thumb.jpg"
        p["source"] = f"{pdir}/source.jpg"
        p["full"] = f"{pdir}/full.jpg"
    return d


@app.patch("/api/documents/{doc_id}")
def api_rename_doc(doc_id: str, payload: dict = Body(...)) -> dict:
    if not storage.get_doc(doc_id):
        raise HTTPException(404, "文档不存在")
    storage.rename_doc(doc_id, str(payload.get("name") or "未命名扫描")[:120])
    return {"ok": True}


@app.delete("/api/documents/{doc_id}")
def api_delete_doc(doc_id: str) -> dict:
    if not storage.get_doc(doc_id):
        raise HTTPException(404, "文档不存在")
    storage.delete_doc(doc_id)
    return {"ok": True}


@app.post("/api/documents/{doc_id}/purge")
def api_purge_doc(doc_id: str) -> dict:
    """关闭页面时清理文档（sendBeacon 仅支持 POST），幂等。

    只删除该文档目录（页面图与导出物）；文档不存在时也返回成功，
    避免页面卸载时的重复/延迟请求报错。
    """
    if storage.get_doc(doc_id):
        storage.delete_doc(doc_id)
    return {"ok": True}


@app.post("/api/documents/{doc_id}/pages")
async def api_upload_pages(
    doc_id: str,
    files: list[UploadFile] = File(...),
    filter_name: str = Form("enhance"),
    auto_detect: bool = Form(True),
) -> dict:
    if not storage.get_doc(doc_id):
        raise HTTPException(404, "文档不存在")
    if filter_name not in {k for k, _ in config.FILTERS}:
        filter_name = "enhance"

    # 先把整批读完并校验大小，再动数据库：避免第 3 张超限时前两张已经入库
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    raws: list[bytes] = []
    for f in files:
        raw = await f.read()
        if not raw:
            continue
        if len(raw) > limit:
            raise HTTPException(413, f"「{f.filename or '图片'}」超过 {config.MAX_UPLOAD_MB}MB，请压缩后再导入")
        raws.append(raw)

    created = []
    for raw in raws:
        def _work(r: bytes = raw) -> dict:
            img = _normalize_upload(r)
            corners, conf = ([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], 0.0)
            if auto_detect:
                corners, conf = detect_document(img)
            ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
            if not ok:
                raise HTTPException(400, "图片编码失败，请换一张图片重试")
            page = storage.add_page(doc_id, buf.tobytes(), corners, filter_name)
            page["corners"] = storage.get_page(page["id"])["corners"]
            info = _render_page(doc_id, storage.get_page(page["id"]))
            return {**page, **info, "confidence": round(float(conf), 3)}

        created.append(await run_in_threadpool(_work))

    return {"pages": created}


@app.post("/api/pages/{page_id}/reprocess")
async def api_reprocess(page_id: str, payload: dict = Body(default={})) -> dict:
    page = storage.get_page(page_id)
    if not page:
        raise HTTPException(404, "页面不存在")

    fields: dict[str, Any] = {}
    if "corners" in payload and payload["corners"]:
        cs = payload["corners"]
        if len(cs) != 4:
            raise HTTPException(400, "corners 需要 4 个点")
        try:
            clamped = [[float(max(0.0, min(1.0, p[0]))), float(max(0.0, min(1.0, p[1])))] for p in cs]
        except (TypeError, ValueError, IndexError):
            raise HTTPException(400, "corners 格式不正确")
        if not _valid_corners(clamped):
            raise HTTPException(400, "四角位置异常（有重合或面积过小），请重新拖动")
        fields["corners"] = clamped
    if "rotation" in payload:
        try:
            fields["rotation"] = int(payload["rotation"]) % 360
        except (TypeError, ValueError):
            raise HTTPException(400, "rotation 必须是整数角度")
    if "filter" in payload and payload["filter"] in {k for k, _ in config.FILTERS}:
        fields["filter"] = payload["filter"]

    # 几何或滤镜变化后 OCR 结果失效
    if any(k in fields for k in ("corners", "rotation", "filter")):
        fields["ocr_json"] = None

    storage.update_page(page_id, **fields)
    page = storage.get_page(page_id)
    info = await run_in_threadpool(_render_page, page["doc_id"], page)
    return {
        "page": {
            "id": page["id"],
            "corners": page["corners"],
            "rotation": page["rotation"],
            "filter": page["filter"],
            **info,
        }
    }


@app.post("/api/pages/{page_id}/redetect")
async def api_redetect(page_id: str) -> dict:
    """对已有页面重新执行自动边界检测。"""
    page = storage.get_page(page_id)
    if not page:
        raise HTTPException(404, "页面不存在")
    src = storage.page_dir(page["doc_id"], page_id) / page["src"]

    def _work() -> dict:
        img = _imread(src)
        corners, conf = detect_document(img)
        storage.update_page(page_id, corners=corners, rotation=0, ocr_json=None)
        p = storage.get_page(page_id)
        info = _render_page(page["doc_id"], p)
        return {"page": {**p, **info}, "confidence": round(float(conf), 3)}

    return await run_in_threadpool(_work)


@app.delete("/api/pages/{page_id}")
def api_delete_page(page_id: str) -> dict:
    doc_id = storage.delete_page(page_id)
    if not doc_id:
        raise HTTPException(404, "页面不存在")
    storage.touch_doc(doc_id)
    return {"ok": True}


@app.post("/api/documents/{doc_id}/reorder")
def api_reorder(doc_id: str, payload: dict = Body(...)) -> dict:
    order = payload.get("order") or []
    if not isinstance(order, list):
        raise HTTPException(400, "order 必须是页面 id 数组")
    storage.reorder(doc_id, [str(x) for x in order])
    return {"ok": True}


@app.post("/api/documents/{doc_id}/pages/{page_id}/move")
def api_move_page(doc_id: str, page_id: str, payload: dict = Body(...)) -> dict:
    to = int(payload.get("to", 0))
    pages = storage.list_pages(doc_id)
    ids = [p["id"] for p in pages]
    if page_id not in ids:
        raise HTTPException(404, "页面不存在")
    ids.remove(page_id)
    ids.insert(max(0, min(len(ids), to)), page_id)
    storage.reorder(doc_id, ids)
    return {"ok": True}


# ---------------------------------------------------------------- OCR

def _ocr_payload(page_id: str, img: np.ndarray, items: list[dict]) -> dict:
    """把一次 OCR 结果落库：items / grid / text 一次写全。

    「识别本页」和「识别全部」必须写同一种结构。旧版「识别全部」只写了
    items/text，漏了 grid，导致点完「识别全部」再导出 Excel 必定报
    “没有可导出的表格数据”。
    """
    h, w = img.shape[:2]
    grid = build_table(items, page_w=float(w))
    data = {
        "items": items,
        "width": w,
        "height": h,
        "grid": grid,
        "text": "\n".join(it["text"] for it in items),
    }
    storage.update_page(page_id, ocr_json=json.dumps(data, ensure_ascii=False))
    return data


@app.post("/api/pages/{page_id}/ocr")
async def api_ocr_page(page_id: str) -> dict:
    page = storage.get_page(page_id)
    if not page:
        raise HTTPException(404, "页面不存在")
    eng = OcrEngine.instance()
    if not eng.ready:
        raise HTTPException(503, eng.error or "OCR 引擎不可用")

    full = storage.page_dir(page["doc_id"], page_id) / "full.jpg"
    if not full.exists():
        raise HTTPException(409, "本页还没有处理图，请重新导入或切换一次滤镜后再识别")

    def _work() -> dict:
        img = _imread(full)
        return _ocr_payload(page_id, img, eng.run(img))

    data = await run_in_threadpool(_work)
    return {
        "page_id": page_id,
        "count": len(data["items"]),
        "text": data["text"],
        "grid": data["grid"],
        "markdown": grid_to_markdown(data["grid"]),
    }


@app.post("/api/documents/{doc_id}/ocr")
async def api_ocr_doc(doc_id: str) -> dict:
    doc = storage.get_doc(doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    eng = OcrEngine.instance()
    if not eng.ready:
        raise HTTPException(503, eng.error or "OCR 引擎不可用")

    results = []
    for p in doc["pages"]:
        full = storage.page_dir(doc_id, p["id"]) / "full.jpg"
        if not full.exists():
            continue

        def _work(path: Path = full, pid: str = p["id"]) -> dict:
            img = _imread(path)
            return _ocr_payload(pid, img, eng.run(img))

        data = await run_in_threadpool(_work)
        results.append(
            {
                "page_id": p["id"],
                "count": len(data["items"]),
                "text": data["text"],
                "grid": data["grid"],
            }
        )
    return {"pages": results, "text": "\n\n".join(r["text"] for r in results)}


# ---------------------------------------------------------------- 导出

def _export_dir(doc_id: str) -> Path:
    d = config.DOCS_DIR / doc_id / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _page_files(doc: dict) -> list[tuple[dict, Path]]:
    """返回 (页面, full.jpg) 列表，顺序与导出/OCR 完全一致。

    旧版这里“过滤掉缺图页”，而可搜索 PDF 的文字层却按全量页构建，
    一旦某页缺图，后面所有页的文字层都会错位一页。
    """
    pairs: list[tuple[dict, Path]] = []
    for p in doc["pages"]:
        f = storage.page_dir(doc["id"], p["id"]) / "full.jpg"
        if f.exists():
            pairs.append((p, f))
    if not pairs:
        raise HTTPException(400, "文档中没有可导出的页面")
    return pairs


def _apply_watermark_files(files: list[Path], text: str, tmpdir: Path) -> list[Path]:
    out = []
    tmpdir.mkdir(parents=True, exist_ok=True)
    for i, f in enumerate(files):
        img = add_watermark(_imread(f), text)
        nf = tmpdir / f"wm_{i:03d}.jpg"
        _imwrite(img, nf, 92)
        out.append(nf)
    return out


@app.post("/api/documents/{doc_id}/export")
async def api_export(doc_id: str, payload: dict = Body(default={})) -> dict:
    kind = str(payload.get("type", "pdf"))
    mode = str(payload.get("mode", "a4"))
    searchable = bool(payload.get("searchable", False))
    watermark = str(payload.get("watermark") or "").strip()
    fmt = str(payload.get("format", "jpg")).lower()
    if fmt not in ("jpg", "jpeg", "png"):
        fmt = "jpg"
    try:
        dpi = int(payload.get("dpi", 200))
    except (TypeError, ValueError):
        raise HTTPException(400, "dpi 必须是整数")
    # dpi 会直接参与除法和画布尺寸计算，0 会除零、过大则吃内存
    dpi = max(96, min(600, dpi))
    try:
        gap = int(payload.get("gap", 0))
    except (TypeError, ValueError):
        raise HTTPException(400, "页间距必须是整数")
    gap = max(0, min(400, gap))

    doc = storage.get_doc(doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    pairs = _page_files(doc)
    pages = [p for p, _ in pairs]
    files = [f for _, f in pairs]
    outdir = _export_dir(doc_id)
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    safe_name = "".join(ch for ch in doc["name"] if ch not in '\\/:*?"<>|').strip() or "scan"

    wm_tmp = outdir / f"_wm_{stamp}"
    if watermark:
        files = await run_in_threadpool(_apply_watermark_files, files, watermark, wm_tmp)

    try:
        if kind == "pdf":
            out = outdir / f"{safe_name}_{stamp}.pdf"
            ocr_pages = None
            if searchable:
                # 必须与 files 同序、同长度，否则文字层会整体错位
                ocr_pages = []
                for p in pages:
                    row = storage.get_page(p["id"])
                    data = json.loads(row["ocr_json"]) if row and row.get("ocr_json") else None
                    ocr_pages.append(data.get("items") if data else [])
            res = await run_in_threadpool(
                build_pdf, files, out, mode, dpi, ocr_pages, config.find_font()
            )
            result = {"file": f"/files/{doc_id}/exports/{quote(out.name)}", "name": out.name, **res}
        elif kind == "images":
            out = outdir / f"{safe_name}_{stamp}.zip"
            await run_in_threadpool(export_zip, files, out, fmt, "page")
            result = {"file": f"/files/{doc_id}/exports/{quote(out.name)}", "name": out.name}
        elif kind == "long":
            out = outdir / f"{safe_name}_长图_{stamp}.jpg"
            await run_in_threadpool(export_long_image, files, out, 1400, gap)
            result = {"file": f"/files/{doc_id}/exports/{quote(out.name)}", "name": out.name}
        elif kind == "excel":
            grid: list[list[str]] = []
            for p in pages:
                row = storage.get_page(p["id"])
                data = json.loads(row["ocr_json"]) if row and row.get("ocr_json") else None
                if data and data.get("grid"):
                    grid.extend(data["grid"])
            if not grid:
                raise HTTPException(400, "没有可导出的表格数据，请先执行 OCR")
            # 各页列数可能不同，先补齐成矩形，避免 Excel 里行长短不一
            ncol = max(len(r) for r in grid)
            grid = [list(r) + [""] * (ncol - len(r)) for r in grid]
            out = outdir / f"{safe_name}_{stamp}.xlsx"
            await run_in_threadpool(grid_to_xlsx, grid, out)
            result = {"file": f"/files/{doc_id}/exports/{quote(out.name)}", "name": out.name}
        elif kind == "text":
            texts = []
            for p in pages:
                row = storage.get_page(p["id"])
                data = json.loads(row["ocr_json"]) if row and row.get("ocr_json") else None
                if data:
                    texts.append(data.get("text", ""))
            if not texts:
                raise HTTPException(400, "没有可导出的文字，请先执行 OCR")
            out = outdir / f"{safe_name}_{stamp}.txt"
            out.write_text("\n\n".join(texts), encoding="utf-8")
            result = {"file": f"/files/{doc_id}/exports/{quote(out.name)}", "name": out.name}
        else:
            raise HTTPException(400, "未知导出类型")
    finally:
        if watermark and wm_tmp.exists():
            shutil.rmtree(wm_tmp, ignore_errors=True)

    result["download"] = result["file"]
    result["size"] = int(out.stat().st_size)
    return result


@app.post("/api/idcard")
async def api_idcard(
    files: list[UploadFile] = File(...),
    template: str = Form("idcard"),
    width_mm: float | None = Form(None),
    height_mm: float | None = Form(None),
    fmt: str = Form("jpg"),
) -> dict:
    """证件拼版：上传 1~4 张证件照，输出 A4 排版图或 PDF。"""
    if not files:
        raise HTTPException(400, "请上传证件图片")
    tmpdir = config.TMP_DIR / f"id_{storage.new_id()}"
    tmpdir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    try:
        for i, f in enumerate(files[:4]):
            raw = await f.read()
            if not raw:
                continue

            def _prep(r: bytes = raw, n: int = i) -> Path:
                img = _normalize_upload(r)
                corners, _ = detect_document(img)
                warped = crop_margin(warp_perspective(img, corners, 3000))
                p = tmpdir / f"g{n}.jpg"
                _imwrite(warped, p, 95)
                return p

            paths.append(await run_in_threadpool(_prep))

        if not paths:
            raise HTTPException(400, "没有有效图片")

        size_mm = None
        if width_mm and height_mm:
            try:
                w_mm, h_mm = float(width_mm), float(height_mm)
            except (TypeError, ValueError):
                raise HTTPException(400, "宽高必须是数字（单位毫米）")
            if not (10 <= w_mm <= 300 and 10 <= h_mm <= 400):
                raise HTTPException(400, "宽高需在 10–300mm 之间")
            size_mm = (w_mm, h_mm)

        ext = "pdf" if fmt == "pdf" else "jpg"
        out = config.DOCS_DIR / "_idcard" / f"idcard_{time.strftime('%Y%m%d-%H%M%S')}_{storage.new_id()[:6]}.{ext}"
        await run_in_threadpool(compose_sheet, paths, out, template, size_mm)
        return {
            "file": f"/files/_idcard/{out.name}",
            "name": out.name,
            "size": int(out.stat().st_size),
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------- 前端

WEB_DIR = config.WEB_DIR


@app.get("/")
def index() -> FileResponse:
    return FileResponse(str(WEB_DIR / "index.html"))


app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


@app.exception_handler(HTTPException)
async def http_exc_handler(request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})
