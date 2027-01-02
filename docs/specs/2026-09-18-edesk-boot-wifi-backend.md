# eDesk 后端设计补篇：开机自启 · 内存预算 · WiFi 管理与热点回退

> 日期：2026-09-18 ｜ 状态：设计定稿 + L1 装配层已实现（284 项测试全绿 + 本地冒烟通过）
> 上位文档：`2026-09-12-edesk-design.md`（下称「主规格」）。本篇只新增/修订，不推翻主规格红线。

**TL;DR（一句话版）**：eDesk 后端通过 systemd 开机自启（服务 + 本地屏两个单元，统一关进一个 320 MB 内存上限的资源组）；开机后 120 秒内连不上任何已保存的 WiFi，就自动打开一个名为 `edesk-setup` 的临时热点（手机连上它，用浏览器即可配置网络）；WiFi 支持保存多个网络并按优先级自动切换。

---

## 1. 开机自启动（systemd）

### 1.1 单元清单

| 单元 | 类型 | 触发 | 说明 |
|---|---|---|---|
| `systemd/edesk.service` | 常驻服务 | `WantedBy=multi-user.target` | L1 装配进程（aiohttp 双端口）。`Restart=on-failure`、`RestartSec=3` |
| `systemd/edesk-kiosk.service` | 常驻服务 | `WantedBy=graphical.target` + `Conditions`（见 1.3） | L3 本地屏：labwc + WebKitGTK 加载 `http://127.0.0.1:8080` |
| `systemd/edesk.slice` | 资源组（cgroup 切片，用于统一限额） | 被上面两个单元 `Slice=` 引用 | 内存上限的唯一执法点（见第 2 章） |
| `systemd/tmpfiles-edesk.conf` | tmpfiles.d 片段 | 开机由 systemd-tmpfiles 执行 | 创建 `/run/edesk`（0750）与 `/run/edesk/sessions`（0700），与主规格 §10.2 一致 |
| `systemd/sysusers-edesk.conf` | sysusers.d 片段 | 开机早期 | 幂等创建 `edesk` 系统用户（部署脚本亦创建，双保险） |

部署启用命令（进 `scripts/deploy.sh` 末尾，幂等）：

```bash
systemctl enable --now edesk.service
systemctl enable edesk-kiosk.service   # 无本地屏的机器上条件不满足，静默跳过
```

### 1.2 启动顺序与网络的关系

```
power on
  └─ systemd ── NetworkManager ── edesk.service (L1)
                     │                 │
                     │                 ├─ 120s WiFi 看门狗（第 3.4 节）
                     │                 └─ 8080/8443 监听
                     └─ 自动连接已保存 WiFi（多 profile 按优先级，第 3.3 节）
```

- `edesk.service` 仅声明 `After=NetworkManager.service`，**不**使用 `network-online.target` 依赖：连不上网恰恰是本模块要处理的场景，L1 必须照常启动。
- 单元安全硬化：`ProtectSystem=strict`（系统目录只读）、`PrivateTmp=yes`、`NoNewPrivileges=yes`（禁止提权）、`ReadWritePaths=/var/lib/edesk /var/log/edesk /run/edesk`。
- 提权动作（systemctl 启停单元、netplan、shutdown 等）依旧走主规格 §10.5 的 sudoers 白名单，服务本体不给 root。

### 1.3 Kiosk 单元的条件启动

`edesk-kiosk.service` 带：

```
ConditionPathExists=/dev/dri/card0
ConditionFileIsExecutable=/usr/bin/labwc
```

任一不满足 → 单元不启动（`ConditionFailed`，不算失败不重试），即主规格「无 GTK/WebKitGTK 时 L3 整体跳过、仅走 L4」的落地方式。

---

## 2. 内存预算（总量 ≤ 320 MB）

### 2.1 进程级预算表

目标：eDesk 自身全部常驻进程 RSS（Resident Set Size，常驻物理内存）合计 **≤ 300 MB**，上限 320 MB 由 cgroup 执法。

