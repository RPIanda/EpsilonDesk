// node tests/js/term_echo.test.mjs
// 批㊸②：注入回显过滤器的行为契约。核心红线＝**只吞自己发出去的字节**：
// 命令体必须原样上屏、哨兵后缀必须整截消失、任何对不上的场合不许少显示一个字符。
import assert from 'node:assert/strict';
import { createEchoFilter } from '../../web/desk/js/term_echo.js';

const CANARY = '__EDESK_TERM_EXIT_abcd_';
const CMD = `python3 ~/Desktop/'Programme'/'hello.py'`;
const ECHOED = `${CMD}; echo ${CANARY}$?`;
const OUT = 'Hello from python\r\n';

// 1) 整行回显一次到达：命令体留下，后缀消失
{
  const f = createEchoFilter(CANARY);
  f.arm(CMD);
  assert.equal(f.swallow(ECHOED), CMD, '命令体必须原样上屏，哨兵后缀必须吞净');
  assert.equal(f.swallow(OUT), OUT, '后缀吞完后，真实输出不再受抑制影响');
}

// 2) PTY 把回显拆成 1 字节一块：结果与整块到达必须一致
{
  const f = createEchoFilter(CANARY);
  f.arm(CMD);
  let shown = '';
  for (const ch of ECHOED) shown += f.swallow(ch);
  assert.equal(shown, CMD, '逐字节拆块也要得到同一结果');
  assert.equal(f.swallow(OUT), OUT);
}

// 3) 回显与输出挤在同一条消息里（后缀走完还有剩余字节）
{
  const f = createEchoFilter(CANARY);
  f.arm(CMD);
  assert.equal(f.swallow(ECHOED + OUT), CMD + OUT);
}

// 4) 后缀在块边界被腰斩：前后两半各来一次，仍整截吞掉
{
  const f = createEchoFilter(CANARY);
  f.arm(CMD);
  const cut = CMD.length + 9;                 // 落进 `; echo CANARY` 中间
  const a = f.swallow(ECHOED.slice(0, cut));
  const b = f.swallow(ECHOED.slice(cut) + OUT);
  assert.equal(a + b, CMD + OUT);
}

// 5) 对不上（tty 不回显／readline 重绘）：原样放行，一个字符不少
{
  const f = createEchoFilter(CANARY);
  f.arm(CMD);
  assert.equal(f.swallow('ls: cannot access\r\n'), 'ls: cannot access\r\n',
    '首个字符就不匹配 → 全部放行');
  f.arm(CMD);
  assert.equal(f.swallow(CMD.slice(0, 12) + '\x07boom\r\n'), ECHOED.slice(0, 12) + '\x07boom\r\n',
    '中途对不上 → 命中的照显示、剩余照放行');
  assert.equal(f.swallow(OUT), OUT, '解除抑制后一路放行');
}

// 6) 哨兵串出现在真实输出里（那是 echo 打出来的退出码，本就不该由过滤器管）
{
  const f = createEchoFilter(CANARY);
  f.arm(CMD);
  f.swallow(ECHOED);
  assert.equal(f.swallow(`${CANARY}0\r\n`), `${CANARY}0\r\n`,
    '输出方向的那份留给 feedOutput 的取码逻辑，过滤器不越权');
}

// 7) off()：会话退出等场合解除抑制，后续字节直接放行
{
  const f = createEchoFilter(CANARY);
  f.arm(CMD);
  f.off();
  assert.equal(f.swallow(ECHOED), ECHOED);
}

// 8) 未 arm 的普通使用（用户自己敲命令）：逐字节透传，零开销路径
{
  const f = createEchoFilter(CANARY);
  assert.equal(f.swallow(OUT), OUT);
}

console.log('OK: term echo filter — 8 cases（命令体照显／后缀吞净／对不上必放行）');
