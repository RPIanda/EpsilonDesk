/* ============================================================================
   edesk v2 · term_paste.js — 粘贴闸门（2026-11-12 批〇三 B8）。

   病根（v7.2 判据 B8「粘贴多行不自动执行」）：旧 term.js 把剪贴板行尾一律归成 CR
   再整串发出去 ⇒ 复制一段三行脚本粘进终端＝直接跑三条命令。这是阻塞级真缺陷。

   判定口径（四条道，纯函数，零 DOM 零副作用）：
     · 空／只有换行            → drop    （什么都不发，也不弹问）
     · 单行（尾随换行不算内容）→ send    （只填不跑：绝不补 CR）
     · 多行 + 前台开了 ?2004   → bracket （包成 bracketed paste，落不落由程序定）
     · 多行 + 没开 ?2004       → confirm （先问用户；term.js 收到 confirm 才弹模态）
   行为契约由 tests/js/term_paste.test.mjs 钉住；接线（模态真弹、取消真零帧）
   在真浏览器里量过。
   -------------------------------------------------------------------------- */

/** 前台程序是否声明了括号粘贴：CSI ? 2004 h/l */
export const BRACKET_START = '\x1b[200~';
export const BRACKET_END = '\x1b[201~';

/**
 * @param {string} text 剪贴板原文（可能含 \n / \r / \r\n）
 * @param {boolean} bracketed 前台是否开着 ?2004
 * @returns {{action:'drop'|'send'|'bracket'|'confirm', payload:string, lines:number}}
 */
export function planPaste(text, bracketed) {
  /* 先归一再判：tty 上 0x0A 与 0x0D 一样是行终止符，所以「裸 LF 没被折成 CR」
     不等于安全——必须承认它就是多行。旧写法 /\r\n?/g 只认带 CR 的行尾，
     粘一段 Unix 换行的脚本会被数成 1 行、原样发出去逐行跑（B8 的原病灶）。 */
  const cr = String(text ?? '').replace(/\r\n|\r|\n/g, '\r').replace(/\r+$/, '');
  if (!cr) return { action: 'drop', payload: '', lines: 0 };
  if (!cr.includes('\r')) return { action: 'send', payload: cr, lines: 1 };
  const n = cr.split('\r').length;
  if (bracketed) return { action: 'bracket', payload: `${BRACKET_START}${cr}${BRACKET_END}`, lines: n };
  return { action: 'confirm', payload: cr, lines: n };
}

/** 确认框文案（单独出来：判据里要对得上「几行」「会不会逐行执行」这两句话） */
export function pasteAskText(plan) {
  return `剪贴板是 ${plan.lines} 行。当前程序没有开启括号粘贴（?2004），粘贴会逐行执行。要继续吗？`;
}
