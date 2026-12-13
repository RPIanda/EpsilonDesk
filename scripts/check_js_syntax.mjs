/* scripts/check_js_syntax.mjs —— 把 web/desk/js 的每一枚 .js 按 **ES 模块** 过一遍语法。
   为什么需要这一册：`node --check x.js` 对 .js 走的是 **CommonJS** 解析，模块里才成立的
   写法（以及只在模块解析里报错的错写）会被它放过去。2026-11-14 批 F1 的
   `gutter.addEventListener('keydown', (ev) {` —— 少了一个 `=>` —— 就是 `node --check`
   报 OK、浏览器整块模块图当场哑火（终端页停在「初始化…」）真抓出来的。
   办法：复制到临时目录改成 .mjs 再 --check，node 即按模块解析。零依赖、零网络。 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';

const REPO = path.resolve(new URL('..', import.meta.url).pathname.replace(/^\/(\w:)/, '$1'));
const files = [];
for (const d of process.argv.slice(2).length ? process.argv.slice(2) : ['web/desk/js']) {
  const abs = path.join(REPO, d);
  if (!fs.existsSync(abs)) continue;
  for (const name of fs.readdirSync(abs)) {
    if (name.endsWith('.js') || name.endsWith('.mjs')) files.push(path.join(abs, name));
  }
}
if (!files.length) {
  console.log('没找到待查文件（用法：node scripts/check_js_syntax.mjs [目录 ...]，缺省 web/desk/js）');
  process.exit(1);
}
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'edesk-esm-check-'));
let bad = 0;
for (const file of files.sort()) {
  const copy = path.join(tmp, path.basename(file).replace(/\.js$/, '') + '.mjs');
  fs.copyFileSync(file, copy);
  const r = spawnSync(process.execPath, ['--check', copy], { encoding: 'utf8' });
  if (r.status !== 0) {
    bad += 1;
    const first = String(r.stderr || '').split('\n').slice(0, 4).join('\n    ');
    console.log(`FAIL ${path.relative(REPO, file)}\n    ${first}`);
  }
  fs.rmSync(copy, { force: true });
}
fs.rmSync(tmp, { recursive: true, force: true });
console.log(bad ? `ESM 语法闸门：${bad}/${files.length} 个文件不过` : `ESM 语法闸门：${files.length} 个文件全过`);
process.exit(bad ? 1 : 0);
