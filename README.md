# EpsilonDesk

[English](README.en.md) | 中文

EpsilonDesk（简称 **eDesk**；代码、配置与命令统一使用 `edesk`）是一个自包含的轻量级 **Web 桌面**：一个小型 Python 服务加一套零构建的原生前端，在浏览器里提供窗口管理、终端和系统控制，背后连接一台真实机器。

它面向无头 Linux 服务器、低内存单板机与掌机，也适合作为 Homelab 的本地控制台；在 Windows 上可直接运行，便于开发与调试。整套前端不依赖 npm、打包器或 CDN，后端只使用 Python 标准库与一个 HTTP/WebSocket 库。

## 截图

像素星空壁纸下的 EpsilonDesk 界面：

<p align="center">
  <img src="docs/images/01-desktop.jpg" width="100%" alt="桌面">
  <br><br>
  <b>桌面</b>
</p>

<p align="center">
  <img src="docs/images/02-system-resources.jpg" width="100%" alt="系统资源">
  <br><br>
  <b>系统资源</b>
</p>

<p align="center">
  <img src="docs/images/03-network.jpg" width="100%" alt="网络">
  <br><br>
  <b>网络</b>
</p>

<p align="center">
  <img src="docs/images/04-audio.jpg" width="100%" alt="音频">
  <br><br>
  <b>音频</b>
</p>

<p align="center">
  <img src="docs/images/05-battery.jpg" width="100%" alt="电池">
  <br><br>
  <b>电池</b>
</p>

<p align="center">
  <img src="docs/images/06-terminal.jpg" width="100%" alt="终端">
  <br><br>
  <b>终端</b>
</p>

<p align="center">
  <img src="docs/images/07-fastfetch.jpg" width="100%" alt="fastfetch">
  <br><br>
  <b>fastfetch</b>
</p>

<p align="center">
  <img src="docs/images/08-btop.jpg" width="100%" alt="btop">
  <br><br>
  <b>btop</b>
</p>

<p align="center">
  <img src="docs/images/09-pnana.jpg" width="100%" alt="Pnana">
  <br><br>
  <b>Pnana</b>
</p>

<p align="center">
  <img src="docs/images/10-rig-radio.jpg" width="100%" alt="rig 电台">
  <br><br>
  <b>rig 电台</b>
</p>

## 核心能力

### Web 桌面

- **滚动带窗口管理**：窗口不叠放、不自由拖拽，而是排成一条可横向滚动的带子；焦点窗口停在屏幕中央，两侧露出邻窗边缘，点击或滚动即可切换。带子有跟手拖拽、惯性与弹簧吸附，窄屏自动收为单窗铺满。
- **顶部状态栏**：胶囊状状态栏，集中显示时钟、Wi-Fi、供电与系统资源，展开后可执行网络与电源操作。
- **外观**：照片壁纸、12 款内置配色主题（Catppuccin、Tokyo Night、Dracula、Nord、Gruvbox、Rosé Pine 等）；主题包可为单个主题绑定壁纸、字体与终端配色，并同步生成 xterm 与 code-server 色表。

### 终端

- **真实 PTY**：Linux/POSIX 使用原生 PTY，Windows 使用 ConPTY；不是命令回放或伪终端模拟。
- **多会话**：一个窗口内最多 6 个终端会话，带左侧会话栏、标签重命名、关闭确认与全屏模式。
- **交互细节**：终端搜索、括号粘贴保护、输入法组合门控、按字符宽度精确排版、滚动回看与 WebSocket 实时流。
- **命令审计**：解析 OSC 133 语义标记，记录命令开始、结束与退出码，写入审计日志。
- **独立终端页**：`/desk/term.html` 提供不进入桌面壳的整页终端，便于审查与排障。

### 应用集成

桌面可以把本机 TUI 程序作为独立窗口拉起，统一使用同一套终端渲染与窗口壳：