| 进程 | 常态预算 | 峰值预算 | 控制手段 |
|---|---|---|---|
| L1 `edesk.service`（Python 3.14 + aiohttp） | 70 MB | 90 MB | 见 2.2 |
| L3 labwc 合成器 | 20 MB | 25 MB | 无扩展插件，kiosk 单一窗口 |
| L3 WebKitGTK 渲染进程（面板页面） | 110 MB | 150 MB | 页面零框架零 CDN；默认强制 GPU 合成（真 GPU 板上禁用合成会拖慢键盘回显）；低内存板用 drop-in 设 `WEBKIT_DISABLE_COMPOSITING_MODE=1` 才关闭 |
| L3 WebKitGTK 网络/JS 辅助进程 ×2 | 60 MB | 80 MB | 沙箱子进程，随 renderer 生命周期 |
| WiFi 看门狗 + nmcli 子进程 | 5 MB | 10 MB | 无常驻子进程；nmcli 按需 spawn、用完即回收 |
| **合计** | **≈ 265 MB** | **≈ 355 MB** | 常态达标；峰值靠 2.3 的软/硬线兜底 |

不计入本预算：内核 + 基础系统服务（NetworkManager/journald/dbus 等，约 120–180 MB，属于「设备镜像」成本）——512 MB 档设备上整机约 400–480 MB，留有余量。

### 2.2 L1 进程内的固定开销纪律

以下全部是已有机制的参数化，不新增依赖：

- WebSocket 并发上限 16（主规格定案），每连接缓冲有界；
- 终端 scrollback 上限 2000 行/会话、并发会话 ≤4（`config.py [terminal]`）；
- 审计队列有界 + 专职写线程（`audit.py` 现状），队满丢最旧并计数告警；
- 指标采样即采即发不留历史环形缓冲（历史由前端持有）；
- 关闭 aiohttp access log（写 journald 的审计日志取代），静态文件用 `sendfile`；
- `PYTHONMALLOC=malloc`（用系统分配器，碎片行为更可控）+ 服务启动后 `gc.freeze()`（把导入期对象移出回收扫描范围，降低 GC 峰值）。

### 2.3 cgroup 执法（`edesk.slice`）

```
MemoryHigh=288M        # 软线：超过后内核开始主动回收该组内存（节流，不杀）
MemoryMax=320M         # 硬线：超过即触发组内 OOM kill（只杀 edesk 自己人）
SwapManaged=yes        # 允许算入 swap；设备建议配 zram 256M（内存压缩，见部署清单）
```

OOM 后 `Restart=on-failure` 拉起 L1；journald 中保留 oom 事件，前端面板的「内存」卡片会显示近 5 分钟的占用曲线帮助定位。

### 2.4 与档位的关系

| 档位 | 形态 | 内存策略 |
|---|---|---|
| 512 MB–1 GB | launcherUI | L3 可选（无屏设备完全关掉 L3 → 预算降至 ~85 MB）；建议 `MemoryMax=256M` 覆盖 |
| 1 GB–4 GB | 完整 DE 替代 | 本表按默认值生效 |

覆盖方式：`systemctl edit edesk.slice` 的 drop-in，不改交付文件。

---

## 3. WiFi 管理与 120 s 热点回退

### 3.1 数据面选型：NetworkManager（nmcli），非裸 netplan

| 路径 | 工具 | 范围 |
|---|---|---|
| 有线/静态接口的**读取** | `ip -j` + `netplan get`（主规格 §7.1，不变） | 面板「网络」页展示 |
| WiFi **凭据与连接管理**（多 SSID、优先级、热点） | `nmcli`（NetworkManager ≥1.44） | 本章新增 |
| WiFi 凭据存储 | NM 自己的 `/etc/NetworkManager/system-connections/*.nmconnection`（0600 root） | 不自建第二份密码存储 |

