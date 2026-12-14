# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：正页 PageFix（Windows，onedir 模式）

onedir（目录模式）而非 onefile：本应用含 OpenCV / ONNX Runtime 等原生库，
onefile 每次启动需解压约 200MB 到临时目录，冷启动要 10 秒以上；
onedir 冷启动约 1.5 秒，体验接近原生软件。
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent

datas = [
    (str(ROOT / "app" / "web"), "app/web"),
    (str(ROOT / "assets"), "assets"),
]

# rapidocr 的 ONNX 模型随包分发，必须一并收集，否则安装后无法离线识别
for pkg in ("rapidocr", "rapidocr_onnxruntime"):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

hiddenimports = []
for pkg in ("app", "uvicorn", "rapidocr", "pystray"):
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

hiddenimports += [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "multipart",
    "python_multipart",
    "onnxruntime",
    "cv2",
    "numpy",
    "openpyxl",
    "pystray._win32",
]

# Windows 的 onnxruntime 依赖新版 MSVC 运行时（msvcp140 >= 14.29）。
# 系统若仍是 VS2015 旧版，import 会直接崩。这里随包分发一份新版 CRT，
# PyInstaller 放到 _internal/，Python 3.8+ 会把它加入 DLL 搜索目录。
_CRT_NAMES = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")
_CRT_SOURCE = [
    Path("C:/Program Files (x86)/Microsoft/Edge/Application"),
    Path("C:/Program Files/Microsoft/Edge/Application"),
]
binaries = []
for _root in _CRT_SOURCE:
    if not _root.exists():
        continue
    _dirs = [d for d in _root.iterdir() if d.is_dir() and d.name[:1].isdigit()]
    _dirs.sort(key=lambda d: [int(x) if x.isdigit() else 0 for x in d.name.split(".")[:3]], reverse=True)
    if not _dirs:
        continue
    _hit = 0
    for _n in _CRT_NAMES:
        _f = _dirs[0] / _n
        if _f.exists():
            binaries.append((str(_f), "."))
            _hit += 1
    if _hit:
        print(f"[spec] 随包分发 CRT: {_dirs[0]} ({_hit} 个)")
        break

# 排除体积大且用不到的模块
excludes = [
    "rapidocr.inference_engine.pytorch",
    "rapidocr.inference_engine.paddle",
    "rapidocr.inference_engine.openvino",
    "rapidocr.inference_engine.mnn",
    "rapidocr.inference_engine.tensorrt",
    "matplotlib", "scipy", "pandas", "tkinter", "pytest", "setuptools._distutils",
    "torch", "tensorflow", "IPython", "notebook", "PySide6", "PyQt5", "PyQt6",
    "sqlalchemy", "babel",
]

a = Analysis(
    [str(ROOT / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

# 清理体积：Opencv 的 ffmpeg 视频编解码（40MB）本应用完全用不到，
# 只做图片解码，删除后不影响 imdecode / imread。
_DROP = ("opencv_videoio_ffmpeg", "opencv_ffmpeg")
a.binaries = [b for b in a.binaries if not any(k in b[0].lower() for k in _DROP)]
a.datas = [d for d in a.datas if not any(k in d[0].lower() for k in _DROP)]
print(f"[spec] 已剔除视频编解码库，剩余二进制 {len(a.binaries)} 项")

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PageFix",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # 无黑窗口，走托盘
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "icon.ico"),
    version=str(ROOT / "packaging" / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PageFix",
)