| 应用 | 用途 |
| --- | --- |
| Terminal | 内置完整终端 |
| rig 电台 | 网络电台 |
| PNANA | 文本编辑器（可选换行补丁，见下） |
| Lazygit | Git 版本管理 |
| Yazi | 文件管理器 |
| fzf | 模糊查找 |
| Glow | Markdown 文档浏览 |
| btop | 资源监视 |

这些程序不随仓库分发，桌面只调用系统 `PATH` 上的命令（`rig`、`lazygit`、`yazi` 等）。一键安装时加 `--with-tui` 即可按发行版安装缺失项；也可以单独运行安装引导：

```bash
./install.sh --with-tui                  # 安装服务，并安装缺失的 TUI 应用（默认华为云镜像）
./install.sh --with-tui --mirror official  # 同上，改用系统原有 apt 源
python3 scripts/install.py               # 交互：默认华为云镜像，检查缺失项并询问是否安装
python3 scripts/install.py --dry-run     # 只看会执行哪些命令
python3 scripts/install.py --mirror official  # TUI 依赖安装改用系统原有 apt 源
python3 scripts/install.py --without-tui # 只看状态与手动安装指引
```

脚本会按发行版选择 `apt` / `dnf` / `pacman` / `zypper`，Windows 使用 `winget`；没有现成包的程序给出官方获取方式，可随时跳过。装好后命令进入 `PATH`，对应应用即可打开；未安装的应用仍留在桌面，点开时显示安装提示，不影响其他功能。

#### PNANA 的换行补丁（可选）

PNANA 0.0.7 有一处显示缺陷：按回车新增行后，新行不会立刻画出来，看起来像"回车没反应"。原因是可见行数缓存（编辑器用来决定这一屏画多少行的缓存值）只在代码折叠变化时失效，行数变了仍旧复用旧值。

仓库随包提供补丁 [patches/pnana-newline-0.0.7.patch](patches/pnana-newline-0.0.7.patch)，只改两个文件（`include/pnana/core/document.h`、`src/core/document.cpp`）：给缓存补一个行数指纹，行数一变就作废重算。补丁锚定 0.0.7 的上下文，换版本需重新核对。

```bash
sha256sum PNANA-0.0.7.tar.gz   # 期望 57d6b1e381a06362d516bcc7bec9e98d9cdb5b068ec669b2d4aed8d5b7c24a55
tar xzf PNANA-0.0.7.tar.gz && cd PNANA-0.0.7
git apply --check -p1 ../patches/pnana-newline-0.0.7.patch && echo 可干净套用
patch -p1 < ../patches/pnana-newline-0.0.7.patch
git hash-object include/pnana/core/document.h src/core/document.cpp
```

打完补丁，这两行输出的内容指纹应为 `286b4e0e1062276922551dd9b7bd278681fbb408` 与 `27167506ff79de36a933a33d0731e0d212cf3d1c`（打补丁之前分别是 `2d29484ce18a0d285c02426a9cb561df4b3853ba`、`19002e65f5b8c7cb97a2f2f46b48c0d26141c4e8`）。对不上说明源码版本或补丁内容有出入，先别往下构建。

构建依赖 FTXUI（终端界面库）6.1.6 或 6.1.9：发行版 apt 里的 5.0.0 缺 `ForceHandleCtrlC` 这个符号，上游 main 又已把它删掉，两者都编不过。已验证产物（arm64）指纹为 `e2ceab498ee16b4d70641e9abe5d5c2b1e7aba5ff7e366bc28ab167e56c76ddb`，换工具链不保证逐字节相同，只作参考。

设备侧的现成脚本：`scripts/x2_pnana_fix.sh` 是一条龙（远端幂等：下载、校验、打补丁、编译、A/B 验证、备份后原子覆盖），`scripts/x2_pnana_arm.sh` 在本机一侧配合（等上线、推脚本、追日志、取回产物）。

验证不靠肉眼：把程序吊在 pty（伪终端，模拟真实终端窗口）上喂固定输入，剥掉 ANSI 转义序列（终端里的颜色与光标控制码）后数关键字出现次数。未打补丁时 `CHARLIE` 出现 0 次、`SIX-foxtrot` 出现 2 次；打上补丁后分别是 1 次和 3 次。桌面真机已按此换装并复验通过。

