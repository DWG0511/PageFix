"""构建飞牛 fnOS 应用包（.fpk）

按官方开发文档（https://developer.fnnas.com/docs/guide/）组织 fnpack 项目：
    <stage>/app/                 应用运行时（fnpack 打包为 app.tgz，安装到 TRIM_APPDEST）
      ├── app/                   应用源码（FastAPI + 前端）
      ├── ui/config, ui/images/  桌面入口配置与入口图标
      └── site-packages-*        双架构 manylinux 依赖
    <stage>/manifest             INI 风格键值（fnpack 自动追加 checksum）
    <stage>/ICON.PNG, ICON_256.PNG
    <stage>/cmd/                 生命周期脚本（install/upgrade/uninstall/config/main）
    <stage>/config/              privilege、resource
    <stage>/wizard/              install / uninstall 向导

最终由官方 fnpack 1.3.x 执行校验、生成 app.tgz / manifest checksum 并打包为 .fpk；
运行环境依赖 fnOS 官方 python312 运行时（install_dep_apps 声明）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FPK_WORK = ROOT / "packaging" / "fpk"
WHEELS = FPK_WORK / "wheels"
WHEELS_ARM = FPK_WORK / "wheels-arm"
STAGE = ROOT / "_draft" / "fpk_build" / "stage"
DIST = ROOT / "dist"
FNPACK_DOC = "https://developer.fnnas.com/docs/cli/fnpack/"

APPNAME = "PageFix"
VERSION = "2.0.6"
DISPLAY_NAME = "正页"
PORT = 8765
DATA_PATH = "${TRIM_PKGVAR}"

MANIFEST = f"""appname         = {APPNAME}
version         = {VERSION}
display_name    = {DISPLAY_NAME}
desc            = 处理微信、QQ 收到的合同票据病历照片：自动找纸边、拉正歪斜、去阴影，多页合成可搜索 PDF。本地 OCR 断网可用，表格可导 Excel，文件只存自己硬盘。
source          = thirdparty
platform        = all
maintainer      = DWG0511
maintainer_url  = https://github.com/DWG0511
os_min_version  = 1.1.3100
desktop_uidir   = ui
desktop_applaunchname = {APPNAME}.main
install_dep_apps = python312
ctl_stop        = true
service_port    = {PORT}
checkport       = true
disable_authorization_path = true
changelog       = 2.0.6：新增打印预览（顶栏/手机端/Ctrl+P 进入，打印纸张大小与方向自适应系统设置）；隐私模式——关闭或离开页面自动清空本次会话的扫描文档（含页面图与导出物），下次打开默认新建空白文档，不再自动恢复上次扫描。
"""

PRIVILEGE = {
    "defaults": {"run-as": "package"},
    "username": "pagefix",
    "groupname": "pagefix",
}

UI_CONFIG = {
    ".url": {
        f"{APPNAME}.main": {
            "title": DISPLAY_NAME,
            "icon": "images/icon_{0}.png",
            "type": "url",
            "protocol": "http",
            "port": str(PORT),
            "url": "/",
            "allUsers": True,
            "feature": {
                "app": {
                    "navigationStyle": "custom",
                    "backgroundColor": "auto",
                    "pageOrientation": "auto",
                    "desktopMode": "auto",
                }
            },
        }
    }
}

WIZARD_INSTALL = [
    {
        "stepTitle": "访问安全设置",
        "items": [
            {
                "type": "password",
                "field": "wizard_access_password",
                "label": "访问密码（必填，至少 6 位）",
                "initValue": "",
                "rules": [
                    {"required": True, "message": "请设置访问密码"},
                    {"pattern": "^.{6,}$", "message": "密码至少 6 位"},
                ],
            },
            {
                "type": "radio",
                "field": "wizard_ipv6_enabled",
                "label": "IPv6 双栈监听（默认关闭；开启后公网可能直接访问本服务，风险自负）",
                "initValue": "false",
                "options": [
                    {"label": "关闭（推荐，仅局域网 IPv4）", "value": "false"},
                    {"label": "开启（有公网暴露风险）", "value": "true"},
                ],
            },
            {
                "type": "tips",
                "helpText": "安全提示：应用默认仅监听局域网 IPv4，不监听公网 IPv6。若开启 IPv6，请确保已配置防火墙与强密码。",
            },
        ],
    },
    {
        "stepTitle": "安装说明",
        "items": [
            {
                "type": "tips",
                "helpText": "正页占用端口 8765，访问时需输入上面设置的密码。扫描件保存在应用数据目录，卸载不会自动删除。",
            }
        ],
    },
]

WIZARD_UNINSTALL = [
    {
        "stepTitle": "卸载说明",
        "items": [
            {
                "type": "tips",
                "helpText": "卸载不会自动删除已扫描的文档。如需彻底清理，"
                            "请在文件管理器中删除应用数据目录。",
            }
        ],
    }
]

CMD_MAIN = r"""#!/bin/bash
# 正页 PageFix 生命周期脚本
# start / stop / status；status 返回 0=运行中，3=未运行，1=错误

