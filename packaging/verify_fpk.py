"""校验 .fpk 是否符合 fnOS 应用包契约。

在安装到飞牛之前先做静态检查，避免上传后才在应用中心报错。
用法：python packaging/verify_fpk.py dist/PageFix-1.0-x86.fpk
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

OK, FAIL, WARN = [], [], []


def check(cond: bool, label: str, detail: str = "") -> bool:
    (OK if cond else FAIL).append(label)
    print(f"  {'✅' if cond else '❌'} {label}{('  ' + detail) if detail else ''}")
    return cond


def warn(label: str, detail: str = "") -> None:
    WARN.append(label)
    print(f"  ⚠️  {label}{('  ' + detail) if detail else ''}")



def _find_bash() -> str | None:
    """定位可用的 POSIX bash。

    Windows 上 PATH 里的 bash 常是 System32 下的 WSL 启动器，
    对 stdin 执行 `bash -n` 会报"未安装 WSL 分发"，必须排除。
    """
    import shutil as _sh

    for c in (
        _sh.which("bash"),
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
        "/bin/bash",
    ):
        if c and Path(c).exists() and "System32" not in c:
            return c
    return None


BASH = _find_bash()

def parse_manifest(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def main(fpk_path: Path) -> int:
    print(f"校验 {fpk_path.name}  ({fpk_path.stat().st_size / 1048576:.1f} MB)\n")

    print("① 容器结构")
    names: list[str] = []
    modes: dict[str, int] = {}
    with tarfile.open(fpk_path, "r:gz") as tar:
        for m in tar.getmembers():
            names.append(m.name)
            modes[m.name] = m.mode
    roots = {n.split("/")[0] for n in names}
    for need in ("manifest", "ICON.PNG", "ICON_256.PNG", "app.tgz", "cmd", "config"):
        check(need in roots, f"根层存在 {need}")
    if "wizard" in roots:
        check(True, "根层存在 wizard")
    if any(n.startswith("META-INF/") for n in names):
        for need in ("META-INF/signature.json", "META-INF/checksums.json", "META-INF/developer.crt"):
            check(need in names, f"签名包含 {need}")
    else:
        warn("未签名调试包（缺少 META-INF/）", "仅可用于本地安装测试，正式上架需用开发者证书经 fnpack build 签名")

    print("\n② manifest")
    tmp = Path(tempfile.mkdtemp(prefix="fpkchk_"))
    with tarfile.open(fpk_path, "r:gz") as tar:
        tar.extractall(tmp)
    mf_text = (tmp / "manifest").read_text(encoding="utf-8")
    mf = parse_manifest(mf_text)
    appname = mf.get("appname", "")
    check(3 <= len(appname) <= 32, "appname 长度 3-32", appname)
    check(bool(mf.get("version")), "version 存在", mf.get("version", ""))
    check(bool(mf.get("display_name")), "display_name 存在", mf.get("display_name", ""))
    check(mf.get("source") == "thirdparty", "source=thirdparty")
    check(mf.get("platform") in ("x86", "arm", "all"), "platform 合法", mf.get("platform", ""))
    check("arch" not in mf, "未使用已废弃的 arch 字段")
    port = mf.get("service_port", "")
    check(port.isdigit() and 1 <= int(port) <= 65535, "service_port 合法", port)
    check(mf.get("ctl_stop") in ("true", "false"), "ctl_stop 合法", mf.get("ctl_stop", ""))
    if "install_dep_apps" in mf:
        check(True, "声明依赖运行时", mf["install_dep_apps"])
    check(bool(mf.get("os_min_version")), "声明最低系统版本 os_min_version", mf.get("os_min_version", ""))

    app_tgz = tmp / "app.tgz"
    real_md5 = hashlib.md5(app_tgz.read_bytes()).hexdigest()
    check(mf.get("checksum") == real_md5, "checksum 与 app.tgz 的 MD5 一致", real_md5[:12] + "...")

    print("\n③ 图标")
    try:
        from PIL import Image

        for name, want in (("ICON.PNG", 64), ("ICON_256.PNG", 256)):
            p = tmp / name
            im = Image.open(p)
            check(im.size == (want, want), f"{name} 尺寸 {want}×{want}", f"实际 {im.size[0]}×{im.size[1]}")
            check(p.stat().st_size <= 1024 * 1024, f"{name} 小于 1MB", f"{p.stat().st_size // 1024}KB")
    except Exception as e:
        warn("无法校验图标", str(e))

    print("\n④ 生命周期脚本")
    cmd_dir = tmp / "cmd"
    for name in ("main", "install_init", "install_callback", "uninstall_init", "uninstall_callback"):
        p = cmd_dir / name
        if not check(p.exists(), f"存在 cmd/{name}"):
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        check(text.startswith("#!/bin/bash"), f"cmd/{name} 有 shebang")
        check("\r\n" not in text, f"cmd/{name} 使用 LF 换行")
        # 通过 stdin 交给 bash，避免 Windows 路径反斜杠被 bash 误解析
        if BASH:
            r = subprocess.run([BASH, "-n"], input=text.encode("utf-8"), capture_output=True)
            err = r.stderr.decode("utf-8", "ignore").strip()[:90] if r.returncode else ""
            check(r.returncode == 0, f"cmd/{name} 语法正确", err)
        else:
            warn(f"未找到可用 bash，跳过 cmd/{name} 语法检查")
        mode = modes.get(f"cmd/{name}", 0) & 0o777
        if mode & 0o111:
            check(True, f"cmd/{name} 打包权限为可执行", oct(mode))
        else:
            # 官方 Windows 版 fnpack 写入 tar 的普通文件固定为 0666（Linux 构建保留 0755），
            # 安装器会处理脚本执行权限，这里只做提示，不判失败。
            warn(f"cmd/{name} 未带可执行位", f"mode={oct(mode)}，Windows 版 fnpack 特征")
    main_sh = (cmd_dir / "main").read_text(encoding="utf-8", errors="ignore")
    for kw in ("start)", "stop)", "status)", "exit 3"):
        check(kw in main_sh, f"cmd/main 处理 {kw.rstrip(')')}")

    print("\n⑤ 配置")
    priv = json.loads((tmp / "config" / "privilege").read_text(encoding="utf-8"))
    check(priv.get("defaults", {}).get("run-as") in ("package", "root"), "privilege 定义 run-as",
          priv.get("defaults", {}).get("run-as", ""))
    check(bool(priv.get("username")), "privilege 定义 username", priv.get("username", ""))
    check((tmp / "config" / "resource").exists(), "存在 config/resource")

    print("\n⑥ app.tgz 内容")
    app_tmp = tmp / "app_extract"
    app_tmp.mkdir(exist_ok=True)
    with tarfile.open(app_tgz, "r:gz") as tar:
        members = tar.getmembers()
        tar.extractall(app_tmp)
    top = {m.name.split("/")[0] for m in members}
    check("ui" in top, "含桌面入口目录 ui/")
    check((app_tmp / "ui" / "config").exists(), "含 ui/config")
    ui_cfg = json.loads((app_tmp / "ui" / "config").read_text(encoding="utf-8"))
    entries = ui_cfg.get(".url", {})
    check(len(entries) > 0, "ui/config 定义了入口", ", ".join(entries.keys()))
    launch = mf.get("desktop_applaunchname", "")
    check(launch in entries, "desktop_applaunchname 与入口 ID 一致", launch)
    for key in ("icon", "type", "port", "url", "allUsers"):
        check(any(key in v for v in entries.values()), f"入口含 {key} 字段")

    check((app_tmp / "run.py").exists(), "含启动脚本 run.py")
    check((app_tmp / "app" / "main.py").exists(), "含应用代码 app/main.py")
    check((app_tmp / "app" / "web" / "index.html").exists(), "含前端 app/web/index.html")

    # 2.0.5 起单包双架构：按 manifest platform 检查对应的 site-packages-* 目录；
    # 旧版单架构包（site-packages/）仍保持兼容校验。
    platform = mf.get("platform", "")
    site_specs = []
    if platform in ("x86", "all"):
        site_specs.append(("site-packages-x86_64", "x86_64", 0x3E))
    if platform in ("arm", "all"):
        site_specs.append(("site-packages-aarch64", "aarch64", 0xB7))
    if not any((app_tmp / n).exists() for n, _, _ in site_specs):
        legacy = app_tmp / "site-packages"
        if legacy.exists():
            site_specs = [("site-packages", "x86_64", 0x3E)]
    for name, arch, machine in site_specs:
        sp = app_tmp / name
        check(sp.exists(), f"含内置依赖 {name}/")
        if not sp.exists():
            continue
        for mod in ("fastapi", "cv2", "numpy", "onnxruntime", "rapidocr", "pymupdf"):
            check((sp / mod).exists(), f"{name} 依赖包含 {mod}")

        ort_so = list((sp / "onnxruntime" / "capi").glob("*.so"))
        if not ort_so:
            check(False, f"{name} 含 onnxruntime 原生库")
        else:
            head = ort_so[0].read_bytes()[:20]
            check(head[:4] == b"\x7fELF", f"{name} onnxruntime 为 Linux ELF 二进制")
            e_machine = int.from_bytes(head[18:20], "little") if len(head) >= 20 else 0
            check(e_machine == machine, f"{name} onnxruntime 架构为 {arch}",
                  f"e_machine=0x{e_machine:x}")
        models = list((sp / "rapidocr" / "models").glob("*.onnx"))
        check(len(models) >= 2, f"{name} 内置 OCR 模型", f"{len(models)} 个")

    print("\n⑦ 体积")
    total = sum(m.size for m in members)
    print(f"  app.tgz 解压后 {total / 1048576:.0f} MB，fpk {fpk_path.stat().st_size / 1048576:.1f} MB")
    if fpk_path.stat().st_size > 10 * 1024**3:
        check(False, "fpk 小于 10GB")

    print("\n" + "=" * 52)
    print(f"通过 {len(OK)}  失败 {len(FAIL)}  警告 {len(WARN)}")
    if FAIL:
        print("失败项：", FAIL)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    p = Path(sys.argv[1] if len(sys.argv) > 1 else "dist/PageFix-1.0-x86.fpk")
    sys.exit(main(p))