### 系统与网络

- **真实指标**：CPU、内存、温度、电池、磁盘、网络接口与链路状态，数据来自 `/proc`、`/sys` 或 Windows 系统接口；无法采集的项直接缺席，不伪造读数。
- **系统控制**：关机、重启、休眠，systemd 单元查看与启停，journal 日志，时区设置。
- **网络**：Wi-Fi 扫描、连接、断开、已保存配置管理，以及热点开启；底层使用 NetworkManager，缺失时降级为只读状态。另有 netplan 试运行/回滚、防火墙规则与蓝牙状态/开关接口。
- **文件接口**：列目录、搜索、读取、写入、复制、移动、重命名、删除，以及 docx 只读预览。
- **TLS**：本地根 CA 加短命叶证书，叶证书自动写入本机局域网 IP；设备只需信任一次根证书，换 IP 或续期时重签叶证书即可。

### 访问与安全

- 前端启用严格 CSP：`script-src 'self'`、`style-src 'self'`，无内联脚本与内联样式；文本内容通过 `textContent` 构建，不做 HTML 字符串拼接。
- 所有变更请求校验 Origin 与 CSRF 令牌；终端仅对管理员会话开放，并按会话隔离 PTY；关键操作写入审计日志。
- 服务没有登录页：首次请求会就地建立本机管理员会话。**一键安装默认 local**：HTTP 8080 与 HTTPS 8443 都只监听 `127.0.0.1`。只有显式运行 `./install.sh --listen lan` 才会把 HTTPS 8443 绑到 `0.0.0.0`（HTTP 8080 仍只在本机），供局域网设备访问。**能连上 8443 的人即拥有管理员能力（包括真实终端），请只在可信网络开放，并用防火墙限制来源。**
- 手动从源码启动且不提供配置文件时，服务自身默认 HTTP `127.0.0.1:8080`、HTTPS `0.0.0.0:8443`；只开本机时请写 `[server] tls_listen_address = "127.0.0.1"`，或使用一键安装的默认 local 模式。

## 一键安装

在仓库根目录执行一条命令：

```bash
./install.sh
```

安装器会识别发行版（Ubuntu 24.04+/Debian 13+、Raspberry Pi OS Trixie+、Arch/Omarchy，WSL 尽力支持），检查 Python ≥ 3.12.1（发行版提供时通过包管理器安装，否则打印升级指引并退出），创建独立 venv 并安装 `aiohttp`，把源码复制到 `~/.local/share/edesk`，配置用户级 systemd 服务（不可用时退回后台启动器），启动并验证 `/api/v1/healthz`，最后打印访问地址。

如果已有 venv 缺 pip（例如之前缺 `python3.13-venv` 导致 ensurepip 不可用），安装器不会把它当成可复用 venv：会先尝试 `ensurepip`，缺少 venv 包时通过包管理器补装（如 `python3.13-venv`），仍失败才删除并重建 venv。

### 国内镜像源（华为云）

默认使用华为云镜像：`./install.sh` 只为本次安装进程（及其子进程）生成临时 `APT_CONFIG` 与 source list，指向华为云的 Debian 镜像（`trixie`、`trixie-updates`、`trixie-security`，随系统 Debian 代号生成）；`pip install aiohttp` 同时改用华为云 PyPI 源。系统原有 `/etc/apt` 配置与 Armbian 源（含 configng）保持原样、安装期间不访问，临时文件在安装结束或失败退出时自动删除。

```bash
./install.sh                            # 默认华为云 Debian/PyPI 镜像
./install.sh --mirror official          # 改用系统原有 apt 源与官方 PyPI
# 非交互安装局域网模式：
./install.sh --yes --listen lan
```