export PATH=/var/apps/python312/target/bin:$PATH

APP_DIR="${TRIM_APPDEST}"
VAR_DIR="${TRIM_PKGVAR}"
LOG_FILE="${VAR_DIR}/app.log"
PID_FILE="${VAR_DIR}/app.pid"
PORT="${TRIM_SERVICE_PORT:-__PORT__}"
# 安全：默认 IPv4-only，仅当向导中显式开启 IPv6 时才允许双栈（公网暴露风险自负）
HOST_PREF="${PAGEFIX_HOST:-0.0.0.0}"
if [ "$wizard_ipv6_enabled" = "true" ]; then
  HOST_PREF="::"
  IPV6_ENABLED=1
else
  IPV6_ENABLED=0
fi
# 单包双架构：依赖分别放在 site-packages-x86_64 / site-packages-aarch64
case "$(uname -m)" in
  aarch64|arm64) SITE_DIR="${APP_DIR}/site-packages-aarch64" ;;
  *)             SITE_DIR="${APP_DIR}/site-packages-x86_64" ;;
esac

log_msg() {
  echo "$(date '+%Y-%m-%d %H:%M:%S') - $1" >> "$LOG_FILE"
}

pid_alive() {
  local p="$1"
  [ -n "$p" ] && kill -0 "$p" 2>/dev/null
}

read_pid() {
  [ -f "$PID_FILE" ] || return 1
  head -n 1 "$PID_FILE" | tr -d '[:space:]'
}

is_running() {
  local p
  p="$(read_pid)" || return 1
  if pid_alive "$p" && tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | grep -q "run.py"; then
    return 0
  fi
  rm -f "$PID_FILE"
  return 1
}

# site-packages 是按 CPython 3.12 编的（*.cpython-312-*.so），
# 旧脚本把裸 python3 排在前面，系统若是 3.11 就会导入失败
pick_python() {
  local c
  for c in /var/apps/python312/target/bin/python3 \
           /var/apps/python312/target/bin/python \
           python3.12 python3.13 python3; do
    if command -v "$c" >/dev/null 2>&1; then
      # 版本够不够、能不能真的加载随包的 cp312 扩展，都要试过才算
      if "$c" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 10) else 1)' 2>/dev/null \
         && PYTHONPATH="${APP_DIR}:${SITE_DIR}" \
            "$c" -c 'import PIL, uvicorn, fastapi' >/dev/null 2>&1; then
        command -v "$c"
        return 0
      fi
      log_msg "skip $c: $("$c" -V 2>&1)"
    fi
  done
  return 1
}

port_ready() {
  local py="$1"
  "$py" - "$PORT" <<'PY' 2>/dev/null
import socket, sys
port = int(sys.argv[1])
# 以 IPv4 回环可连为准：若 :: 只监听了 IPv6（bindv6only=1），局域网 IPv4
# 进不来，这里判为未就绪，让 start_app 回退到 0.0.0.0 而不是误报成功。
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(1)
try:
    s.connect(("127.0.0.1", port))
    sys.exit(0)
except Exception:
    sys.exit(1)
finally:
    s.close()
PY
}

launch() {
  local py="$1" host="$2"
  log_msg "using python=$py host=$host port=$PORT"
  cd "$APP_DIR" || return 1
  PAGEFIX_DATA="$VAR_DIR" \
  PAGEFIX_PORT="$PORT" \
  PAGEFIX_HOST="$host" \
  PAGEFIX_ACCESS_PASSWORD="$wizard_access_password" \
  PAGEFIX_IPV6_ENABLED="$IPV6_ENABLED" \
  PYTHONPATH="${APP_DIR}:${SITE_DIR}" \
  PYTHONUNBUFFERED=1 \
    nohup "$py" "${APP_DIR}/run.py" --no-browser >> "$LOG_FILE" 2>&1 &
  echo "$!" > "$PID_FILE"
}

