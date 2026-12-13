/* ============================================================================
   edesk v2 · network.js — WiFi「连接中心」（2026-09-26 批十一三段式）。

   用户批复的连接中心三段式：
   A 当前连接卡 —— 大字 SSID + 字符信号条 + IP/频段/通道/认证明细 +
     断开/热点动作（写动作门控 managed && 会话；非 admin 走 ◇ 只读配方）；
   B 可用网络 —— 扫描列表，已保存/新网络分组，新网络行内展开口令框，
     连接反馈活在该行（按钮文案 = 真状态机，绝不演「已连接」）；
   C 已保存网络 —— 折叠列表：优先级升降 / 连接 / 忘记，热点 AP 小节。
   数据只走真端点：/wifi/status（匿名）、/wifi/networks、/wifi/profiles、
   /net/interfaces；探不到（501/managed=false）该段诚实降级或整块不挂载。
   红线：零 innerHTML；外观全在 components.css，JS 零内联样式。
   -------------------------------------------------------------------------- */

import * as api from './api.js';
import * as conn from './conn.js';
import { h, stepped, SYM } from './dom.js';
import { icon } from './icons.js';

const GUARD_LABEL = {
  starting: '启动中',
  boot_wait: '等待上线',
  hotspot_up: '热点拉起',
  hotspot_serve: '热点配网中',
  hotspot_off: '热点已关',
  online: '在线',
  failed: '看门狗失败',
  disabled: '看门狗未启用',
};

/** MHz → 802.11 信道号（频道的另一种记法，纯换算不是新数据）。 */
function wifiChannel(freqMhz) {
  if (typeof freqMhz !== 'number') return null;
  if (freqMhz >= 2400 && freqMhz <= 2484) return freqMhz === 2484 ? 14 : Math.round((freqMhz - 2407) / 5);
  if (freqMhz >= 4900 && freqMhz < 5925) return Math.round((freqMhz - 5000) / 5);
  if (freqMhz >= 5925 && freqMhz <= 7200) return Math.round((freqMhz - 5955) / 5) + 1;
  return null;
}

function wifiBand(freqMhz) {
  if (typeof freqMhz !== 'number') return null;
  if (freqMhz < 3000) return '2.4 GHz';
  if (freqMhz < 5925) return '5 GHz';
  return '6 GHz';
}

function rssiQ(r) {
  return typeof r === 'number' ? Math.max(0, Math.min(100, ((r + 95) / 55) * 100)) : null;
}