理由：netplan 的 `wifis:` 段做 AP 模式（热点）无原生支持，得自己拼装 hostapd + dnsmasq + 地址分配；NM 一条 `device wifi hotspot` 全搞定，且「多 WiFi 配置管理」正是 NM connection profile（连接配置档）的原生领域。Ubuntu 桌面镜像默认即 NM 后端；server 镜像部署时补装 `network-manager` 一个包。

**红线兼容**：`backends/` 保持纯标准库 —— 全部经 `asyncio.create_subprocess_exec` 调 nmcli，argv 数组 + `--` 分隔符，参数先过白名单校验；SSID 属任意 Unicode，单独立规：拒绝控制字符、UTF-8 编码 ≤31 字节（802.11 上限），校验在 `net_nm.py` 内完成而非依赖 sudoers 通配符。

### 3.2 能力模型（L0 契约不破坏）

主规格 §3.2 约定：L0 五个 ABC 签名冻结，「写配置将来是独立后端」。落地：

- `NmNetBackend(NetBackend)` —— 只读，实现冻结的 `wireless_link()`，直接替换 mock 在网络页的角色；
- `NmWifiConfig` —— **新增**写能力类（不继承任何冻结 ABC）：扫描/连接/记忆网络/优先级/热点，全部 async；
- `WifiBootGuard`（`src/edesk/wifi_boot.py`）—— 120 s 看门狗状态机，探针与热点动作全部注入，可用假时钟完整单测。

### 3.3 多 WiFi（已保存网络）

- 每个连接过的网络 = 一个 NM profile（命名 `edesk-<n>` 或用户自定义）；
- `802-11-wireless.priority`（自动连接优先级，数值大者优先）实现「家里>公司>手机热点」的排序，profile 列表支持上移/下移/删除/改密；
- `autoconnect=yes` + bssid 不锁定：同一优先级下 NM 按信号强度自选；
- 面板操作对应端点（L1 接线时实现，见 3.5）。

### 3.4 开机 120 s 热点回退（状态机）

```
BOOT_WAIT ──(120s 内任一 profile 关联成功且拿到 IPv4)──▶ ONLINE ──▶ (看守停止)
    │
    └─(计时到，仍未关联)─▶ HOTSPOT_UP：开放 AP
                              │   ssid = edesk-setup-<主机名短缀>
                              │   band = 2.4G 优先（兼容手机）
                              │   psk  = 首次随机生成，存 /var/lib/edesk/wifi/ap.psk（0600）
                              │          或部署时 [wifi] ap_password 固定
                              ▼
                          HOTSPOT_SERVE
                              │  手机连 AP → 浏览器打开 https://10.42.0.1:8443
                              │  （NM shared 模式自动下发 DNS/DHCP，10.42.0.0/24）
                              │  在面板里扫描/输入新 WiFi 凭据 → 保存并连接
                              ▼
                      关联成功(station) ──▶ HOTSPOT_OFF（默认自动关闭；
                                              [wifi] ap_keep_alive=true 可保持）
```

要点：

- **计时起点** = L1 进程启动（近似开机），`monotonic` 单调时钟（不受系统时间被 NTP 校正影响），参数 `[wifi] boot_deadline_seconds = 120`，范围 10–600 可调；
- HOTSPOT_SERVE 期间看门狗不退役，持续探测：一旦 station 侧关联成功即执行回退；
- 「已保存列表为空」（全新设备首次开机）→ 不等待 120 s，立即开热点（快速配网路径）；
- 热点开启/关闭写审计事件 `system.wifi.hotspot_up / hotspot_down`；
- 回退期间 8080 仍绑 127.0.0.1（红线不变），管理流量走 8443；部署时证书 SAN 已含 `10.42.0.1` 与主机名（主规格 §10.7 的 mkcert 命令追加该 IP，属部署脚本微调）。

### 3.5 REST 端点（并入 L1 的 /api/v1，契约冻结时以本表为准）