`--mirror official` 使用系统原有 apt 源与官方 PyPI；`--mirror auto` 在系统时区为中国时区或语言为 `zh_CN` 时自动选择华为云，否则用官方源；`--mirror huawei` 与默认行为相同。非 Debian/Armbian 或非 apt 系统会保留系统原有 apt 源（PyPI 仍使用华为云）。重复运行不会保存镜像选择，每次按命令行或 `EDESK_MIRROR` 决定。

访问模式默认 **local**：HTTP 8080 和 HTTPS 8443 都只绑 `127.0.0.1`。需要局域网访问时显式开启：

```bash
./install.sh --listen lan
```

lan 模式只把 HTTPS 8443 绑到 `0.0.0.0`，HTTP 8080 保持本机；安装器会打印 `https://<本机局域网 IP>:8443/desk/`，并提示用 `ufw` / `firewalld` 放行端口。面板没有登录页，能连上 8443 的人拥有管理员能力（包括真实终端），只在可信网络使用。

常用选项：

| 选项 | 说明 |
| --- | --- |
| `--yes` | 非交互；首次默认 local，TUI 默认不装 |
| `--listen local\|lan` | 访问模式；默认 local，`--yes` 首次也是 local |
| `--mirror official\|huawei\|auto` | 下载源；默认 huawei（仅本次安装临时使用华为云 Debian/PyPI 镜像，不改 `/etc/apt` 与 Armbian 源）；`official` 使用系统原有 apt 源与官方 PyPI；`auto` 按中国时区/中文环境自动选择 |
| `--with-tui` / `--without-tui` | 安装 / 跳过可选 TUI 应用 |
| `--dry-run` | 只打印动作，不改系统 |
| `--prefix DIR` | 自包含安装根，便于测试；不注册 systemd |
| `--http-port N` / `--https-port N` | 端口，默认 8080 / 8443 |
| `--uninstall` | 停服并删除程序、venv、配置（保留状态目录） |

重复运行是幂等的：已保存的访问模式与端口会沿用，显式传 `--listen` 或端口才覆盖。`--with-tui` 通过 `scripts/install.py` 调用系统包管理器，不把第三方二进制放进仓库；默认华为云镜像下 TUI 依赖安装继承同一套临时华为云 apt 配置，单独运行 `python3 scripts/install.py` 也支持（可加 `--mirror official` 改用系统原有 apt 源）。

### 手动运行

不使用安装器时，要求 Python ≥ 3.12.1 和 `aiohttp`（唯一第三方运行时库）。从源码树直接启动：

```bash
PYTHONPATH=src python3 -m edesk serve
```

打开 <http://127.0.0.1:8080/desk/>。这条路径使用服务自身默认配置；需要仅本机 HTTPS 时，把 `[server] tls_listen_address` 设为 `"127.0.0.1"`。开发机可用 `python3 scripts/dev_serve.py`，运行态放进仓库内的 `.dev-state/`。

### 配置

一键安装默认写入 `~/.local/share/edesk/config/edesk.toml`（`--prefix` 时为 `<prefix>/config/edesk.toml`），服务以 `--config` 显式加载。手动运行时配置文件为 `edesk.toml`，按以下顺序查找，也可用 `--config` 指定：

1. `/etc/edesk/edesk.toml`
2. `~/.config/edesk/edesk.toml`
3. `./edesk.toml`

所有字段都有默认值，没有配置文件也能启动。非 root 运行时可用 `EDESK_STATE_DIR` 指定会话、证书、日志等运行态目录。

### 局域网 HTTPS

一键安装使用 `./install.sh --listen lan`；安装器生成并维护本地 CA 与叶证书，启动后打印 `https://<设备IP>:8443/desk/`（端口可用 `--https-port` 修改），并提示用 `ufw` / `firewalld` 放行端口。手动运行时可用：

```bash
PYTHONPATH=src python3 -m edesk tls          # 查看/生成本地 CA 与叶证书
PYTHONPATH=src python3 -m edesk tls --status # 只看现状
```

