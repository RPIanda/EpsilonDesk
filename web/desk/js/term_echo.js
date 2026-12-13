/* ============================================================================
   edesk v2 · term_echo.js — 注入命令的回显过滤器（2026-10-17 批㊸②）。

   病根（用户：「首先运行命令，它会出现这样的，不知道在干嘛？太多余了」）：
   「运行当前文件」往 shell 喂的是 `cmd; echo CANARY$?` 一整行（退出码靠同一行的
   echo 取，Ctrl+C 打断后照样拿得到 130），tty 把这一行**原样回显一次**，那截随机
   哨兵落在屏幕上就是一行天书。

   处方＝按我们自己发出去的已知字节串过滤回显：
     · 命令体 `cmd`            —— 用户要看的那截，照常上屏；
     · 后缀 `; echo CANARY$?`  —— 逐字符吞掉，永不上屏。
   口径＝**只吞自己发出去的字节**：与预期一字符对不上就立刻解除抑制、剩余原样放行
   （readline 折行重绘／回声关闭／分块拆断都可能让形态走样，最坏退回批㊸ 之前的样子：
   多看见一行尾巴），绝不少显示用户的一个字符。

   纯函数、零 DOM、零依赖——term.js 只在 feedOutput 入口调一次 swallow()，
   行为契约由 tests/js/term_echo.test.mjs 钉住。
   -------------------------------------------------------------------------- */

export function createEchoFilter(canary) {
  const drop = `; echo ${canary}$?`;
  let keep = '';
  let pos = 0;
  let phase = 0;        // 0=不抑制 1=正在匹配命令体 2=正在吞哨兵后缀

  return {
    arm(cmd) {
      keep = cmd;
      pos = 0;
      phase = 1;
    },
    off() {
      phase = 0;
      pos = 0;
    },
    swallow(raw) {
      if (!phase) return raw;
      let out = '';
      let s = raw;
      while (s && phase) {
        const expect = phase === 1 ? keep : drop;
        const limit = Math.min(expect.length - pos, s.length);
        let n = 0;
        while (n < limit && s[n] === expect[pos + n]) n++;
        if (n < limit) {                       // 对不上：本段命中的按口径处置，其余放行并收工
          out += phase === 1 ? s : s.slice(n);
          s = '';
          phase = 0;
          pos = 0;
          break;
        }
        if (phase === 1) out += s.slice(0, n); // 命令体要显示；哨兵后缀那 n 个字节直接丢掉
        s = s.slice(n);
        pos += n;
        if (pos === expect.length) {
          pos = 0;
          phase = phase === 1 ? 2 : 0;
        }
      }
      return out + s;
    },
  };
}