| 方法+路径 | 作用 | 权限 |
|---|---|---|
| `GET /wifi/status` | station 链路 + AP 状态 + 看门狗阶段 | 所有用户 |
| `GET /wifi/networks` | 扫描结果（缓存 ≤10 s，含已保存标记） | 所有用户 |
| `POST /wifi/networks` | `{ssid, password?, hidden?, priority?}` 保存并连接 | admin |
| `GET /wifi/profiles` | 已保存网络列表（不含密码） | 所有用户 |
| `PATCH /wifi/profiles/<name>` | 改优先级/改名/重连 | admin |
| `DELETE /wifi/profiles/<name>` | 忘记网络 | admin |
| `POST /wifi/connect` | `{ssid}` 连接指定已保存网络 | admin |
| `POST /wifi/hotspot` | `{action: on|off}` 手动开/关热点 | admin |

全部写操作：`X-Edesk-CSRF` 必需（红线 4）；密码字段过审计脱敏（红线：永不入审计）。

### 3.6 配置新增（`config.py` `[wifi]` 段，缺省即上述行为）

```toml
[wifi]
enabled = true              # false = 完全关闭看门狗与热点回退
boot_deadline_seconds = 120 # 10–600
ap_ssid = ""                # 空 = edesk-setup-<host短缀>
ap_password = ""            # 空 = 随机生成并持久化（8–63 字符若填写）
ap_band = "bg"              # bg=2.4GHz, na=5GHz
ap_auto_off = true          # station 连上后自动关热点
ap_keep_alive = false       # true = 永不自动关（调试用）
```

---

## 4. L1 进程内部架构（装配与启动时序）

### 4.1 `api/` 包拆分（L1 落点，已按此实现并与代码对齐）

```
src/edesk/api/
  __init__.py        # 重导出 PanelState / create_app / run_server / supervised
  app.py             # PanelState 共享状态 + create_app(config, backends) + supervised 任务监管
                     #   + 1 Hz 指标采样循环 + WifiBootGuard 接线（set_notify → /ws 推送）
  listeners.py       # 双端口：8080/127.0.0.1（L3） + 8443/0.0.0.0（L4, TLS）
                     #   注意：TCPSite 第一参是 runner 不是 app（aiohttp 3.14 机制层事实）
  middleware.py      # error/security 中间件 + state_of/ok/fail 信封 + json_body/need_str 共享解析
  routes/
    __init__.py      # setup_routes：逐个 register(app)
    auth.py          # POST login / POST logout / GET me / GET healthz
    system.py        # GET system/info、metrics、units、time、sessions + 电源 POST system/power
    net.py           # 功能 4（接口/netplan 只读 + try；rollback 见勘误⑦）
    firewall.py      # 功能 5（ufw 状态/规则）
    logs.py          # 功能 3（journalctl）+ 9（audit 文件 tail）
    wifi.py          # 本篇 §3.5 端点族
  ws.py              # /ws 帧协议 + 每连接 HeartbeatMonitor + 1 Hz sweeper
  static.py          # web/ 托管 + CSP 头逐字符采用主规格 §9.4
```

与早期草案的差异（实现勘误，均为机制层事实而非设计变更）：