根证书 `ca-cert.pem` 位于状态目录的 `tls/` 下：一键安装默认在 `~/.local/share/edesk/state/tls/ca-cert.pem`，使用 `--prefix` 时为 `<prefix>/state/tls/ca-cert.pem`。局域网模式仍建议用防火墙限制来源地址。

### 手机访问与横屏

手机或平板必须访问局域网 HTTPS 地址 `https://<设备IP>:8443/desk/`（HTTP 8080 只监听 `127.0.0.1`，手机无法访问）。在可信网络中放行 8443 后，用手机浏览器打开该地址。服务使用本地自签 CA，尚未信任根证书时浏览器通常会提示“证书不受信任”或“不是私密连接”：建议先在手机/平板的系统设置中安装并信任上面的 `ca-cert.pem` 再访问；仅在可信网络临时测试时，也可确认设备 IP 无误后按浏览器提示继续访问。

手机横屏采用渐进增强：网页不会强行锁定方向，只会在手机/平板的用户手势触发全屏成功后尝试 `screen.orientation.lock('landscape')`（例如首次点击或按键进入全屏时）；API 不存在、调用抛错或 Promise 被拒绝都会被安静忽略。桌面浏览器、本机 kiosk 与 `?kiosk=1` 浏览器 kiosk 不受这套逻辑影响。若手机系统开启了方向锁定，请先解除后再横屏。

### 本机 kiosk

需要 WebKitGTK 6 与 PyGObject：

```bash
PYTHONPATH=src python3 -m edesk.backends.renderer_webkitgtk \
  --url http://127.0.0.1:8080
```

### 浏览器 kiosk

在已有桌面环境中用 Chrome/Edge 的 kiosk 模式访问：

```bash
google-chrome --kiosk --user-data-dir="$HOME/.config/edesk-chrome-kiosk" \
  "http://127.0.0.1:8080/desk/?kiosk=1"
# 或
microsoft-edge --kiosk --user-data-dir="$HOME/.config/edesk-edge-kiosk" \
  "http://127.0.0.1:8080/desk/?kiosk=1"
```

`?kiosk=1` 会跳过自动全屏和 Super+Esc 全屏切换，避免触发浏览器原生全屏退出提示。kiosk 模式下 Esc 不会退出，退出需用 Alt+F4 或结束对应浏览器进程；若修改过端口或使用局域网 HTTPS，请换成实际访问地址。

### systemd

一键安装默认写入 `~/.config/systemd/user/edesk.service` 并启用（无用户 systemd 时退回后台启动器；`--prefix` 时不注册，unit 留在 prefix 下供检查）。`systemd/` 下另提供服务、kiosk、slice 以及 sysusers/tmpfiles 的系统级模板，按目标系统的安装路径与用户调整后启用：

```bash
sudo systemctl enable --now edesk.service
```

## 目录结构

```text
install.sh              一键安装器（Linux / WSL）
src/edesk/              Python 服务
  api/                  HTTP 路由、WebSocket、静态托管、中间件
  backends/             指标、网络、终端、文件、主题、TLS、kiosk 等后端
  auth.py               认证后端与登录守卫
  session.py            会话与 CSRF
  audit.py              审计日志
  config.py             TOML 配置
  __main__.py           serve / tls / theme / sat 命令入口

web/desk/               零构建前端
  index.html            桌面入口
  term.html             独立终端页
  css/                  设计令牌、布局、组件、桌面与终端样式
  js/                   桌面壳、窗口管理、终端、主题等 ES Module
  assets/               壁纸、图标、字体、主题包

scripts/                安装引导、开发服务、TLS 与素材生成、WSL 启动、静态检查
patches/                上游应用的可选补丁（PNANA 换行修复）
systemd/                systemd 单元与系统账号/目录配置
tests/                  Python 单元测试与前端 .mjs 测试
docs/                   现行设计、规格与终端取证文档
DESIGN.md               视觉规范
MOTION.md               动效规范
```

## License

本项目采用 [PolyForm Noncommercial 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0) 许可：允许非商业使用与自由分发；商业使用需另行获得作者授权。全文见 [LICENSE](LICENSE)。
