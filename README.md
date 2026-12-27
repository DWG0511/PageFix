# 正页 PageFix

> 仓库地址：https://github.com/DWG0511/PageFix　·　作者：[@DWG0511](https://github.com/DWG0511)

一个电脑端的扫描工具，专门处理别人发来的照片。

微信、QQ 里收到的合同、票据、病历随手拍，拖进去就自动找纸边、把歪的拉正、把阴影去掉，多页合成一份 PDF。文字识别在本机跑，断网也能用，出的 PDF 能搜能复制，表格直接导成 Excel。文件只存在自己的硬盘上，也支持飞牛 NAS 存档。

> 不依赖任何云端 OCR 与私有 SDK，全部处理在本机 / NAS 完成。一套服务两端复用：Windows 双击启动，飞牛用应用包常驻，手机浏览器可直接拍照上传。

---

## 零、下载与安装

安装包放在 Releases（GitHub 对单文件有 100MB 限制，二进制不进仓库）：

**https://github.com/DWG0511/PageFix/releases/latest**

| 平台 | 文件 | 用法 |
|---|---|---|
| Windows 10/11 x64 | `PageFix-2.0.3-Windows-x64.zip` | 解压到任意目录，双击 `PageFix.exe` |
| 飞牛 fnOS（x86 & ARM） | `PageFix-2.0.6-all.fpk` | 应用中心 → 设置 → 手动安装应用 |

Windows 版为便携式：内置 Python 运行时与 OCR 模型，无需安装依赖；数据存在 exe 同级的 `data/` 目录，删目录即彻底卸载，无注册表残留。启动后常驻系统托盘，右键可打开界面或退出。

**飞牛 fpk 安装步骤**

1. 飞牛桌面打开「应用中心」→ 右上角「设置」（齿轮）→「手动安装应用」
2. 选择 `PageFix-2.0.6-all.fpk`
3. 弹出「未经验证应用安全提示」时点 **继续安装**（自编译包无官方签名，属正常提示）
4. 若提示依赖变更（Python 3.12），确认即可，系统会自动启停依赖运行时
5. 进度走完后桌面出现「正页」图标，点开即用；也可在同网段的手机浏览器访问 `http://<飞牛IP>:8765` 直接拍照扫描

装机前可先自检包是否完整：

```bash
python packaging/verify_fpk.py PageFix-2.0.6-all.fpk
```

fpk 依赖飞牛官方运行时 `python312`（安装时由系统自动拉取），应用本体内置了全部 Linux 依赖（含 OCR 模型），装完不需要联网即可跑 OCR。扫描件存放在应用数据目录，关闭页面时会自动清空本次会话文档；卸载不会自动删除数据目录。

---

## 一、能力对照

| 能力 | 布丁扫描 | 正页 PageFix | 说明 |
|---|---|---|---|
| 自动识别纸张边界 | ✅ | ✅ | 四路掩膜（Canny / 自适应阈值 / Sobel / 亮度投影）并行检测 + 几何评分择优 |
| 透视矫正 | ✅ | ✅ | 四点透视变换，支持拖动四角与边中点微调 |
| 滤镜 | ✅ 十余种 | ✅ 7 种 | 原图 / 增强 / 黑白 / 灰度 / 去阴影 / 合同 / 清晰 |
| 去阴影 | ✅ | ✅ | 低频光照估计 + 逐通道除法补偿 |
| 黑白文档 | ✅ | ✅ | Sauvola 局部自适应二值化，低对比与阴影区不糊 |
| 多页合并 PDF | ✅ | ✅ | A4 居中排版或原图尺寸，150/200/300 dpi 可选 |
| 可搜索 PDF | ✅ | ✅ | OCR 结果写入不可见文字层，可用 Ctrl+F 检索、可复制 |
| 文字识别 OCR | ☁️ 云端 | ✅ 本地 | RapidOCR（PP-OCRv4/v5 ONNX），纯 CPU，无需联网 |
| 表格识别导出 Excel | ✅ | ✅ | 文本行聚类 + 列区间合并，输出 .xlsx |
| 长图拼接 | ✅ | ✅ | 统一宽度纵向拼接，页间距可调 |
| 证件拼版 | ✅ | ✅ | 身份证/护照/户口本/驾驶证/银行卡，A4 300dpi 直接打印 |
| 水印 | ✅ | ✅ | 平铺斜向文字水印，导出时叠加 |
| 文档库 | ✅ | ✅ | SQLite 索引 + 缩略图墙，支持重命名、删除 |
| 云同步 | ✅ 商业云 | ⚠️ 替代方案 | 数据落在 NAS 卷上，由飞牛自身的同步/备份能力覆盖 |