1. **PAM/锁定不在 `api/` 内**。原草案 `api/auth_pam.py` 实际落在顶层 `src/edesk/auth.py`——它必须保持纯标准库（红线①「aiohttp 仅出现在 api/」的镜像要求），且被 `__main__.py` 在无 HTTP 场景下直接装配；
2. **static.py 不走 `add_static`**。aiohttp 3.14.3 的 `add_static()` 无 `index`/`content_types` 关键字参数（3.13+ 收紧），故用自定义 `/{tail:.*}` 处理器：显式后缀 MIME 表（含 `.mjs → text/javascript`）+ 显式目录穿越守卫（`relative_to(root)`），行为反而更可审计；
3. **`json_body`/`need_str` 归 `middleware.py`**。若放 `routes/__init__.py` 会造成「子路由 import 父包、父包 import 子路由」的循环导入；
4. **公开匿名读恰好两个**：`GET /api/v1/system/info` 与 `GET /api/v1/wifi/status`（§6.6 定案），加上无信息的 `healthz` 与登录端点本身；`metrics` 维持登录后可读，不进 PUBLIC_PATHS；
5. **ws.py 的收尾必须同步**。aiohttp 会在连接拆除时取消 handler 任务，若 `finally` 里先 `await`（如 gather sweeper）则 CancelledError 立即再抛、注册表 pop 永远执行不到——实现为「先同步 pop + `on_disconnect()`，再 cancel sweeper，不 await」；接收循环用 `while not ws.closed: await ws.receive()`，不用 `async for`（后者等待对端 close 帧回显，会挂死）；
6. **guard 回调晚绑定**。`WifiBootGuard` 构造时 notify 尚未存在（app 装配顺序使然），故机制层补了唯一公开口 `set_notify()`，L1 在 `_guard_run` 前注入 async notify（→ 审计 `system.wifi.boot_guard_phase` + `/ws` 推送）；
7. **两项诚实降级**：`POST /net/rollback` v1 返回 501 + 手工流程说明（自动回滚需要跨请求 netplan 状态暂存，超出本单元预算）；`PATCH /wifi/profiles/<name>` 的改名分支同样推迟 v1.x（改 profile 名牵动 NM 内的路径与自动连接语义）。

### 4.2 启动时序（`systemctl start edesk` 后）

```
t0  load_config()            缺文件=全默认，永不因配置缺失退出
t1  audit sink 启动          fail-closed 前提，先于一切可审计动作
t2  backends 工厂探测         metrics/control/net：真实优先、缺失回退 mock
    ├─ NmNetBackend.wireless_link() 首次探测 → nmcli 不存在则整进程内降级
    └─ capabilities() 汇总 → 决定路由注册面（缺失功能 404 而非 500）
t3  session store（tmpfs+sqlite）+ 登录锁定表迁移
t4  监听 8080；tls.enabled 且证书有效才监听 8443
    └─ 证书缺失/过期：HTTPS 不启动 + 审计 panel.cert_expired（主规格 T7 定案）
t5  WifiBootGuard 挂载为后台任务（§3.4；[wifi].enabled=false 则跳过）
t6  renderer.enabled=auto → 探测 WebKitGTK → 条件满足才拉起 L3 子进程
t7  审计 panel.startup；此后指标采样循环 1 Hz
```

失败语义：t1/t3 抛错 = 进程退出（交给 systemd `Restart=on-failure`）；t4–t6 任一步失败 = 降级继续跑（面板必须可达，否则热点回退失去操作入口）。

### 4.3 后台任务监管

L1 内的长驻任务（guard、采样循环、WS 广播）各自包一层 `supervised(task_name, coroutine)`：异常退出 → 指数退避重启（1s/2s/4s…封顶 60s）+ 计数审计；连续 5 次同一秒崩 → 进程自杀，让 systemd 接管（避免半死状态）。看门狗与采样循环**不允许**静默死亡。

## 5. nmcli 调用纪律（单飞锁 + 读缓存）

nmcli 是 spawn 子进程（约 3 ms CPU + 进程表项），面板 1 Hz 轮询 + 16 个 WS 客户端并发读会形成子进程风暴。规则：

| 调用 | 策略 | 理由 |
|---|---|---|
| `wireless_link()`（链路读） | 结果缓存 1.0 s；`asyncio.Lock` 单飞（并发读只有一个真正 spawn） | 采样节拍下最多 1 进程/秒 |
| `scan()` | 缓存 10 s；`rescan=True` 受最小间隔 5 s 节流（更早的请求返回缓存） | 全信道扫描耗时 2–4 s，禁止被轮询触发 |
| `list_profiles()` | 缓存 3 s，写操作成功后立即失效 | 写后读必须见新值 |
| 全部写操作（connect/remember/forget/priority/hotspot_*） | 串行队列（同一把 `asyncio.Lock`），失败不自动重试 | 并发改 NM 配置是竞态源；重试由用户/看门狗显式驱动 |

