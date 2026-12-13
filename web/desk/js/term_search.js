/* term_search.js —— 终端回滚区搜索的纯几何（B9，2026-11-13）。
   TL;DR：把「回滚区 + 屏面」每个视觉行还原成用户看得见的那串字，逐行找命中，
   再把命中换算回**段内偏移**给渲染层切高亮。不碰 DOM、不碰颜色。

   为什么要单独立一个模块：屏幕上的字不是普通字符串。一个汉字在网格里占两格，
   渲染成 `.t-wide`（1 个字、2ch 宽）紧接一个 `.t-fill`（零宽补位格，文本是个真空格）。
   直接把段文本首尾相接当搜索文本，「世界」会长成「世·界·」（中间夹两个补位空格），
   中文查询永远命中不了。所以搜索走「可见字符序列」，补位格整个跳过，命中再逐段
   换算回去——高亮切在段上，宽字符的 2ch 不许被切丢。

   边界（不冒领）：搜索单位是**一个视觉行**。网格没有软换行续行标志（B2 登记过同一
   事实），一条逻辑行被折成两行时跨折点的词命中不了；这与 xterm.js 的 searchRange
   同口径，不是我们额外留下的残缺。 */

/** 一行的可见序列 → { text, units, parts }
    parts[i] = { seg, off, len }：第 i 个可见字符落在第 seg 段、段内偏移 off、占 len 个 code unit
    units[u] = 第 u 个 code unit 属于哪个 part 下标（代理对两半同属一条）
    补位格（kind==='fill'）不进序列：它零宽，用户看不见。
    行尾空白也不进序列（与 xterm.js `translateToString(trimRight)` 同口径）：网格每行
    都补满 cols 格，不剪的话搜一个空格能把 2000 行的尾巴全点亮，看起来像「全屏高亮」。 */
export function visibleLine(segs) {
  const parts = [];
  const units = [];
  const chars = [];
  for (let s = 0; s < segs.length; s += 1) {
    const seg = segs[s];
    if (!seg || seg.kind === 'fill') continue;
    const text = String(seg.text ?? '');
    let off = 0;
    for (const ch of text) {
      parts.push({ seg: s, off, len: ch.length });
      chars.push(ch);
      for (let u = 0; u < ch.length; u += 1) units.push(parts.length - 1);
      off += ch.length;
    }
  }
  let keep = chars.length;                       // 按可见**字符**倒着剪（parts 与 chars 同长）
  while (keep > 0 && chars[keep - 1] === ' ') keep -= 1;
  chars.length = keep;
  parts.length = keep;
  let unitsKeep = 0;
  for (let i = 0; i < keep; i += 1) unitsKeep += parts[i].len;
  units.length = unitsKeep;
  return { text: chars.join(''), units, parts };
}

/** 一条命中（可见文本 code unit 区间 [hit.from, hit.to)）→ 段内区间列表
    [{seg, from, to}]。通常只落一段；跨段（属性换了）或夹着宽字符时拆成多条。 */
export function rangesToSegments(hit, line) {
  const { units, parts } = line;
  const start = Math.max(0, hit.from);
  const last = Math.min(units.length - 1, hit.to - 1);
  const out = [];
  let cur = null;
  for (let i = start; i <= last; i += 1) {
    const p = parts[units[i]];
    if (!p) continue;
    if (cur && cur.seg === p.seg && cur.to === p.off) cur.to = p.off + p.len;
    else { cur = { seg: p.seg, from: p.off, to: p.off + p.len }; out.push(cur); }
  }
  return out;
}

/** 逐行找命中。lines＝段数组的数组（回滚区在前、屏面在后，定序由调用方负责），
    query 原样输入。不分大小写、不重叠、从左到右；query 为空则无命中。
    返回 [{ line, from, to, segs }]——segs 直接带上段内区间，渲染层不必再换算。 */
export function findHits(lines, query) {
  const q = String(query ?? '');
  if (!q) return [];
  const needle = q.toLowerCase();
  const hits = [];
  for (let i = 0; i < lines.length; i += 1) {
    const line = visibleLine(lines[i]);
    const hay = line.text.toLowerCase();
    let at = hay.indexOf(needle);
    while (at >= 0) {
      const end = at + needle.length;
      /* 命中必须从整字符开头落：代理对的第二半起头不算，不然半个 emoji 会被当命中
         切进高亮，切出来的是乱码。 */
      const aligned = at === 0 || line.units[at] !== line.units[at - 1];
      if (aligned) hits.push({ line: i, from: at, to: end, segs: rangesToSegments({ from: at, to: end }, line) });
      at = hay.indexOf(needle, aligned ? end : at + 1);
    }
  }
  return hits;
}

/** 命中按行归堆 → Map<行号, 命中[]>。渲染层只问「这一行哪几段要加高亮」。 */
export function hitsByLine(hits) {
  const map = new Map();
  for (const h of hits) {
    const list = map.get(h.line);
    if (list) list.push(h); else map.set(h.line, [h]);
  }
  return map;
}

/** 环游步进：total 条命中、当前第 cur 条（-1＝还没有），dir=1 下一条 / -1 上一条。
    走到头回头，所以 Enter 连按能一圈圈走，不会「按到尽头卡死」。 */
export function step(cur, total, dir) {
  if (!(total > 0)) return -1;
  if (cur < 0) return dir >= 0 ? 0 : total - 1;
  return (cur + (dir >= 0 ? 1 : -1) + total) % total;
}

/** 一行段文本按段内区间切成渲染碎片 [{text, attr, kind, hit, cur}]。
    命中块单独成块好挂高亮类；非命中块原样交出，kind 必须留着（宽字符靠它拿 2ch）。
    cur 从区间带到碎片上——「当前命中」靠它才能拿到 .t-hit-on（浏览器闸门量这个类）。 */
export function splitSegments(segs, ranges) {
  if (!ranges || ranges.length === 0) return segs.map((seg) => ({ ...seg, hit: false }));
  const bySeg = new Map();
  for (const r of ranges) {
    const list = bySeg.get(r.seg);
    if (list) list.push(r); else bySeg.set(r.seg, [r]);
  }
  const out = [];
  for (let s = 0; s < segs.length; s += 1) {
    const seg = segs[s];
    const list = bySeg.get(s);
    if (!list) { out.push({ ...seg, hit: false }); continue; }
    const full = String(seg.text ?? '').length;
    let at = 0;
    for (const r of list) {
      if (r.from > at) out.push({ ...seg, text: seg.text.slice(at, r.from), hit: false });
      out.push({ ...seg, text: seg.text.slice(r.from, r.to), hit: true, cur: Boolean(r.cur) });
      at = r.to;
    }
    if (at < full) out.push({ ...seg, text: seg.text.slice(at), hit: false });
  }
  return out;
}