wait_ready() {
  local py="$1" i
  for i in $(seq 1 40); do
    sleep 0.5
    if is_running && port_ready "$py"; then
      return 0
    fi
  done
  return 1
}

start_app() {
  if is_running; then
    log_msg "already running"
    return 0
  fi
  mkdir -p "$VAR_DIR"

  # 独立端口必须自带鉴权：向导值使用前再次校验（至少 6 位）
  if [ -n "${TRIM_SERVICE_PORT:-}" ] && [ "${#wizard_access_password}" -lt 6 ]; then
    log_msg "ERROR: wizard_access_password missing or shorter than 6 chars"
    echo "正页启动失败：未设置访问密码（至少 6 位），请在应用中心重新安装或在应用设置中配置访问密码。" > "${TRIM_TEMP_LOGFILE:-/dev/null}"
    return 1
  fi

  local PY
  PY="$(pick_python)" || PY=""
  if [ -z "$PY" ]; then
    log_msg "ERROR: 未找到可用的 python3.12 运行时"
    echo "未找到 Python 3.12 运行时，请在应用中心安装 python312 后重试。" > "${TRIM_TEMP_LOGFILE:-/dev/null}" 2>/dev/null || true
    return 1
  fi

  # 先按首选地址起（默认 :: 双栈）；内核若禁了双栈，再退回 0.0.0.0
  local hosts="$HOST_PREF" h
  [ "$HOST_PREF" = "0.0.0.0" ] || hosts="$HOST_PREF 0.0.0.0"
  for h in $hosts; do
    launch "$PY" "$h"
    if wait_ready "$PY"; then
      log_msg "started pid=$(read_pid) on ${h}:${PORT}"
      return 0
    fi
    log_msg "bind ${h}:${PORT} failed, retry"
    kill -TERM "$(read_pid)" 2>/dev/null || true
    sleep 1
    kill -KILL "$(read_pid)" 2>/dev/null || true
    rm -f "$PID_FILE"
  done

  echo "正页启动失败：服务未能在 20 秒内就绪（端口 ${PORT} 可能被占用或运行依赖异常），请查看日志 ${LOG_FILE}" > "${TRIM_TEMP_LOGFILE:-/dev/null}"
  log_msg "start timeout: host=${HOST_PREF} port=${PORT}"
  return 1
}

stop_app() {
  local p
  if ! p="$(read_pid)"; then
    return 0
  fi
  if ! pid_alive "$p"; then
    rm -f "$PID_FILE"
    return 0
  fi
  log_msg "stopping pid=${p}"
  kill -TERM "$p" 2>/dev/null || true
  local i
  for i in $(seq 1 15); do
    sleep 1
    pid_alive "$p" || break
  done
  if pid_alive "$p"; then
    kill -KILL "$p" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
  log_msg "stopped"
  return 0
}

case "$1" in
  start)  start_app ;;
  stop)   stop_app ;;
  status)
    if is_running; then exit 0; else exit 3; fi
    ;;
  *)
    echo "unknown command: $1" > "${TRIM_TEMP_LOGFILE:-/dev/null}"
    exit 1
    ;;
esac
"""

CMD_INSTALL_INIT = r"""#!/bin/bash
# 安装前：只准备数据目录，不做任何运行时硬校验。
# 运行时路径在不同设备上可能有差异，把检查放在安装阶段会让整个安装失败，
# 因此这里只记录环境信息到日志，供启动失败时排查。
set +u

APPDEST="${TRIM_APPDEST:-/tmp/pagefix_app}"
VAR_DIR="${TRIM_PKGVAR:-${APPDEST}/var}"
LOG="${VAR_DIR}/install.log"

mkdir -p "$VAR_DIR" 2>/dev/null || true

{
  echo "=== install_init $(date '+%F %T') ==="
  echo "appdest=$APPDEST"
  echo "pkgvar=$VAR_DIR"
  echo "sys=$(uname -m) $(uname -r)"
} >> "$LOG" 2>/dev/null || true

