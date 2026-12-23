"""构建飞牛 fnOS 应用包（.fpk）

结构依据 fnOS 官方开发者契约：
    .fpk (gzip tar)
      ├── manifest              INI 风格键值，含 checksum=app.tgz 的 MD5
      ├── ICON.PNG              64×64
      ├── ICON_256.PNG          256×256
      ├── app.tgz               应用运行时（解压到 TRIM_APPDEST）
      ├── cmd/                  install_init/install_callback/uninstall_*/config_*/main
      ├── config/               privilege、resource
      └── wizard/               安装与卸载向导（可选）

运行环境：依赖 fnOS 官方 python312 运行时（manifest 的 install_dep_apps 声明），
本包内置全部 pip 依赖的 manylinux wheel 解包产物，安装后无需联网即可启动。
"""
from __future__ import annotations

import hashlib
import re
import io
import json
import shutil
import stat
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FPK_WORK = ROOT / "packaging" / "fpk"
WHEELS = FPK_WORK / "wheels"
WHEELS_ARM = FPK_WORK / "wheels-arm"
STAGE = ROOT / "_draft" / "fpk_build" / "stage"
APP_TGZ_DIR = ROOT / "_draft" / "fpk_build" / "app_tgz"
SITEPKGS = ROOT / "_draft" / "fpk_build" / "sitepkgs"
SITEPKGS_ARM = ROOT / "_draft" / "fpk_build" / "sitepkgs-aarch64"
DIST = ROOT / "dist"

APPNAME = "PageFix"
VERSION = "2.0.5"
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
desktop_uidir   = ui
desktop_applaunchname = {APPNAME}.main
install_dep_apps = python312
ctl_stop        = true
service_port    = {PORT}
checkport       = true
disable_authorization_path = false
fpk_version     = {VERSION}
changelog       = 2.0.5：按飞牛审核要求加固安全——默认仅监听 IPv4（不开公网 IPv6），IPv6 需在向导中显式开启并知悉风险；所有页面与接口增加 HTTP Basic 访问密码鉴权（向导设置）。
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
            "desc": "文档扫描工作台",
            "icon": "images/{0}.png",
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
                "type": "text",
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
# 默认双栈：域名只有 AAAA 记录时也能进来
HOST_PREF="${PAGEFIX_HOST:-0.0.0.0}"
# 安全：默认 IPv4-only，仅当向导中显式开启 IPv6 时才允许双栈（公网暴露风险自负）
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

  echo "正页启动失败，请查看 ${LOG_FILE}" > "${TRIM_TEMP_LOGFILE:-/dev/null}"
  log_msg "start timeout"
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


def build_app_tgz(dest: Path, sitepkgs: Path, sitepkgs_arm: Path) -> Path:
    """构建 app.tgz：ui/ + app/ + 两套 site-packages-* + run.py，作为 TRIM_APPDEST 内容。"""
    APP_TGZ_DIR.mkdir(parents=True, exist_ok=True)

    # 应用代码
    shutil.copytree(
        ROOT / "app",
        APP_TGZ_DIR / "app",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        dirs_exist_ok=True,
    )
    shutil.copy2(ROOT / "run.py", APP_TGZ_DIR / "run.py")

    # 让应用内自报版本与包版本一致，避免设置页显示与包版本不符
    init_py = APP_TGZ_DIR / "app" / "main.py"
    if init_py.exists():
        txt = init_py.read_text(encoding="utf-8")
        init_py.write_text(
            re.sub(r'VERSION\s*=\s*"[^"]*"', f'VERSION = "{VERSION}"', txt),
            encoding="utf-8",
        )

    # 依赖：x86_64 与 aarch64 各一套，运行时按 uname -m 选择
    for src, name in ((sitepkgs, "site-packages-x86_64"),
                      (sitepkgs_arm, "site-packages-aarch64")):
        shutil.copytree(
            src,
            APP_TGZ_DIR / name,
            ignore=shutil.ignore_patterns("tests", "test", "__pycache__", "*.pyc", "benchmarks"),
            dirs_exist_ok=True,
        )

    # 桌面入口
    ui = APP_TGZ_DIR / "ui"
    (ui / "images").mkdir(parents=True, exist_ok=True)
    _write_json(ui / "config", UI_CONFIG)
    shutil.copy2(ROOT / "assets" / "icon_64.png", ui / "images" / "64.png")
    shutil.copy2(ROOT / "assets" / "icon_256.png", ui / "images" / "256.png")


    tgz = dest / "app.tgz"
    with tarfile.open(tgz, "w:gz", compresslevel=6) as tar:
        for child in sorted(APP_TGZ_DIR.iterdir()):
            tar.add(child, arcname=child.name, recursive=True)
    return tgz


