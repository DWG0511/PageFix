"""持久化：SQLite 元数据 + 文档目录。"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import config

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    src TEXT NOT NULL,
    corners TEXT,
    rotation INTEGER DEFAULT 0,
    filter TEXT DEFAULT 'enhance',
    ocr_json TEXT,
    created_at REAL NOT NULL,
    FOREIGN KEY(doc_id) REFERENCES docs(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_pages_doc ON pages(doc_id, idx);
"""


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        config.ensure_dirs()
        _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _conn.executescript(SCHEMA)
        _conn.commit()
    return _conn


def init() -> None:
    with _lock:
        conn()


_ID_RE = re.compile(r"^[0-9a-f]{16}$")


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def is_valid_id(value: str | None) -> bool:
    """文档/页面 ID 一律是 uuid4 前 16 位十六进制。

    校验后再拼路径，避免 `..` 之类的路径片段被带进 rmtree / 目录拼接。
    """
    return bool(value) and bool(_ID_RE.match(value))


def now() -> float:
    return time.time()


# ---------------- 文档 ----------------

def create_doc(name: str = "未命名扫描") -> dict:
    did = new_id()
    t = now()
    with _lock:
        conn().execute("INSERT INTO docs(id,name,created_at,updated_at) VALUES(?,?,?,?)", (did, name, t, t))
        conn().commit()
    (config.DOCS_DIR / did / "pages").mkdir(parents=True, exist_ok=True)
    (config.DOCS_DIR / did / "exports").mkdir(parents=True, exist_ok=True)
    return {"id": did, "name": name, "created_at": t, "updated_at": t, "page_count": 0}


def list_docs() -> list[dict]:
    with _lock:
        rows = conn().execute(
            """SELECT d.*, (SELECT COUNT(*) FROM pages p WHERE p.doc_id=d.id) AS page_count
               FROM docs d ORDER BY d.updated_at DESC"""
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["thumb"] = page_first_thumb(d["id"], d["updated_at"])
        out.append(d)
    return out


def get_doc(doc_id: str, with_ocr: bool = False) -> dict | None:
    if not is_valid_id(doc_id):
        return None
    with _lock:
        r = conn().execute("SELECT * FROM docs WHERE id=?", (doc_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["pages"] = list_pages(doc_id, with_ocr=with_ocr)
    d["page_count"] = len(d["pages"])
    return d


def rename_doc(doc_id: str, name: str) -> None:
    with _lock:
        conn().execute("UPDATE docs SET name=?, updated_at=? WHERE id=?", (name, now(), doc_id))
        conn().commit()


def delete_doc(doc_id: str) -> None:
    if not is_valid_id(doc_id):
        return
    with _lock:
        conn().execute("DELETE FROM pages WHERE doc_id=?", (doc_id,))
        conn().execute("DELETE FROM docs WHERE id=?", (doc_id,))
        conn().commit()
    import shutil

    shutil.rmtree(config.DOCS_DIR / doc_id, ignore_errors=True)


def touch_doc(doc_id: str) -> None:
    with _lock:
        conn().execute("UPDATE docs SET updated_at=? WHERE id=?", (now(), doc_id))
        conn().commit()


# ---------------- 页面 ----------------

def page_dir(doc_id: str, page_id: str) -> Path:
    return config.DOCS_DIR / doc_id / "pages" / page_id


def add_page(doc_id: str, src_bytes: bytes, corners: list[list[float]] | None, filter_name: str) -> dict:
    pid = new_id()
    pdir = page_dir(doc_id, pid)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "source.jpg").write_bytes(src_bytes)
    t = now()
    with _lock:
        row = conn().execute("SELECT COALESCE(MAX(idx),-1)+1 AS n FROM pages WHERE doc_id=?", (doc_id,)).fetchone()
        idx = int(row["n"])
        conn().execute(
            "INSERT INTO pages(id,doc_id,idx,src,corners,rotation,filter,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (pid, doc_id, idx, "source.jpg", json.dumps(corners) if corners else None, 0, filter_name, t),
        )
        conn().commit()
    touch_doc(doc_id)
    return {"id": pid, "doc_id": doc_id, "idx": idx, "corners": corners, "rotation": 0, "filter": filter_name}


def list_pages(doc_id: str, with_ocr: bool = False) -> list[dict]:
    with _lock:
        rows = conn().execute("SELECT * FROM pages WHERE doc_id=? ORDER BY idx", (doc_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["corners"] = json.loads(d["corners"]) if d["corners"] else None
        raw = d.pop("ocr_json", None)
        d["has_ocr"] = bool(raw)
        if with_ocr and raw:
            # 只回传界面需要的字段，避免把整包 box 坐标塞进列表接口
            try:
                data = json.loads(raw)
                d["ocr"] = {"text": data.get("text", ""), "count": len(data.get("items") or [])}
            except (ValueError, TypeError):
                d["ocr"] = None
        out.append(d)
    return out


def get_page(page_id: str) -> dict | None:
    with _lock:
        r = conn().execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["corners"] = json.loads(d["corners"]) if d["corners"] else None
    return d


def update_page(page_id: str, **fields) -> None:
    if not fields:
        return
    allowed = {"corners", "rotation", "filter", "ocr_json", "idx"}
    sets, vals = [], []
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k == "corners" and v is not None:
            v = json.dumps(v)
        sets.append(f"{k}=?")
        vals.append(v)
    if not sets:
        return
    vals.append(page_id)
    with _lock:
        conn().execute(f"UPDATE pages SET {', '.join(sets)} WHERE id=?", vals)
        conn().commit()


def delete_page(page_id: str) -> str | None:
    p = get_page(page_id)
    if not p:
        return None
    with _lock:
        conn().execute("DELETE FROM pages WHERE id=?", (page_id,))
        conn().commit()
    import shutil

    shutil.rmtree(page_dir(p["doc_id"], page_id), ignore_errors=True)
    reindex(p["doc_id"])
    return p["doc_id"]


def reindex(doc_id: str) -> None:
    pages = list_pages(doc_id)
    with _lock:
        for i, p in enumerate(pages):
            conn().execute("UPDATE pages SET idx=? WHERE id=?", (i, p["id"]))
        conn().commit()


def reorder(doc_id: str, order: list[str]) -> None:
    with _lock:
        for i, pid in enumerate(order):
            conn().execute("UPDATE pages SET idx=? WHERE id=? AND doc_id=?", (i, pid, doc_id))
        conn().commit()
    touch_doc(doc_id)


def page_first_thumb(doc_id: str, version: float | None = None) -> str | None:
    """取文档第 1 页的缩略图（按 idx，而不是按页面 ID 的字典序）。

    version 传入文档 updated_at，用于给缩略图加缓存版本号：
    /files 是 7 天强缓存，页面改过之后库里的图必须靠 querystring 失效。
    """
    with _lock:
        rows = conn().execute("SELECT id FROM pages WHERE doc_id=? ORDER BY idx", (doc_id,)).fetchall()
    for r in rows:
        pdir = page_dir(doc_id, r["id"])
        if (pdir / "thumb.jpg").exists():
            url = f"/files/{doc_id}/pages/{r['id']}/thumb.jpg"
            if version:
                url += f"?v={int(version)}"
            return url
    return None