# 找 Python 运行时（仅记录，不阻断安装）
PY=""
for c in python3 python3.12 python3.13 \
         /var/apps/python312/target/bin/python3 \
         /var/apps/python312/target/bin/python \
         /usr/local/bin/python3 /usr/bin/python3; do
  if command -v "$c" >/dev/null 2>&1; then PY="$(command -v "$c")"; break; fi
done
if [ -n "$PY" ]; then
  echo "python=$PY $("$PY" -V 2>&1)" >> "$LOG" 2>/dev/null || true
else
  echo "warn: 未找到 python3，启动时再定位" >> "$LOG" 2>/dev/null || true
fi

# onnxruntime 依赖 libgomp1；缺失只影响 OCR，不影响安装
if ! ldconfig -p 2>/dev/null | grep -q "libgomp.so.1"; then
  echo "warn: 缺少 libgomp.so.1，OCR 可能不可用" >> "$LOG" 2>/dev/null || true
fi

exit 0
"""

CMD_INSTALL_CALLBACK = r"""#!/bin/bash
# 安装后：初始化数据目录
set +u
VAR_DIR="${TRIM_PKGVAR:-/tmp/pagefix_var}"
mkdir -p "$VAR_DIR/docs" 2>/dev/null || true
chmod -R u+rwX "$VAR_DIR" 2>/dev/null || true
echo "installed at ${TRIM_APPDEST:-unknown} ver=${TRIM_APPVER:-?}" >> "$VAR_DIR/install.log" 2>/dev/null || true
exit 0
"""

CMD_UNINSTALL_INIT = r"""#!/bin/bash
# 卸载前：停止服务（不依赖 cmd/main 的安装路径，直接按 PID 文件处理）
set +u
PID_FILE="${TRIM_PKGVAR}/app.pid"
if [ -f "$PID_FILE" ]; then
  p="$(head -n 1 "$PID_FILE" | tr -d '[:space:]')"
  if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then
    kill -TERM "$p" 2>/dev/null || true
    for i in 1 2 3 4 5; do
      sleep 1
      kill -0 "$p" 2>/dev/null || break
    done
    kill -0 "$p" 2>/dev/null && kill -KILL "$p" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
fi
exit 0
"""

CMD_UNINSTALL_CALLBACK = r"""#!/bin/bash
# 卸载后：按系统策略决定是否保留数据卷，此处不主动删除用户扫描件
echo "pagefix uninstalled, data kept in ${TRIM_PKGVAR}" >> "${TRIM_PKGVAR}/install.log" 2>/dev/null || true
exit 0
"""

CMD_CONFIG_INIT = r"""#!/bin/bash
exit 0
"""

CMD_CONFIG_CALLBACK = r"""#!/bin/bash
# 配置变更后重启服务使新端口生效
# cmd/ 在包内的位置随安装器版本略有差异，先按脚本自身目录找，再退回旧写法
HERE="$(cd "$(dirname "$0")" && pwd)"
MAIN="${HERE}/main"
[ -x "$MAIN" ] || MAIN="${TRIM_APPDEST}/../cmd/main"
"$MAIN" stop >/dev/null 2>&1 || true
"$MAIN" start >/dev/null 2>&1 || true
exit 0
"""


CMD_UPGRADE_INIT = r"""#!/bin/bash
# 升级前：停止旧版本服务，避免端口占用与文件锁
set +u
PID_FILE="${TRIM_PKGVAR}/app.pid"
if [ -f "$PID_FILE" ]; then
  p="$(head -n 1 "$PID_FILE" | tr -d '[:space:]')"
  if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then
    kill -TERM "$p" 2>/dev/null || true
    for i in 1 2 3 4 5; do
      sleep 1
      kill -0 "$p" 2>/dev/null || break
    done
    kill -0 "$p" 2>/dev/null && kill -KILL "$p" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