export function createNetwork(main, ctx) {
  /* 屏上反馈退场（2026-12-05 用户「右上角通知系统的残留一定要干掉」）：这里原来
     有一对 showNotice/hideNotice 把每步结果甩成右上角横幅，现整族撤除。判据改成
     一条：成没成，看 A 卡那两次真状态回读（settle），不看飘出来的一句话。 */

  /* ---- A 当前连接卡 ------------------------------------------------------- */
  const connSsid = h('div.wifi-conn__ssid', {}, '—');
  const connSignal = h('div.wifi-conn__signal');
  const connMeta = h('dl.wifi-conn__meta');
  const guardLine = h('p.wifi-conn__guard.muted');
  const disconnectBtn = h('button.btn.btn--sm.btn--danger', { type: 'button' },
    icon('wifi-off') || '', h('span', {}, '断开'));
  const hotspotBtn = h('button.btn.btn--sm', { type: 'button' },
    icon('wifi') || '', h('span', {}, '热点'));
  const connActions = h('div.wifi-conn__actions');
  const card = h('section.wifi-conn', { attrs: { 'aria-label': '当前连接' } },
    h('h3.label-en', {}, 'LINK 当前连接'),
    connSsid, connSignal, connMeta, guardLine, connActions);

  /* ---- B 可用网络 --------------------------------------------------------- */
  const scanBtn = h('button.btn.btn--sm', { type: 'button' },
    icon('refresh-cw') || '', h('span', {}, '重新扫描'));
  const scanHead = h('div.wifi-scan__head', {}, h('h3.label-en', {}, 'AVAILABLE 可用网络'), scanBtn);
  const scanList = h('div.wifi-scan__list');
  const sectionScan = h('section.wifi-scan', { hidden: true },
    scanHead, scanList);

  /* ---- C 已保存网络 + 热点小节 -------------------------------------------- */
  const profilesToggle = h('button.btn.btn--sm.wifi-saved__toggle', {
    type: 'button', attrs: { 'aria-expanded': 'false' },
  }, icon('chevron-right') || '', h('span', {}, '已保存网络'));
  const profileList = h('div.wifi-saved__list', { hidden: true });
  const sectionSaved = h('section.wifi-saved', { hidden: true },
    profilesToggle, profileList);

  main.replaceChildren(card, sectionScan, sectionSaved);

  let lastStatus = null;       // {link, guard, hotspot_active, hotspot_ssid, managed}
  let ifaceData = null;        // /net/interfaces 缓存（IP 明细）
  let connecting = null;       // 正在等待落定的目标 SSID

  /* ---- A 卡渲染 ------------------------------------------------------------ */

  function findIpv4(ifaceName) {
    const ifs = (ifaceData && (ifaceData.interfaces || ifaceData.items)) || [];
    const hit = ifaceName
      ? ifs.find((i) => (i.name || '') === ifaceName)
      : ifs.find((i) => i.ipv4 && /wlan|wi|awl/i.test(i.name || ''));
    return (hit && hit.ipv4) || null;
  }

  function metaPair(label, value) {
    if (value === null || value === undefined || value === '') return;
    connMeta.append(h('dt.label-en', {}, label), h('dd', {}, String(value)));
  }

  function renderCard() {
    const st = lastStatus;
    const link = st && st.link;
    connMeta.replaceChildren();
    connActions.replaceChildren();
    if (link && link.connected) {
      connSsid.textContent = link.ssid || '（隐藏网络）';
      const q = link.quality_percent ?? rssiQ(link.rssi_dbm);
      const bar = typeof q === 'number' ? stepped(q) : '';
      const dBm = typeof link.rssi_dbm === 'number' ? `${link.rssi_dbm} dBm` : null;
      const pct = typeof q === 'number' ? `${Math.round(q)}%` : null;
      connSignal.replaceChildren(
        h('span.wifi-conn__bars', { dataset: { state: 'true' } }, bar),
        h('span.wifi-conn__q', {}, [pct, dBm].filter(Boolean).join(' · ')),
      );
      metaPair('IP 地址', findIpv4(link.interface_name));
      metaPair('频段', wifiBand(link.frequency_mhz));
      const ch = wifiChannel(link.frequency_mhz);
      metaPair('信道', ch === null ? null
        : (link.frequency_mhz ? `${ch} · ${link.frequency_mhz.toFixed ? link.frequency_mhz.toFixed(0) : link.frequency_mhz} MHz` : String(ch)));
      metaPair('认证', link.security);
      metaPair('接口', link.interface_name);
    } else {
      connSsid.textContent = '未连接';
      const apMode = st && (st.hotspot_active
        || (st.guard && (st.guard.phase === 'hotspot_up' || st.guard.phase === 'hotspot_serve')));
      connSignal.replaceChildren(
        h('span.wifi-conn__bars', { dataset: { state: 'false' } }, apMode ? 'AP' : '○'),
        h('span.wifi-conn__q', {}, apMode ? '热点配网模式进行中' : 'Wi-Fi 未连接'),
      );
      if (st && st.link && st.link.interface_name) metaPair('接口', st.link.interface_name);
    }
    const guard = st && st.guard;
    if (guard && guard.phase && guard.phase !== 'disabled') {
      const extra = typeof guard.deadline_remaining_seconds === 'number'
        ? ` · 剩余 ${Math.round(guard.deadline_remaining_seconds)}s` : '';
      guardLine.textContent = `看门狗：${GUARD_LABEL[guard.phase] || guard.phase}${extra}`;
    } else {
      guardLine.textContent = '';
    }
    renderActions();
  }

  /* ---- 写动作门控：managed && 会话才挂载；非 admin 只读配方 ---------------- */

  function readonlyBtn(label) {
    return h('button.btn.btn--sm.btn--readonly', {
      type: 'button', 'aria-disabled': 'true',
      dataset: { tip: '只读账户：仅管理员可操作网络' },
    }, `${SYM.readonly} ${label}`);
  }

  function renderActions() {
    const st = lastStatus;
    const canMount = Boolean(st && st.managed) && ctx.hasSession();
    if (!canMount) return;                       // 探不到 = 动作整块缺席（诚实降级）
    if (!ctx.isAdmin()) {
      connActions.append(readonlyBtn('断开'), readonlyBtn(st.hotspot_active ? '关闭热点' : '开启热点'));
      return;
    }
    hotspotBtn.lastElementChild.textContent = st.hotspot_active ? '关闭热点' : '开启热点';
    disconnectBtn.disabled = !(st.link && st.link.connected);
    connActions.append(disconnectBtn, hotspotBtn);
  }

  disconnectBtn.addEventListener('click', async () => {
    disconnectBtn.disabled = true;
    disconnectBtn.lastElementChild.textContent = '断开中…';
    try {
      await api.wifiDisconnect();
      await settle(true);
    } catch { /* 失败不飘横幅：settle 之后面板自己把真状态画出来 */ } finally {
      disconnectBtn.lastElementChild.textContent = '断开';
      disconnectBtn.disabled = false;
    }
  });

  hotspotBtn.addEventListener('click', async () => {
    hotspotBtn.disabled = true;
    try {
      await api.hotspot(!(lastStatus && lastStatus.hotspot_active));
      await settle(true);
      scan();
    } catch { /* 同上：开/关热点成没成，看面板，不看横幅 */ } finally {
      hotspotBtn.disabled = false;
    }
  });

  /* ---- B 扫描列表 ---------------------------------------------------------- */

  scanBtn.addEventListener('click', () => scan());

  function signalCell(n) {
    const q = typeof n.signal_percent === 'number' ? n.signal_percent : 0;
    return h('span.wifi-net__signal', {},
      h('span.wifi-conn__bars', { dataset: { state: 'true' } }, stepped(q)),
      h('span.wifi-net__q', {}, `${Math.round(q)}%`));
  }

  /** 行内连接反馈：按钮即状态机，成功判据只认真状态回读。 */
  function connectFeedback(btn, ssid) {
    btn.disabled = true;
    btn.textContent = '连接中…';
    connecting = ssid;
    settle(false);
  }

  /** 连接落点复位：按钮回到可点，行内不留横幅（右上角浮层 2026-12-05 按用户下令撤除，
   *  成没成看 A 卡的真实回读，不看 okOrText 那一句文案）。 */
  function resolveFeedback(btn) {
    connecting = null;
    btn.disabled = false;
    btn.textContent = '连接';
  }

  async function settle(expectConnected) {
    // 真状态回读：1.2s / 3.2s 两轮，直到 link 说法与期望一致
    for (const wait of [1200, 3200]) {
      await new Promise((r) => setTimeout(r, wait));
      const s = await api.soft(api.wifiStatus());
      if (s) lastStatus = Object.assign({}, lastStatus || {}, s);
      renderCard();
      const now = Boolean(lastStatus && lastStatus.link && lastStatus.link.connected);
      if (expectConnected === false && !now) { refreshLists(); return true; }
      if (expectConnected === true && now) { refreshLists(); return true; }
    }
    return false;
  }

  function networkRow(n) {
    const row = h('div.wifi-net', { dataset: { ssid: n.ssid, saved: String(Boolean(n.saved)) } });
    const nameCell = h('span.wifi-net__name', { title: n.ssid },
      n.ssid, n.hidden ? h('span.wifi-net__hidden', {}, '（隐藏）') : null);
    const actionCell = h('span.wifi-net__action');
    row.append(nameCell, signalCell(n), actionCell);

    const security = n.security && n.security !== '--' ? n.security : null;
    if (security) row.appendChild(h('span.wifi-net__sec.muted', {}, security));

    if (n.in_use) {
      actionCell.appendChild(h('button.btn.btn--sm', { type: 'button', disabled: true }, '当前'));
      return row;
    }
    if (!canWriteNets()) {
      actionCell.appendChild(ctx.hasSession()
        ? readonlyBtn('连接')
        : h('span.wifi-net__ro.muted', {}, '登录后连接'));
      return row;
    }

    const btn = h('button.btn.btn--sm', { type: 'button' }, '连接');
    actionCell.appendChild(btn);

    // 新网络：行内展开口令框（不再把用户支去页尾的表单）
    let passRow = null;
    const ensurePassRow = () => {
      if (passRow) return passRow;
      const pass = h('input.input', { type: 'password', autocomplete: 'new-password', maxlength: '128',
        placeholder: '网络口令（开放网络留空）' });
      pass.setAttribute('aria-label', `${n.ssid} 口令`);
      const go = h('button.btn.btn--sm', { type: 'button' }, '保存并连接');
      const cancel = h('button.btn.btn--sm', { type: 'button' }, '取消');
      passRow = h('div.wifi-net__open', pass, go, cancel);
      row.appendChild(passRow);
      go.addEventListener('click', async () => {
        go.disabled = true;
        try {
          await api.addNetwork({ ssid: n.ssid, password: pass.value || undefined });
          row.removeChild(passRow); passRow = null;
          connectFeedback(btn, n.ssid);
          await settle(true);
          resolveFeedback(btn);
        } catch {
          go.disabled = false;
        }
      });
      cancel.addEventListener('click', () => { row.removeChild(passRow); passRow = null; btn.disabled = false; });
      return passRow;
    };

    btn.addEventListener('click', async () => {
      if (!n.saved) {
        const opened = ensurePassRow();
        const input = opened.firstElementChild;
        input.focus();
        btn.textContent = '输入口令';
        btn.disabled = false;
        return;
      }
      try {
        await api.wifiConnect(n.ssid);
      } catch { return; }
      connectFeedback(btn, n.ssid);
      const landed = await settle(true);
      if (!landed) {
        const s = await api.soft(api.wifiStatus());
        const now = s && s.link && s.link.connected && s.link.ssid === n.ssid;
        if (now) renderCard();
      }
      resolveFeedback(btn);
    });
    return row;
  }

  function canWriteNets() {
    return Boolean(lastStatus && lastStatus.managed) && ctx.hasSession() && ctx.isAdmin();
  }

  async function scan() {
    if (!(lastStatus && lastStatus.managed)) {
      sectionScan.hidden = true;
      return;
    }
    sectionScan.hidden = false;
    scanList.replaceChildren(h('p.empty-state', {}, '扫描中…'));
    const data = await api.soft(api.networks(true));
    if (connecting) return;                      // 连接在飞：别把用户正在看的行抽走
    scanList.replaceChildren();
    const nets = (data && data.networks) || [];
    if (!nets.length) {
      scanList.appendChild(h('p.empty-state', {}, (data === null ? '扫描能力不可用' : '未发现网络')));
      return;
    }
    const savedNets = nets.filter((n) => n.saved || n.in_use);
    const freshNets = nets.filter((n) => !n.saved && !n.in_use);
    const group = (label, rows) => {
      if (!rows.length) return;
      scanList.appendChild(h('h4.wifi-scan__group.label-en', {}, label));
      for (const n of rows) scanList.appendChild(networkRow(n));
    };
    group('已保存', savedNets);
    group('新网络', freshNets);
  }

  /* ---- C 已保存网络 -------------------------------------------------------- */

  profilesToggle.addEventListener('click', () => {
    const open = profileList.hidden;
    profileList.hidden = !open;
    profilesToggle.setAttribute('aria-expanded', String(open));
    profilesToggle.classList.toggle('is-open', open);
    if (open && !profileList.childElementCount) loadProfiles();
  });

  async function loadProfiles() {
    const data = await api.soft(api.profiles());
    if (connecting) return;
    profileList.replaceChildren();
    const ps = (data && data.profiles) || [];
    if (data === null) { profileList.appendChild(h('p.empty-state', {}, '读取能力不可用')); return; }
    if (!ps.length) { profileList.appendChild(h('p.empty-state', {}, '无保存网络')); return; }
    for (const p of ps) {
      const isCur = Boolean(lastStatus && lastStatus.link && lastStatus.link.connected
        && lastStatus.link.ssid === p.ssid);
      const row = h('div.wifi-net', { dataset: { ssid: p.ssid, saved: 'true' } },
        h('span.wifi-net__name', { title: p.ssid }, p.ssid),
        h('span.wifi-net__prio', {}, `P${p.priority ?? 0}`));
      const actionCell = h('span.wifi-net__action');
      row.appendChild(actionCell);
      if (!canWriteNets()) {
        actionCell.appendChild(ctx.hasSession()
          ? readonlyBtn('管理') : h('span.wifi-net__ro.muted', {}, '登录后管理'));
        profileList.appendChild(row);
        continue;
      }
      const bump = async (delta) => {
        const next = Math.max(0, Math.min(255, (p.priority ?? 0) + delta));
        try { await api.patchProfile(p.name, { priority: next }); loadProfiles(); } catch { /* 没改成就不动，loadProfiles 那一路自己会回真值 */ }
      };
      const upBtn = h('button.btn.btn--sm', { type: 'button', dataset: { tip: '优先级 +10（越大越先连）' } }, icon('chevron-up') || '▲');
      const downBtn = h('button.btn.btn--sm', { type: 'button', dataset: { tip: '优先级 -10' } }, icon('chevron-down') || '▼');
      upBtn.addEventListener('click', () => bump(10));
      downBtn.addEventListener('click', () => bump(-10));
      const connBtn = h('button.btn.btn--sm', { type: 'button', disabled: isCur }, isCur ? '当前' : '连接');
      connBtn.addEventListener('click', async () => {
        try { await api.patchProfile(p.name, { connect: true }); } catch { return; }
        connectFeedback(connBtn, p.ssid);
        await settle(true);
        resolveFeedback(connBtn);
      });
      const forgetBtn = h('button.btn.btn--sm.btn--danger', { type: 'button' }, '忘记');
      forgetBtn.addEventListener('click', async () => {
        forgetBtn.disabled = true;
        try { await api.deleteProfile(p.name); loadProfiles(); } catch {
          forgetBtn.disabled = false;
        }
      });
      actionCell.append(upBtn, downBtn, connBtn, forgetBtn);
      profileList.appendChild(row);
    }
  }

  function refreshLists() {
    const canManage = Boolean(lastStatus && lastStatus.managed) && ctx.hasSession();
    sectionScan.hidden = !canManage;
    sectionSaved.hidden = !canManage;
    if (canManage) {
      scan();
      if (!profileList.hidden) loadProfiles();
    }
  }

  /* ---- 状态源：REST + WS 推送 --------------------------------------------- */

  async function refreshStatus() {
    const s = await api.soft(api.wifiStatus());
    if (s) {
      lastStatus = Object.assign({}, lastStatus || {}, s);
      renderCard();
      refreshLists();
    } else if (s === null) {
      renderCard();
    }
  }

  async function loadIfaces() {
    ifaceData = await api.soft(api.netInterfaces());
    renderCard();
  }

  const unsubs = [
    conn.on('wifi-link', (l) => {
      lastStatus = Object.assign({}, lastStatus || {}, { link: l });
      renderCard();
    }),
    conn.on('wifi-guard', (g) => {
      lastStatus = Object.assign({}, lastStatus || {}, { guard: g });
      renderCard();
    }),
  ];

  return {
    activate() { refreshStatus(); loadIfaces(); },
    deactivate() {},
    destroy() { unsubs.forEach((f) => f()); },
  };
}
