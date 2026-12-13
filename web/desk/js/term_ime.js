/* edesk v2 · term_ime.js — 输入法（IME = Input Method Editor，中文/日文这类
   要先拼拼音再选字的输入方式）与隐藏输入框的共用适配层。
 *
   为什么单独一个文件：终端窗（term.js）里那颗 1px 透明 textarea（文本输入框）
   是**唯一**能吃住中文输入法的入口，而它的组合（composition = 拼音还在候选框里
   没上屏的那段状态）事件序列最容易串键。这段口径和「字体/宽度」无关，抽出来
   一处写、多处共用，主线改 term_width.js / 量尺时不会撞车。
 *
   钉死的五条口径（每条都对应 2026-12-12 在 8081 上抓到的一个实测串键）：
   1. 组合中的 input 事件**一个字节都不发**。旧行为是「把整个输入框的值发出去」，
      于是打 ni 上屏「你」实际发出 `n`、`ni`、`你` 三帧 → 屏上变 `nni你`。
   2. 上屏文本只从 compositionend（组合结束）发一次；紧随其后的那条 input 事件
      按内容去重，不许再发第二遍。
   3. 取消组合（上屏文本是空串）时什么都不发——尤其不许补一个退格，旧路径在这
      里会把整串未上屏拼音连同一个 `\\x1b` 一起喂给程序。
   4. 退格只发一次：桌面是 keydown 发 `\\x7f`，部分安卓软键盘根本不发 keydown、
      只给一条 inputType=deleteContentBackward 的 input 事件。用一个时间戳闸门
      去重，两条路谁先到谁发，另一条 120 ms 内闭嘴。
   5. 组合期间的 Backspace 归输入法（删拼音），不许漏进 tty（tty = 后端那个
      伪终端进程）。 */

const DELETE_DEDUPE_MS = 120;

export function createImeGate({ send, pasteText }) {
  let composing = false;          // 正在组合（拼音还没上屏）
  let committed = null;           // compositionend 已发出的文本，给紧随的 input 去重
  let commitAt = 0;
  let deleteSentAt = 0;           // 上一次把删除发进 tty 的钟点（Date.now）

  const now = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());

  /* keydown 通路（term.js 的 onKbdKey）在发出退格/回车那一下调用它，
     让 input 通路别再补发同一个删除。 */
  function noteKeySent(kind) {
    if (kind === 'delete') deleteSentAt = now();
  }

  function onCompositionStart() {
    composing = true;
    committed = null;
  }

  /* 组合更新：拼音在变（n → ni → nian）。这里**只记状态，不发字节**。
     也不清输入框——清值会把输入法自己的组合打断，反而更容易掉字。 */
  function onCompositionUpdate() {
    composing = true;
  }

  function onCompositionEnd(ev) {
    composing = false;
    const text = ev && typeof ev.data === 'string' ? ev.data : '';
    /* 组合一结束就把输入框倒空（2026-12-12 第二轮实测：不清框时下一个硬键会把
       `你好x` 整串当新字发出去——输入框里攒着上屏文本，发的是「框里的全部」而不是
       「刚按的那一下」）。清框只在组合结束后做，组合中途清会打断输入法。 */
    if (ev && ev.target) ev.target.value = '';
    if (text) {
      /* 上屏。带换行的多行文本（手机粘贴常走这条）交给同一个粘贴闸门，
         不许演成「逐行自动回车」。 */
      committed = text;
      commitAt = now();
      if (/[\r\n]/.test(text)) pasteText(text); else send(text);
    }
    // 取消组合（text 为空）：什么都不发——这是「删完再打字被打成删除」的那一口。
  }

  function onInput(ev) {
    const type = ev && ev.inputType ? ev.inputType : '';
    const value = ev && ev.target && typeof ev.target.value === 'string' ? ev.target.value : '';
    if (composing || (ev && ev.isComposing) || type === 'insertCompositionText') {
      return;                                   // 口径 1、5：组合中的一律不发
    }
    /* compositionend 已经发过上屏文本，浏览器随后还会补一条 input。
       值与刚上屏的一致（或已被输入框清空）就丢掉，只此一眼，不长期屏蔽。 */
    if (committed !== null && now() - commitAt < 400) {
      if (!value || value === committed || value.endsWith(committed)) {
        if (ev && ev.target) ev.target.value = '';
        committed = null;
        return;
      }
      committed = null;
    }
    if (!value) {
      /* 输入框空了＝刚发生删除。桌面已在 keydown 里发过 `\x7f`，这里补发就连删
         两个；只有「keydown 从没到过」的安卓软键盘才由这里发。 */
      if (type === 'deleteContentBackward' || type === 'deleteContentForward') {
        if (now() - deleteSentAt < DELETE_DEDUPE_MS) return;
        deleteSentAt = now();
        send('\x7f');
      }
      return;
    }
    if (/[\r\n]/.test(value)) pasteText(value); else send(value);
    if (ev && ev.target) ev.target.value = '';
  }

  function attach(kbd) {
    const handlers = {
      compositionstart: onCompositionStart,
      compositionupdate: onCompositionUpdate,
      compositionend: onCompositionEnd,
      input: onInput,
    };
    for (const [type, fn] of Object.entries(handlers)) {
      kbd.addEventListener(type, (ev) => fn(ev));
    }
    return () => {
      for (const [type, fn] of Object.entries(handlers)) kbd.removeEventListener(type, fn);
    };
  }

  return {
    attach,
    noteKeySent,
    isComposing: () => composing,
    /* 输入法事件的 keydown 一律不转发进 tty：keyCode 229 是浏览器「这个键归输入法
       管」的固定标记，isComposing 是它的等价位。 */
    keyIsComposing: (ev) => composing || !!(ev && ev.isComposing) || (ev && ev.keyCode === 229),
  };
}