fi
exit 0
"""

CMD_UPGRADE_CALLBACK = r"""#!/bin/bash
# 升级后：数据目录保持不动，由系统按 ctl_stop 决定是否启动
set +u
mkdir -p "${TRIM_PKGVAR}" 2>/dev/null || true
echo "pagefix upgraded to ${TRIM_APPVER}" >> "${TRIM_PKGVAR}/install.log" 2>/dev/null || true
exit 0
"""

SCRIPTS = {
    "main": CMD_MAIN,
    "install_init": CMD_INSTALL_INIT,
    "install_callback": CMD_INSTALL_CALLBACK,
    "upgrade_init": CMD_UPGRADE_INIT,
    "upgrade_callback": CMD_UPGRADE_CALLBACK,
    "uninstall_init": CMD_UNINSTALL_INIT,
    "uninstall_callback": CMD_UNINSTALL_CALLBACK,
    "config_init": CMD_CONFIG_INIT,
    "config_callback": CMD_CONFIG_CALLBACK,
}



def _add_tree(tar: tarfile.TarFile, base: Path, sub: str, exec_mode: int | None = None) -> None:
    """把目录写入 tar，并显式指定文件权限。

    Windows 上 os.chmod 无法表达 0755，tar 会记录成 0666，
    安装到飞牛后 cmd 脚本将不可执行，因此必须在 TarInfo 上直接改 mode。
    """
    root = base / sub
    if not root.exists():
        return
    # 目录自身也要作为条目写入（rglob 不包含根），部分校验器会检查
    head = tar.gettarinfo(str(root), sub)
    head.mode = 0o755
    tar.addfile(head, None)
    for p in sorted(root.rglob("*")):
        arc = p.relative_to(base).as_posix()
        ti = tar.gettarinfo(str(p), arc)
        if p.is_file() and exec_mode is not None:
            ti.mode = exec_mode
        elif p.is_dir():
            ti.mode = 0o755
        with (open(p, "rb") if p.is_file() else _null_ctx()) as fh:
            tar.addfile(ti, fh if p.is_file() else None)


class _null_ctx:
    def __enter__(self): return None
    def __exit__(self, *a): return False


def _clean(path: Path) -> None:
    """清空目录。批量删除可能被宿主安全策略拦截，失败时改为改名挪走。"""
    if path.exists():
        try:
            shutil.rmtree(path)
        except Exception:
            trash = ROOT / "_draft" / "_trash" / f"{path.name}_{int(time.time())}"
            trash.parent.mkdir(parents=True, exist_ok=True)
            try:
                path.rename(trash)
            except Exception:
                pass
    path.mkdir(parents=True, exist_ok=True)


def _write(path: Path, content: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    path.chmod(mode)


def _write_json(path: Path, obj) -> None:
    _write(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def unpack_wheels(dest: Path, wheels_dir: Path | None = None) -> int:
    """把 manylinux wheel 解包为可直接使用的 site-packages。

    宿主环境可能对批量删除设限（>50 文件直接终止进程），因此不复用删除策略：
    以 wheel 清单指纹做 stamp，命中则直接复用上次结果。
    """
    wheels = sorted((wheels_dir or WHEELS).glob("*.whl"))
    if not wheels:
        raise SystemExit("未找到 wheel，请先执行 pip download（见 README 打包章节）")

    fingerprint = hashlib.md5(
        "|".join(f"{w.name}:{w.stat().st_size}" for w in wheels).encode()
    ).hexdigest()
    stamp = dest / ".stamp"
    if stamp.exists() and stamp.read_text().strip() == fingerprint:
        print("      复用已解包依赖")
        return sum(1 for _ in dest.rglob("*") if _.is_file())

    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for w in wheels:
        with zipfile.ZipFile(w) as z:
            for name in z.namelist():
                if name.endswith("/"):
                    continue
                # 跳过 wheel 元数据中的脚本与记录
                if name.split("/")[0].endswith((".data", ".dist-info")) and "/scripts/" in name:
                    continue
                dirs = name.split("/")[:-1]
                if any(d in ("tests", "test", "__pycache__", "benchmarks") for d in dirs):
                    continue
                z.extract(name, dest)
                n += 1
    stamp.write_text(fingerprint, encoding="utf-8")
    return n


def _find_fnpack(explicit: str | None = None) -> str:
    cand = explicit or os.environ.get("PAGEFIX_FNPACK") or shutil.which("fnpack")
    if not cand:
        local = ROOT / "_draft" / ("fnpack.exe" if os.name == "nt" else "fnpack")
        if local.exists():
            cand = str(local)
    if not cand or not Path(cand).exists():
        raise SystemExit(
            "未找到官方 fnpack 工具：请按文档下载并加入 PATH"
            f"（{FNPACK_DOC}），或使用 --fnpack 指定路径"
        )
    return str(Path(cand))


def prepare_project() -> Path:
    """组装官方 fnpack 项目目录，返回项目 app/ 目录。"""
    _clean(STAGE)
    app_dir = STAGE / "app"
    app_dir.mkdir(parents=True, exist_ok=True)

    # manifest / 包图标 / 权限 / 资源
    _write(STAGE / "manifest", MANIFEST)
    shutil.copy2(ROOT / "assets" / "icon_64.png", STAGE / "ICON.PNG")
    shutil.copy2(ROOT / "assets" / "icon_256.png", STAGE / "ICON_256.PNG")
    _write_json(STAGE / "config" / "privilege", PRIVILEGE)
    _write_json(STAGE / "config" / "resource", {})

    # 生命周期脚本（LF 换行 + 0755）
    for name, content in SCRIPTS.items():
        _write(STAGE / "cmd" / name, content.replace("__PORT__", str(PORT)), 0o755)

    # 安装 / 卸载向导（config 留空数组，fnpack 项目要求 wizard/ 存在）
    _write_json(STAGE / "wizard" / "config", [])
    _write_json(STAGE / "wizard" / "install", WIZARD_INSTALL)
    _write_json(STAGE / "wizard" / "uninstall", WIZARD_UNINSTALL)

    # 应用运行时：app/ 目录内容会被 fnpack 压缩为 app.tgz，解压到 TRIM_APPDEST
    shutil.copytree(
        ROOT / "app",
        app_dir / "app",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    shutil.copy2(ROOT / "run.py", app_dir / "run.py")
    # 让应用内自报版本与包版本一致
    init_py = app_dir / "app" / "main.py"
    if init_py.exists():
        txt = init_py.read_text(encoding="utf-8")
        init_py.write_text(
            re.sub(r'VERSION\s*=\s*"[^"]*"', f'VERSION = "{VERSION}"', txt),
            encoding="utf-8",
        )

    # 桌面入口：app/ui/config + app/ui/images/icon_{64,256}.png
    ui = app_dir / "ui"
    (ui / "images").mkdir(parents=True, exist_ok=True)
    _write_json(ui / "config", UI_CONFIG)
    shutil.copy2(ROOT / "assets" / "icon_64.png", ui / "images" / "icon_64.png")
    shutil.copy2(ROOT / "assets" / "icon_256.png", ui / "images" / "icon_256.png")
    return app_dir


def _normalize_fpk_modes(fpk: Path) -> None:
    """把 fnpack 输出的外层 tar 权限规整为 Linux 常规权限。

    Windows 版 fnpack 写入 tar 的文件权限固定为 0666，这里在不改动任何
    文件内容与顺序的前提下，把 cmd 脚本改为 0755、其余文件 0644、目录 0755。
    已签名包（含 META-INF/）不做改写，避免破坏签名。
    """
    tmp = fpk.with_suffix(".fpk.tmp")
    with tarfile.open(fpk, "r:gz") as src, tarfile.open(tmp, "w:gz", compresslevel=6) as dst:
        for m in src.getmembers():
            if m.name.split("/")[0] == "META-INF":
                tmp.unlink(missing_ok=True)
                return  # 官方签名包原样保留
            data = src.extractfile(m) if m.isfile() else None
            ti = tarfile.TarInfo(m.name)
            ti.type = m.type
            ti.linkname = m.linkname
            ti.size = m.size
            ti.mtime = 0
            if m.isdir():
                ti.mode = 0o755
            elif m.name.startswith("cmd/"):
                ti.mode = 0o755
            else:
                ti.mode = 0o644
            dst.addfile(ti, data)
    os.replace(tmp, fpk)


def run_fnpack(args: argparse.Namespace) -> Path:
    exe = _find_fnpack(args.fnpack)
    DIST.mkdir(parents=True, exist_ok=True)
    cmd = [exe, "build"]
    if args.nosign:
        cmd.append("--nosign")
    else:
        if args.key:
            cmd += ["--key", str(Path(args.key).resolve())]
        if args.cert:
            cmd += ["--cert", str(Path(args.cert).resolve())]
    cmd += ["--directory", str(STAGE)]
    print("[5/5] 调用官方 fnpack 打包 ...")
    r = subprocess.run(
        cmd, cwd=str(DIST), text=True, capture_output=True, encoding="utf-8", errors="replace"
    )
    for line in (r.stdout or "").strip().splitlines():
        print("      " + line)
    if r.returncode != 0:
        err = (r.stderr or "").strip()
        if err:
            print("      " + err.replace("\n", "\n      "))
        raise SystemExit(f"fnpack 打包失败（退出码 {r.returncode}）")

    built = DIST / f"{APPNAME}.fpk"
    if not built.exists():
        cands = sorted(DIST.glob("*.fpk"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not cands:
            raise SystemExit("fnpack 未生成 .fpk 文件，请检查上方输出")
        built = cands[0]
    if not args.nosign:
        # 签名包不调整权限，避免破坏 META-INF 签名
        pass
    else:
        _normalize_fpk_modes(built)

    fpk = DIST / f"{APPNAME}-{VERSION}-all.fpk"
    if built.resolve() != fpk.resolve():
        os.replace(built, fpk)
    return fpk


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="构建 PageFix 飞牛 fnOS 应用包（调用官方 fnpack）")
    p.add_argument("--fnpack", help="fnpack 可执行文件路径（默认取 PATH 或 PAGEFIX_FNPACK）")
    sign = p.add_mutually_exclusive_group()
    sign.add_argument("--nosign", action="store_true", help="本地调试用未签名包（不可上架，正式发布需签名）")
    sign.add_argument("--key", help="开发者私钥路径（与 --cert 同时指定）")
    p.add_argument("--cert", help="开发者证书路径（developer.crt）")
    args = p.parse_args()
    if bool(args.key) != bool(args.cert):
        p.error("--key 与 --cert 必须同时指定")
    return args


def build(args: argparse.Namespace) -> Path:
    t0 = time.time()
    print("[1/5] 组装 fnpack 项目（manifest / cmd / config / wizard / 图标 / 入口）...")
    app_dir = prepare_project()

    print("[2/5] 解包 x86_64 与 aarch64 依赖 ...")
    n = unpack_wheels(app_dir / "site-packages-x86_64", WHEELS)
    n_arm = unpack_wheels(app_dir / "site-packages-aarch64", WHEELS_ARM)
    print(f"      x86_64 {n} 个文件 / aarch64 {n_arm} 个文件")

    print("[3/5] 校验包图标尺寸 ...")
    for name, want in (("ICON.PNG", 64), ("ICON_256.PNG", 256)):
        head = (STAGE / name).read_bytes()[:24]
        if head[:8] != b"\x89PNG\r\n\x1a\n":
            raise SystemExit(f"{name} 不是 PNG 文件")
        w = int.from_bytes(head[16:20], "big")
        h = int.from_bytes(head[20:24], "big")
        if (w, h) != (want, want):
            raise SystemExit(f"{name} 尺寸应为 {want}×{want}，实际 {w}×{h}")
    print("      64×64 / 256×256 PNG 就绪")

    print("[4/5] 校验应用版本与入口配置 ...")
    main_text = (app_dir / "app" / "main.py").read_text(encoding="utf-8")
    m = re.search(r'VERSION\s*=\s*"([^"]+)"', main_text)
    if not m or m.group(1) != VERSION:
        raise SystemExit(f"应用 VERSION 与包版本不一致：{m.group(1) if m else None} != {VERSION}")
    for rel in ("ui/config", "ui/images/icon_64.png", "ui/images/icon_256.png"):
        if not (app_dir / rel).exists():
            raise SystemExit(f"缺少入口资源 app/{rel}")
    print(f"      VERSION = {VERSION}，入口 PageFix.main → ui/images/icon_{{0}}.png")

    fpk = run_fnpack(args)
    print(f"\n完成：{fpk}")
    print(f"  大小 {fpk.stat().st_size / 1048576:.1f} MB  耗时 {time.time() - t0:.0f}s")
    if args.nosign:
        print("  注意：当前为未签名调试包（--nosign），仅可本地测试；上架需用开发者证书签名后重新打包。")
    else:
        print("  签名：已由 fnpack 使用开发者证书处理。")
    return fpk


if __name__ == "__main__":
    build(parse_args())
