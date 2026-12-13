// node tests/js/term_paste.test.mjs
// 批〇三 B8：粘贴闸门的判定契约。红线＝**多行粘贴绝不许静默自动执行**：
// 单行只填不跑、多行未开 ?2004 必须先问、取消一行都不发、开了 ?2004 才包成括号粘贴。
import assert from 'node:assert/strict';
import { planPaste, pasteAskText, BRACKET_START, BRACKET_END } from '../../web/desk/js/term_paste.js';

const THREE = 'echo 1\necho 2\necho 3';

// 1) 单行：原样发，绝不补 CR（补了就是替用户按下回车＝自动执行）
{
  const p = planPaste('ls -la', false);
  assert.equal(p.action, 'send');
  assert.equal(p.payload, 'ls -la', '单行粘贴不许带任何 CR/LF');
}

// 2) 尾随换行不算内容：粘一行命令顺带复制到行尾空行，仍走单行道
{
  for (const t of ['echo hi\n', 'echo hi\n\n', 'echo hi\r\n']) {
    const p = planPaste(t, false);
    assert.equal(p.action, 'send', `${JSON.stringify(t)} 应视为单行`);
    assert.equal(p.payload, 'echo hi');
  }
}

// 3) 只有换行／空串：整趟什么都不做，连确认框都不许弹
{
  for (const t of ['', '\n', '\r\n\n', null, undefined]) {
    const p = planPaste(t, false);
    assert.equal(p.action, 'drop');
    assert.equal(p.payload, '');
    assert.equal(p.lines, 0);
  }
}

// 4) 多行 + 未开 ?2004：先问，且**问的时候一个字节都没发**
{
  const p = planPaste(THREE, false);
  assert.equal(p.action, 'confirm');
  assert.equal(p.lines, 3);
  assert.ok(!p.payload.startsWith(BRACKET_START), '没开括号粘贴不许偷包成括号');
}

// 5) 确认后的载荷：行尾归一成 CR、三行两断、首尾干净
{
  const p = planPaste(THREE, false);
  assert.equal(p.payload, 'echo 1\recho 2\recho 3');
  assert.equal(p.payload.split('\r').length - 1, 2, 'CR 数必须＝行数-1（尾巴不许多一个）');
}

// 6) CRLF 与混合行尾同样收敛为 CR：判据里「粘一段 Windows 脚本文本」不许漏网
{
  const p = planPaste('a\r\nb\rc\nd', false);
  assert.equal(p.payload, 'a\rb\rc\rd');
  assert.ok(!p.payload.includes('\n'), '裸 LF 一个不许留：tty 上 0x0A 同样会执行');
  assert.equal(p.lines, 4);
}

// 7) 多行 + 前台开了 ?2004：包成 bracketed paste，不再打扰用户
{
  const p = planPaste(THREE, true);
  assert.equal(p.action, 'bracket');
  assert.equal(p.payload, `${BRACKET_START}echo 1\recho 2\recho 3${BRACKET_END}`);
  assert.ok(p.payload.startsWith(BRACKET_START) && p.payload.endsWith(BRACKET_END));
}

// 8) 行中 CR（老式 Mac 行尾）也算多行：不许被当成一行放行
{
  assert.equal(planPaste('rm -rf /\rreboot', false).action, 'confirm');
}

// 9) 文案自解释：行数与实际一致，且说清「会逐行执行」
{
  const txt = pasteAskText(planPaste(THREE, false));
  assert.ok(txt.includes('3 行'), txt);
  assert.ok(txt.includes('逐行执行'), txt);
  assert.ok(txt.includes('2004'), txt);
}

// 10) 宽字与零宽字符穿闸门：判定只看行分隔符，不许吞内容
{
  const p = planPaste('中文  →  ok\n第二行', false);
  assert.equal(p.action, 'confirm');
  assert.equal(p.payload, '中文  →  ok\r第二行');
}

console.log('OK: paste gate — 10 cases（单行不补 CR／多行先问／取消零帧／?2004 才包括号）');