实现位置：缓存与锁放在 `NmWifiConfig`/`NmNetBackend` 的共享 mixin（后续小版本），L1 无需知情；单测注入 FakeNmcli 计 spawn 次数验证上表（§9）。

## 6. WiFi 子系统细化

### 6.1 AP 凭据生命周期（已实现：`net_nm.derive_ap_ssid / load_or_create_ap_password`）

```
[wifi].ap_password 非空 ──▶ 直接使用（固定运营口令）
        │空
        ▼
/var/lib/edesk/wifi/ap.psk 存在且 8–63 字符 ──▶ 复用（重启不换密码）
        │不存在/损坏
        ▼
secrets 随机 16 字符 → 原子写 0600 → 使用
```

- AP SSID = `ap_ssid` 配置值，空则 `derive_ap_ssid(hostname)`（如 `edesk-setup-desk`），确定性、无碰撞；
- AP 口令**永不出现在** REST 响应与审计日志（脱敏红线）；运维读取途径 = shell 里 `cat` 该文件（0600，eDesk 属主）；
- 口令轮换：删除 `ap.psk` + 重启服务，即生成新口令（v1 不做面板内轮换 UI）。

### 6.2 单射频 station+AP 并发

多数板载 WiFi 芯片只有一条射频，热点与客户端模式共享：

- NM 会自动把 AP 与 station 排到同一信道的组合或降吞吐，**功能正确、性能下降**——可接受，因为热点是配网临时态；
- 热点激活期间 NM 对已存 profile 的 autoconnect 持续在后台尝试（这正是 guard 在 HOTSPOT_SERVE 轮询能看到连接成功的原因）；
- `ap_band=na`（5 GHz）仅当芯片支持 5G AP 模式，`hotspot_up` 失败且错误含 `not supported` 时 L1 自动以 `bg` 重试一次并告警日志（唯一的受控自动重试例外，写入 §5 表格备注）。

### 6.3 热点服务面（DHCP/DNS/证书）

- NM `shared` 模式内建 dnsmasq：AP 侧网段默认 `10.42.0.0/24`，网关 `10.42.0.1` = 面板地址；
- 手机体验：连接后 Android/iOS 弹「无互联网」提示——v1 **不做 captive portal**（需额外 DNS 劫持 + 证书信任，超出预算），面板横幅用文案直引导 `https://10.42.0.1:8443`；
- 证书：mkcert 命令（主规格 §10.7）SAN 追加 `10.42.0.1`；本地 CA 证书随部署包提供 `ca.pem` 下载链接（配网页脚注），不强制手机信任则走「高级→继续访问」路径，文档如实说明。

### 6.4 失效与边界矩阵

| 场景 | 行为 | 状态呈现（`GET /wifi/status`） |
|---|---|---|
| nmcli 不存在（纯有线设备） | guard 探针恒失败 → 到点开热点也失败（`hotspot_up` NmError）→ phase=failed，不再重试 | `phase: failed, last_error` 原文 |
| RF-kill 硬关闭 | 链路读 `connected=False` → 热点同样失败 → 同上；配网页提示「请先解除飞行模式」 | 同上 + 建议文案键 |
| deadline 到 + 开热点成功 + 无人连接 | AP 持续服务；`[wifi] ap_idle_minutes`（默认 0=永不关，v1 保守）留作扩展位 | `hotspot_active: true, clients: N`（v1.x 读 `device wifi hotspot` clients） |
| 配网连接密码错误 | `connect()` 返回后 guard 探针仍 False，继续 serve；profile 已保存待 NM 后台重试 | `phase: hotspot_serve` + 面板显示「连接失败，请检查密码」 |
| 配网期间用户忘点「忘记网络」把唯一 profile 删了 | 等价 fresh device：下次断网立即进热点（no-saved-networks 路径） | — |
| 看门狗运行中收到停机 | `stop()` 使 serve 循环退出，**已开的热点保持原样**（systemd 关 NM 连带下线），不留悬挂任务 | — |
| 系统时钟被 NTP 前跳 | guard 全程 `time.monotonic`，deadline 不受影响（单测覆盖） | — |

