/* ============================================================================
   edesk v2 · api.js — REST 传输层 + CSRF 令牌的唯一持有者
   真值源：src/edesk/api/routes/*.py（后端逐字清点，2026-09-19）。
   与旧 web/js/api.js 的关系：无。旧文件的 15 条契约里 12 条是幻想端点，
   v2 一律以真实路由为准。

   信封（middleware.py:78-88）：
     成功 → {ok:true, ...payload 展平到顶层}
     失败 → {ok:false, error:"<message>", ...extra}
   例外：未知 /api/v1/* 落到静态兜底，404 是 text/plain "no such endpoint"，
   无 JSON——所有解析必须 try/catch res.json()。
   ========================================================================== */

const API = '/api/v1';
const CSRF_HEADER = 'X-Edesk-CSRF';

/* CSRF 令牌只活在内存：来源是 POST /session/renew 响应体的顶层 key `csrf`
   （2026-12-05 免登录后登录响应不再有这一项），永不进 cookie / URL（红线）。
   页面刷新会丢掉它，但会话 cookie 还在——renew 就是凭 cookie 重取令牌的唯一正门。
   仍然严禁写入 localStorage / sessionStorage。 */
let csrfToken = '';

export class ApiError extends Error {
  /** @param {number} status @param {string} message @param {object} body */
  constructor(status, message, body = {}) {
    super(message || `http ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.body = body;
    this.retryAfterSeconds = Number(body.retry_after_seconds) || 0;
  }
  get unauthorized() { return this.status === 401; }
  get forbidden() { return this.status === 403; }
  get locked() { return this.status === 429; }
  /* 501 = 工具/能力缺失，按设计文档要静默降级、不得当故障渲染（§能力探测）。 */
  get unavailable() { return this.status === 501; }
}

export function setCsrf(token) { csrfToken = typeof token === 'string' ? token : ''; }
export function hasCsrf() { return csrfToken.length > 0; }
export function clearCsrf() { csrfToken = ''; }

/**
 * @param {string} method @param {string} path @param {object} [body]
 * @param {{timeout?: number}} [opts]
 * @returns {Promise<object>} 成功信封（顶层已展平）
 */
export async function request(method, path, body, opts = {}) {
  const mutating = method !== 'GET' && method !== 'HEAD';
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (mutating && csrfToken) headers[CSRF_HEADER] = csrfToken;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), opts.timeout || 15000);
  let res;
  try {
    res = await fetch(API + path, {
      method,
      headers,
      credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
    });
  } catch (err) {
    throw new ApiError(0, err.name === 'AbortError' ? 'timeout' : 'network error');
  } finally {
    clearTimeout(timer);
  }

  let payload = null;
  try { payload = await res.json(); } catch { payload = null; }  // 404 text/plain 走这里

  if (!res.ok) {
    const msg = payload && typeof payload.error === 'string'
      ? payload.error
      : (res.status === 404 ? 'no such endpoint' : `http ${res.status}`);
    throw new ApiError(res.status, msg, payload || {});
  }
  if (payload && payload.ok === false) {
    throw new ApiError(res.status, payload.error || 'failed', payload);
  }
  return payload || {};
}

/* ---- 会话边界 ----------------------------------------------------------- */

/* 2026-12-05 免登录：/login 与 /logout 这两条前端调用随登录屏一起删除。
   后端两条路由还在（tests/test_api.py 盯着它们的语义），只是桌面壳不再需要——
   没有会话时中间件就地铸一条（api/middleware.py::_implicit_session）。 */
export function me() { return request('GET', '/me'); }
export function healthz() { return request('GET', '/healthz'); }

/**
 * 刷新免重登的正门：会话 cookie 仍有效时重取一张新 CSRF 令牌。
 * POST /session/renew → {csrf}。后端只认这条路径能免带头（middleware.py），
 * 旧令牌当场作废。失败＝后端连不上，调用方维持「可读不可写」。
 */
export async function renewCsrf() {
  const body = await request('POST', '/session/renew', {});
  setCsrf(body.csrf);
  return body;
}

/* ---- 身份 / 指标 -------------------------------------------------------- */

/** {system:{hostname, os_pretty_name, memory_total_bytes, ...}}（匿名可读）。 */
export function systemInfo() { return request('GET', '/system/info'); }
/** {metrics, link, guard}（需会话）。 */
export function metrics() { return request('GET', '/metrics'); }

/* ---- 服务（units） ------------------------------------------------------ */

/** {units:[{name, load_state, active_state, sub_state, description}]} */
export function units() { return request('GET', '/units'); }
export function unitAction(name, action) {
  return request('POST', `/units/${encodeURIComponent(name)}/action`, { action });
}

/* ---- 电源（岛菜单 / 登录屏）：action ∈ shutdown|reboot|suspend ----------
   方案 B：免登录、免二次密码。跨站防护交给后端 Origin 校验。            ---- */

export function power(action) {
  return request('POST', '/system/power', { action });
}

/* ---- 日志 / 审计：批二十③（用户裁决 2026-09-30）随设置「日志」分区一起
   撤下，前端传输层不留无人调用的包装；后端 GET /logs /audit 仍在线，
   待用户重新规划日志功能时按新契约重建。 -------------------------------- */

/* ---- WiFi（唯一写能力信号 = /wifi/status.managed）---------------------- */

/** 匿名可读：{link, hotspot_active, hotspot_ssid, guard, managed} */
export function wifiStatus() { return request('GET', '/wifi/status'); }
export function networks(rescan = false) {
  return request('GET', `/wifi/networks${rescan ? '?rescan=1' : ''}`);
}
export function addNetwork({ ssid, password, hidden, priority }) {
  return request('POST', '/wifi/networks', { ssid, password, hidden, priority });
}
export function profiles() { return request('GET', '/wifi/profiles'); }
export function patchProfile(name, data) {
  return request('PATCH', `/wifi/profiles/${encodeURIComponent(name)}`, data);
}
export function deleteProfile(name) {
  return request('DELETE', `/wifi/profiles/${encodeURIComponent(name)}`);
}
export function wifiConnect(ssid) { return request('POST', '/wifi/connect', { ssid }); }
export function wifiDisconnect() { return request('POST', '/wifi/disconnect', {}); }
export function hotspot(on) { return request('POST', '/wifi/hotspot', { action: on ? 'on' : 'off' }); }

/* ---- 蓝牙：批卅Δ 2026-10-04 用户拍板整体下线，前端面（api/分区/岛槽）全撤；
   后端 /bluetooth 端点暂留作诊断。 ---------------------------------------- */

/* ---- 文件面 /fs（批十三；批十六收窄 raw 端点；批二十拆沙箱=全盘，
   路径自磁盘根锚定，'' = 磁盘根，'~' / '~/x' 由后端展开成家目录）---------
   list   → {path, root, home, parent, entries:[{name,type,kind,size,mtime,mode}], truncated, entry_cap}
   search → {query, root, results:[{name,path,type,kind,…}], truncated, result_cap, depth_cap}
   read  → {path, kind, text, size, mtime_ns, truncated}
   write → {path, size, mtime_ns}；409 冲突附 current_mtime_ns
   copy / move → {path, type}；撞名 409、原地 400、落点缺席 404           ---- */

export function fsList(path = '', { hidden = false } = {}) {
  const q = new URLSearchParams({ path });
  if (hidden) q.set('hidden', '1');
  return request('GET', `/fs/list?${q}`);
}
/** 批十八③：全盘名称搜索。→ {query, root, results:[{name,path,type,kind,…}],
 *  truncated, result_cap, depth_cap}；空 q 后端 400。 */
export function fsSearch(q, path = '', { hidden = false } = {}) {
  const p = new URLSearchParams({ q, path });
  if (hidden) p.set('hidden', '1');
  return request('GET', `/fs/search?${p}`);
}
export function fsRead(path) {
  return request('GET', `/fs/read?${new URLSearchParams({ path })}`);
}
/** 批廿二⑥：docx 只回「蒸馏」后的块结构 JSON（标题/段落/列表/表格/白名单
 *  链接/图片占位），原始字节永不出盘——取回红线不松动。 */
export function fsDocx(path) {
  return request('GET', `/fs/docx?${new URLSearchParams({ path })}`);
}
export function fsWrite(path, text, baseMtimeNs) {
  return request('POST', '/fs/write', { path, text, base_mtime_ns: baseMtimeNs ?? null });
}
export function fsMkdir(path, name) { return request('POST', '/fs/mkdir', { path, name }); }
export function fsRename(path, newName) {
  return request('POST', '/fs/rename', { path, new_name: newName });
}
export function fsDelete(path) { return request('POST', '/fs/delete', { path }); }
/** dest 是文件面目录（'' = 磁盘根，'~' = 家目录）；name 缺省沿用源名。 */
export function fsCopy(path, dest, name) {
  return request('POST', '/fs/copy', { path, dest, name: name ?? null });
}
export function fsMove(path, dest, name) {
  return request('POST', '/fs/move', { path, dest, name: name ?? null });
}

/* ---- ELY 观感与设置面 /ely（E 包）------------------------------------------
   真值源：src/edesk/api/routes/ely.py。三条契约——
   themes   → {themes:[{id,name,dark,palette(16),roles(6)}], default,
               selected, chosen, font:{family,size,line_height,ligatures}}
               （12 款全部有值：色核不到的 ely-dark / ely-light 已于 2026-11-21 删掉，
               payload 里不再有 palette:null 与 unresolved 这两个形状）
   settings → {settings:{…逐字段照 src/settings/mod.rs}}
   PUT      → 合并式：请求体只带要改的键；校验不过 422，
               error 就是上游同形那句（line_height is 2.5, outside 1 to 2）。 ---- */

export function elyThemes({ dark = false } = {}) {
  return request('GET', `/ely/themes${dark ? '?dark=1' : ''}`);
}
export function elySettings() { return request('GET', '/ely/settings'); }
export function elyPutSettings(patch) { return request('PUT', '/ely/settings', patch); }

/* ---- SAT 桌面唤起绑定 /desk/sat（2026-11-21）------------------------------
   只有这一条读口：写口是本机命令 `python -m edesk sat Ctrl+Alt+S htop`，
   面板改不了它，所以这里也没有 PUT。真值源 routes/sat.py。 */
export function satBindings() { return request('GET', '/desk/sat'); }

/* ---- 本机可跑的外部程序 /desk/tools（2026-11-29）-------------------------
   服务端按登记名单逐条 which，回报本机 PATH 里实际可用的命令；
   缺程序的条目仍留在桌面，点开时给安装提示而不拉起空壳。
   真值源 routes/tools.py。 */
export function deskTools() { return request('GET', '/desk/tools'); }

/* ---- 会话管理（admin）--------------------------------------------------- */

export function sessions() { return request('GET', '/sessions'); }
export function kickSession(sid) { return request('DELETE', `/sessions/${encodeURIComponent(sid)}`); }

/* ---- 时间 / 网络只读辅助 ------------------------------------------------ */

export function timeStatus() { return request('GET', '/time'); }
export function netInterfaces() { return request('GET', '/net/interfaces'); }
/** 默认路由 + 网口详情（顶栏网络槽与网口面板）：{status:{connected, iface, type, ip,
 *  prefix, gateway, rx_bytes, tx_bytes, speed_mbps, duplex, carrier,
 *  ping_available, router_ping_ms?, internet_ping_ms?}}。ping=false 跳过 1s 探针。 */
export function netStatus({ ping = true } = {}) {
  return request('GET', `/net/status${ping ? '' : '?ping=0'}`);
}

/* 静默降级包装：能力缺失（501）与不可达时返回 null，调用方据此隐藏区块，
   而不是抛错打断页面（设计文档 §能力可探测、缺失即降级）。 */
export async function soft(promise) {
  try { return await promise; } catch (err) {
    if (err instanceof ApiError && (err.unavailable || err.status === 0 || err.status === 404)) return null;
    throw err;
  }
}