def build() -> Path:
    t0 = time.time()
    _clean(STAGE)

    print("[1/5] 解包 x86_64 与 aarch64 依赖 ...")
    sitepkgs = SITEPKGS
    n = unpack_wheels(sitepkgs, WHEELS)
    sitepkgs_arm = SITEPKGS_ARM
    n_arm = unpack_wheels(sitepkgs_arm, WHEELS_ARM)
    print(f"      x86_64 {n} 个文件 / aarch64 {n_arm} 个文件")

    print("[2/5] 构建 app.tgz ...")
    tgz = build_app_tgz(STAGE, sitepkgs, sitepkgs_arm)
    size_mb = tgz.stat().st_size / 1048576
    print(f"      {size_mb:.1f} MB")

    print("[3/5] 写入 manifest / 图标 / 配置 ...")
    checksum = hashlib.md5(tgz.read_bytes()).hexdigest()
    _write(STAGE / "manifest", MANIFEST + f"checksum        = {checksum}\n")
    shutil.copy2(ROOT / "assets" / "icon_64.png", STAGE / "ICON.PNG")
    shutil.copy2(ROOT / "assets" / "icon_256.png", STAGE / "ICON_256.PNG")
    _write_json(STAGE / "config" / "privilege", PRIVILEGE)
    _write_json(STAGE / "config" / "resource", {})

    # 关键：desktop_uidir 指向的 ui/ 必须位于 fpk 根层，
    # 系统先校验该目录存在，缺失会直接报「应用包不符合系统要求」。
    ui_root = STAGE / "ui" / "images"
    ui_root.mkdir(parents=True, exist_ok=True)
    _write_json(STAGE / "ui" / "config", UI_CONFIG)
    shutil.copy2(ROOT / "assets" / "icon_64.png", ui_root / "64.png")
    shutil.copy2(ROOT / "assets" / "icon_256.png", ui_root / "256.png")

    print("[4/5] 写入生命周期脚本 ...")
    for name, content in SCRIPTS.items():
        _write(STAGE / "cmd" / name, content.replace("__PORT__", str(PORT)), 0o755)
    _write_json(STAGE / "wizard" / "config", [])
    _write_json(STAGE / "wizard" / "install", WIZARD_INSTALL)

    print("[5/5] 打包 fpk ...")
    DIST.mkdir(parents=True, exist_ok=True)
    fpk = DIST / f"{APPNAME}-{VERSION}-all.fpk"
    with tarfile.open(fpk, "w:gz", compresslevel=6) as tar:
        for name in ("manifest", "ICON.PNG", "ICON_256.PNG", "app.tgz"):
            ti = tar.gettarinfo(str(STAGE / name), name)
            ti.mode = 0o644
            with open(STAGE / name, "rb") as fh:
                tar.addfile(ti, fh)
        # cmd 下的脚本必须是 0755，否则安装后无法执行
        _add_tree(tar, STAGE, "cmd", exec_mode=0o755)
        for d in ("config", "wizard", "ui"):
            _add_tree(tar, STAGE, d, exec_mode=0o644)

    print(f"\n完成：{fpk}")
    print(f"  大小 {fpk.stat().st_size / 1048576:.1f} MB  耗时 {time.time() - t0:.0f}s")
    print(f"  app.tgz MD5 {checksum}")
    return fpk


if __name__ == "__main__":
    build()