未实现：AI 擦除、拍照翻译、题目识别、漫画风滤镜。这些依赖专用模型，属于二期范畴。

---

## 二、Windows 部署（源码方式）

### 方式 A：一键脚本（推荐）

1. 安装 **Python 3.11 或 3.12**（[下载页](https://www.python.org/downloads/)），安装时勾选 **Add python.exe to PATH**。
   > 不建议 3.13：onnxruntime 在部分 3.13 环境下会出现 DLL 加载失败。若只能用 3.13，扫描、滤镜、PDF 等全部功能仍可用，仅 OCR 会自动降级关闭。
2. 双击 `start.bat`。
   - 首次运行会自动创建 `.venv` 并安装依赖（约 3–8 分钟，取决于网速）。
   - 之后每次启动约 2 秒。
3. 浏览器自动打开 `http://127.0.0.1:8765`。

首次启动后请在右侧「文字识别」区确认引擎状态：显示「本地引擎就绪」即可用 OCR；若显示黄色提示，说明当前 Python 环境下 onnxruntime 不可用，扫描与导出功能不受影响。

### 方式 B：手动启动

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python run.py
```

依赖安装慢时改用国内镜像：

```bat
.venv\Scripts\pip install -r requirements.txt -i https://repo.huaweicloud.com/repository/pypi/simple
```

局域网内其它设备（含手机）访问 `http://<本机IP>:8765` 即可，Windows 防火墙首次会弹窗，选择「允许专用网络」。

> **便携版（`PageFix.exe`，走 `launcher.py`）默认只监听 `127.0.0.1`**，即只有本机能打开。
> 需要手机拍照上传时，先设环境变量再启动：
> `set PAGEFIX_HOST=0.0.0.0 && PageFix.exe`，然后手机访问 `http://<电脑IP>:8765`。
> 注意这样同网段的任何设备都能读写你的扫描件，公用网络下不要开。

---

## 三、飞牛 fnOS 部署（Docker 方式）

### 前置条件

飞牛已开启 Docker（应用中心安装「Docker」或「容器管理」），并准备一个存放数据的目录，例如 `/vol1/1000/docker/pagefix`。

### 步骤

1. 把本项目整个目录上传到飞牛，例如 `/vol1/1000/docker/pagefix`。
   可通过飞牛文件管理器的 SMB 共享直接拖入，或 SSH + `scp`。
2. 修改 `docker-compose.yml` 中的卷映射，指向真实路径：

```yaml
    volumes:
      - /vol1/1000/docker/pagefix/data:/data
```

3. 在飞牛「Docker → 项目 → 新建项目」，选择该目录下的 `docker-compose.yml`，启动。
   或 SSH 执行：

```bash
cd /vol1/1000/docker/pagefix
docker compose up -d --build
```

4. 访问 `http://<飞牛IP>:8765`。

### 国内网络加速

镜像构建需要从 PyPI 下载依赖。若拉取缓慢，编辑 `docker-compose.yml`：

```yaml
    build:
      args:
        PIP_INDEX_URL: https://pypi.tuna.tsinghua.edu.cn/simple
```

### 手机使用

手机连同一局域网，浏览器打开 `http://<飞牛IP>:8765`：

- 首页「用手机拍照」直接调起后置摄像头；
- 底部工具条切换页面 / 滤镜 / 导出；
- iOS Safari 可「添加到主屏幕」，获得接近原生 App 的体验。

> 如需公网访问，建议通过飞牛的「远程访问」或反向代理 + HTTPS，不要直接把 8765 端口暴露到公网。

### 域名访问

fpk 的桌面入口登记为 `type: url` + `port: 8765`：装好后点「正页」图标，不会像默认的 `type: local` 那样去反代 `127.0.0.1` 的内嵌窗口，而是直接用浏览器打开 `http://<飞牛IP>:8765`，整套界面（含裁剪框、拖拽上传、手机拍照）都在原生浏览器里跑，不会碰上内嵌窗口的下载 / 拖放限制。

想用自己的域名，两条路都行：

1. **域名 + 端口直连（最省事）**：域名加 A / AAAA 记录指向飞牛，浏览器访问 `http://<你的域名>:8765`。启动脚本默认仅监听 IPv4（`0.0.0.0`），不监听公网 IPv6；如需 IPv6 双栈，须在飞牛应用的安装向导中显式开启并知悉公网暴露风险。所有访问均需输入向导中设置的密码。注意这时是明文 HTTP，只适合内网或做过访问控制的场景。
2. **反代到 443（推荐）**：在飞牛的 Nginx 里把域名 `location /` 反代到 `http://127.0.0.1:8765`，带上 `client_max_body_size 128m`（单次导入上限 40MB，留余量）和 `proxy_read_timeout 600s`（OCR / 批量导出较慢）。这样走 HTTPS，端口对外只暴露 443。

> 若面板开启了 HSTS，浏览器会把 `http://<域名>:8765` 强升成 `https://`，导致端口直连打不开——这种环境请走第 2 条反代。

---

## 四、使用流程

1. **导入**：拖拽图片到窗口、`Ctrl+V` 粘贴截图、或点击「选择图片」多选/整文件夹。
2. **自动处理**：服务端检测纸张边界 → 透视矫正 → 应用「增强」滤镜。
3. **微调**：右侧打开「显示裁剪框」，拖动四角或边中点；`左转/右转` 校正方向；切换滤镜实时预览。
4. **排序**：左侧页面栏拖动缩略图调整顺序。
5. **识别**（可选）：`识别本页` 或 `识别全部`，结果可一键复制；表格内容会还原成网格，两种入口都会保存表格结构，可直接导 Excel。
6. **导出**：
   - PDF：A4 居中或原尺寸，勾选「生成可搜索 PDF」需先完成 OCR；
   - 图片 ZIP / 长图 / Excel / 纯文本；
   - 可叠加斜向平铺水印文字。
7. **预览与打印**：点击顶栏「打印预览」（或按 `Ctrl+P`，手机端在底部工具条点「打印」）进入预览模式，查看分页、页边距与页脚页码；确认后点击「打印」调起系统打印。纸张大小与方向不固定，由系统打印设置决定，页面与页边距会自动适配所选纸张；预览与打印结果会自动隐藏顶栏、侧栏、操作按钮、弹窗等非打印元素，只保留内容页与必要样式，每页独立分页。
8. **自动清空**：关闭或离开页面时，本次会话打开的文档会自动从服务端删除（页面图片与导出物一并清理）；下次打开默认新建空白文档，不再自动恢复上次扫描内容。仍可通过带 `?doc=<文档ID>` 的链接显式打开已存在的文档（关闭该页面后同样会清空）。

---

## 五、技术架构

```
浏览器（HTML/CSS/JS，无框架，响应式）
        │  REST / JSON + multipart
        ▼
FastAPI（app/main.py）
  ├─ 图像处理  app/imaging/   检测 · 透视 · 滤镜（OpenCV）
  ├─ OCR      app/ocr/        RapidOCR 引擎 · 表格结构还原
  ├─ 导出     app/exporter/   PDF · ZIP · 长图 · Excel · 证件拼版
  └─ 存储     app/storage.py  SQLite 元数据 + 文件目录
        │
        ▼
   data/
     db.sqlite3
     docs/<文档ID>/pages/<页ID>/{source,full,preview,thumb}.jpg
     docs/<文档ID>/exports/
```

设计取舍：

- **一套 Web 应用而非两套客户端**：扫描类工具的主战场是「手机拍、电脑看」，浏览器天然跨端；避免 Windows 与 NAS 两套 UI 的维护成本翻倍。
- **服务端处理图像**：NAS 上 CPU 富余，手机端无需装任何 App；同时保证同一页在任意设备上渲染一致。
- **本地 OCR**：不依赖云端接口，隐私可控，断网可用；代价是首次构建需下载模型（约 15 MB，随 rapidocr 包分发）。
- **SQLite 而非数据库服务**：单用户/小团队场景下零运维，备份就是拷贝目录。

---

## 六、配置项

均为环境变量，Windows 可在 `start.bat` 前 `set`，Docker 在 compose 的 `environment` 中配置。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PAGEFIX_DATA` | `./data` | 数据目录 |
| `PAGEFIX_PORT` | `8765` | 监听端口；便携版把它当作**起始端口**，占用时自动向后试 20 个 |
| `PAGEFIX_ACCESS_PASSWORD` | 空 | 访问密码；设置后所有页面与接口需 HTTP Basic 认证（飞牛打包由向导设置） |
| `PAGEFIX_IPV6_ENABLED` | 空 | 设为 `1` 才允许 IPv6 双栈监听，默认关闭避免公网暴露 |
| `PAGEFIX_HOST` | `0.0.0.0`（源码/Docker）<br>`127.0.0.1`（便携版） | 监听地址；便携版想给手机访问需显式设为 `0.0.0.0` |
| `PAGEFIX_MAX_UPLOAD_MB` | `40` | 单张图片上限 |
| `PAGEFIX_FULL_SIDE` | `4000` | 处理图最长边像素 |
| `PAGEFIX_FONT` | 自动探测 | 可搜索 PDF 使用的中文字体路径 |

---

## 七、数据与备份

所有数据在 `data/` 一个目录内：`db.sqlite3` 是索引，`docs/` 是图片与导出物。

- 备份：需要保留扫描件时，请在页面仍打开时直接复制 `data/` 目录或导出文件（下载到本机的文件不受清理影响）。
- 迁移：把 `data/` 放到新机器的同位置即可。
- 清理：关闭或离开页面时，本次会话打开的文档目录（页面图与 `docs/<id>/exports/`）会自动删除；在界面中手动删除文档也会同步删除其目录。

---

## 八、已知限制

1. **OCR 依赖 onnxruntime**：极少数 Python 环境（如某些 3.13 便携版）无法加载 onnxruntime，此时 OCR 自动关闭并在界面提示，其余功能完全正常。Docker 镜像使用 Python 3.11 + 官方 wheel，不受影响。
2. **HEIC 格式**：iPhone 直出的 HEIC 需 `pillow-heif` 支持，默认未安装；建议在手机端选择「兼容性最佳」或先转 JPG。
3. **扫描件已裁切**：对本身已是纯白背景、无边缘的图片，检测会回退为整图，不影响导出。
4. **大幅面倾斜**：倾斜超过约 45° 时四角排序可能出错，用「自动」重检或手动拖角可解决。
5. **表格还原**：按物理位置归格，跨行合并单元格不做语义合并，内容不会丢失但需人工核对。
6. **并发**：图像处理为 CPU 密集，单进程串行。
7. **NAS 上的 OCR 耗时**：实测在四核低功耗 x86 NAS 上单页约 9–10 秒（同图在桌面 CPU 上约 1.4 秒），瓶颈是低功耗 CPU 的浮点性能，非程序问题。批量识别多页时请预留时间。
8. **可搜索 PDF**：飞牛等精简系统不带中文字体文件，程序会自动回退到 MuPDF 内置 CJK 字体，文字层仍可检索，每页仅增加约 12KB。

---

## 九、自行打包

### Windows 可执行程序

```bat
python -m pip install pyinstaller pystray pywin32
python packaging/make_icon.py
python -m PyInstaller --noconfirm --distpath dist/win --workpath _draft/pyi packaging/PageFix.spec
```

产物 `dist/win/PageFix/`，双击 `PageFix.exe` 运行。要点：

- `packaging/PageFix.spec` 会随包分发一份新版 `msvcp140.dll` —— 系统若停留在 VS2015 时代（msvcp140 14.00），onnxruntime 导入即崩溃，这是最常见的一类"OCR 用不了"。
- 剔除了 OpenCV 的 ffmpeg 视频编解码库（40MB），本应用只做图片解码，不受影响。
- onedir 而非 onefile：onefile 每次启动要解压约 320MB 到临时目录，冷启动 10 秒以上。

### 飞牛 fpk 应用包（2.0.6：x86 与 ARM 单包 + 访问鉴权 + 关闭自动清空）

```bash
# 1) 下载 x86_64 依赖（跳过 Windows 专属包）
grep -v 'sys_platform' requirements.txt > requirements-linux.txt
python -m pip download --only-binary=:all: \
  --platform manylinux_2_28_x86_64 --platform manylinux_2_27_x86_64 \
  --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 \
  --python-version 312 --implementation cp --abi cp312 \
  -d packaging/fpk/wheels -r requirements-linux.txt

# 2) 下载 aarch64 依赖
python -m pip download --only-binary=:all: \
  --platform manylinux_2_28_aarch64 --platform manylinux_2_27_aarch64 \
  --platform manylinux2014_aarch64 --platform manylinux_2_17_aarch64 \
  --python-version 312 --implementation cp --abi cp312 \
  -d packaging/fpk/wheels-arm -r requirements-linux.txt

# 3) 安装官方 fnpack（1.3.4+，见 https://developer.fnnas.com/docs/cli/fnpack/），
#    本地调试生成未签名包：
python packaging/build_fpk.py --nosign
#    正式签名包（先导入开发者证书，或直接传入密钥与证书）：
fnpack cert import -key ./developer.key -crt ./developer.crt
python packaging/build_fpk.py --key ./developer.key --cert ./developer.crt
```

产物 `dist/PageFix-2.0.6-all.fpk`。构建脚本按官方开发文档组织 fnpack 项目（`app/` + `cmd/` + `config/` + `wizard/` + `manifest` + 图标），由官方 `fnpack build` 校验并生成 `app.tgz`、`manifest.checksum` 与 `.fpk`；本地调试包仅用于安装测试，正式上架必须使用当前开发者的有效证书签名（`META-INF/`）。

包内 `site-packages-x86_64/` 与 `site-packages-aarch64/` 各含一套 CPython 3.12 原生依赖，`cmd/main` 按 `uname -m` 选择对应目录；商店显示为 x86 & ARM。包结构与官方文档一致：

```
manifest              appname/version/platform/os_min_version/service_port/install_dep_apps/checksum
ICON.PNG  ICON_256.PNG
app.tgz               应用运行时 + 双架构 site-packages-* + 桌面入口 ui/
cmd/                  main(start/stop/status) + install_*/uninstall_*/upgrade_*/config_*
config/               privilege(package 用户) + resource
wizard/               install / uninstall 向导与 config
```

入口 `app/ui/config` 使用 `type=url` + 独立端口 8765（自带 HTTP Basic 访问密码鉴权），图标为 `images/icon_{0}.png`。`manifest.checksum` 由 fnpack 生成（`app.tgz` 的 MD5）。`cmd/main` 的 `status` 按契约返回 0（运行中）/ 3（未运行），并校验进程命令行防止 PID 复用误判。

### 容器镜像（可选）

`Dockerfile` 与 `docker-compose.yml` 保留，适合群晖等已有 Docker 的场景：

```bash
docker compose up -d --build
```

---

## 十、目录结构

```
.
├── app/
│   ├── main.py              FastAPI 路由与流水线编排
│   ├── config.py            配置
│   ├── storage.py           SQLite + 文件管理
│   ├── imaging/             检测 / 透视 / 滤镜
│   ├── ocr/                 OCR 引擎 / 表格还原
│   ├── exporter/            PDF / 图片 / Excel / 证件拼版
│   └── web/                 前端（index.html / style.css / app.js）
├── data/                    运行时数据（自动创建）
├── run.py                   启动入口
├── start.bat / start.sh     Windows / Linux 启动脚本
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```