### 6.5 ONLINE 之后的巡检（热点不止服务于「开机那一次」）

guard 到达 `online` 后不退役，转入 **WATCH 巡检**（60 s 间隔读链路）：

```
WATCH ──连续 30 s 断链（2 次失败）──▶ 重新 BOOT_WAIT（deadline 缩短为 60 s：
                                        期间 NM 已在本能重连，只等它一把）
      └─恢复───────────────────────▶ 继续 WATCH
```

- 意义：用户把设备从家里拔下来带到无保存网络的环境，**无需重启**也能等到热点兜底；
- 实现：`WifiBootGuard.run()` 尾部追加可选 `watch=True` 循环（下一小版本，接口不变，假时钟可测）；
- 防振荡：热点开→关→开 的最小间隔 10 分钟（`ap_min_duty_gap`，写死常量即可，v1 不设配置）。

### 6.6 配网模式安全模型

| 面 | 决策 |
|---|---|
| 匿名读 | **不允许**：`/wifi/status`、`/api/v1/system/info` 之外的全部端点维持 PAM 登录前提；「登录前即可扫描 WiFi」的唯一例外走专用免认证子集（仅 `GET /wifi/networks` 缓存视图 + `POST /wifi/connect-lite`，见下）——**v1 先不做免认证子集**，坚持登录，设备镜像必须有 operator 系统用户（部署清单注记），避免未认证者注入恶意 profile |
| 免认证子集重议条件 | 真实用户反馈「新设备拿到系统密码前配不了网」成为阻塞时 |
| AP 自身 | WPA2-PSK（NM hotspot 默认）+ PMF；不开放 WEP/open |
| 8080 | 保持 loopback-only 红线不变，AP 网段唯一入口是 8443 |
| 审计 | `system.wifi.profile_add / profile_delete / hotspot_up / hotspot_down / boot_guard_phase`（phase 仅记变化沿，防刷屏） |

## 7. 电源操作与「休眠」语义（前端岛菜单的后端侧）

| 菜单项 | `POWER_ACTIONS` | 实现 | sudoers 追加 | 失败降级 |
|---|---|---|---|---|
| 关机 | `shutdown` | `sudo -n shutdown -h now`（已列主规格 §10.5） | 无 | 403→面板提示权限 |
| 重启 | `reboot` | `sudo -n reboot`（已列） | 无 | 同上 |
| 休眠 | `suspend` | `sudo -n systemctl suspend`（**新增白名单行**） | `edesk ALL=(root) NOPASSWD: /usr/bin/systemctl suspend` | 无 swap 镜像时 `suspend-then-hibernate` 自动退化为 suspend，语义如实：唤醒即恢复，不做磁盘休眠承诺 |

- **确认与门控**（2026-09-24 方案 B 修订，见主规格 §12.2）：三项免密——前端只弹 `askConfirm` 是/否；后端 `middleware._power_gate` 校 Origin/Referer（不匹配 403），有会话则归属会话；随后审计 `system.power.*` 写入成功→**才**执行（fail-closed，审计先于执行不变）；
- 审计先于执行 + `flush(wait=2.0)`：电源动作会带走 syslog 管道，audit 文件必须落盘后再 systemctl；
- 执行成功后 L1 主动 `shutdown` 自身 WS 广播（前端岛播放「Goodbye」终帧，见前端规划文档 §2.3），避免客户端看到断连错误。

## 8. 日志、看门狗与自愈

| 机制 | 值 | 说明 |
|---|---|---|
| journald 标识 | `SYSLOG_IDENTIFIER=edesk`（unit 内 `LogExtraFields`） | 检索 `journalctl -t edesk` |
| systemd watchdog | v1 暂不启用 `WatchdogSec`，保留注释位 | 启用需 sd_notify 接线（纯标准库可用 socket 手写，P3 评估） |
| 采样循环卡死 | 监督任务（§4.3）心跳文件 `/run/edesk/heartbeat`（mtime） | 前端「服务器忙」横幅的判据之一 |
| OOM 自愈 | slice 内 OOM kill → `Restart=on-failure` 拉起 → guard 因状态在内存、随进程自然重启回 BOOT_WAIT | 不做跨进程状态持久化（简单且正确） |

## 9. 测试策略补充（本篇新增部分）

| 专项 | 方法 | 归属 |
|---|---|---|
| guard 全状态机 | 假时钟 + 脚本化探针（已交付 21 项） | `tests/test_wifi_boot.py` |
| nmcli argv 安全 | FakeNmcli 记录 argv 逐条断言（已交付 17 项） | `tests/test_net_nm.py` |
| AP 凭据持久化 | tmpfs 目录 + 竞态/损坏文件替换（已交付 3 项） | 同上 |
| 缓存与单飞（§5） | Fake runner 计并发：1 Hz×16 客户端 → spawn ≤1/s | 随 §5 实现提交 |
| L1 路由契约 | `aiohttp.test_utils` + mock 后端（主规格 T15） | ✅ `tests/test_api.py` 12 项：公共读/锁定/CSRF 三防/授权/501 降级/电源 fail-closed/WS 心跳生命周期 |

**Windows 基线注记**：`load_or_create_ap_password` 的 0600 断言在 NTFS 上跳过（`os.name` 判断），与主规格已知平台差异同列。

## 10. 交付物 ↔ 代码对照（本篇全量）

| 交付 | 路径 | 状态 |
|---|---|---|
| 5 份 systemd 部署物 | `systemd/*.service` `*.slice` `*tmpfiles*.conf` `*sysusers*.conf` | ✅ |
| 只读 WiFi 后端 + 写能力后端 + AP 凭据工具 | `src/edesk/backends/net_nm.py` | ✅（纯标准库） |
| 120 s 看门狗状态机 | `src/edesk/wifi_boot.py`（+ 公开 `set_notify()` 晚绑定口，§4.1 勘误⑥） | ✅（假时钟可测） |
| `[wifi]` 配置段 | `src/edesk/config.py` + `tests/test_config.py::TestWifiSection` | ✅ |
| 认证层（PAM ctypes + mock + 登录锁定） | `src/edesk/auth.py` + `tests/test_auth.py`（9 项） | ✅ |
| 操作底座（systemd/ufw/journal/netplan… argv 纪律） | `src/edesk/backends/ops_linux.py` + `tests/test_ops_linux.py`（24 项） | ✅ |
| L1 `api/` 装配（§4.1 结构、REST/WS/中间件/静态、`__main__.py serve`） | `src/edesk/api/**`、`src/edesk/__main__.py` | ✅（本地冒烟：真实端口 login→CSRF 写→501 降级→logout→锁定 429，WS hello/beat/alive） |
| L1 集成测试 | `tests/test_api.py`（12 项） | ✅ 全量 284 项绿（Windows 上仅 3 项 POSIX 用例按 `os.name` 跳过，`session.py`/`audit.py` 的 fcntl 已做导入降级） |
| §5 缓存/单飞 mixin、§6.5 WATCH 巡检 | `net_nm.py` / `wifi_boot.py` 扩展位 | 🔜 下一小版本（接口已定，不破坏契约） |
| sudoers 追加 `systemctl suspend` 行 | `docs` §7 + 待并入 `scripts/deploy.sh`（T12） | 🔜 |
| netplan 自动回滚、profile 改名 | §4.1 勘误⑦ | 🔜 v1.x（当前 501/明确文案） |
