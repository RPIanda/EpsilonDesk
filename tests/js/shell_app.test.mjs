/* 应用开窗这一层的闸门（2026-11-30 起）。
   前面那份 term_functional.test.mjs 的 A–F/H 段钉的是「功能性终端」那层薄壳的内部契约
   （九态 ↔ CSS、零色值、term.profile 握手顺序、帧名对账、三条键位、生灭不留僵尸、
   底档注脚路径收口）。那层壳已按用户明令退役，这里留下仍然成立的几件事：
     ① 装配：桌面只有一颗完整终端壳，所有应用窗都从它开出来；
     ② PATH：登记面上的裸程序名按系统 PATH 解析，缺程序时开窗给安装提示。 */
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8');
const shellCode = read('../../web/desk/js/desktop.js');
const execPy = read('../../src/edesk/backends/terminal_exec.py');
const mainPy = read('../../src/edesk/__main__.py');

/* ---- ① 装配：一壳到底 ---------------------------------------------------- */
assert.match(shellCode, /import \{ createFullTerminal \} from '\.\/term-full\.js'/,
  'desktop.js 不再 import 完整终端：应用窗又要有第二台终端了（规格第七章「只允许一处实现」）');
assert.match(shellCode, /createFullTerminal\(body, ctx, \{/,
  '开应用必须走这颗壳（shellApp 内部），不许在登记面另拼一台');
assert.match(shellCode, /command: String\(command \|\| section \|\| ''\)/,
  '那一行命令必须递进壳里（空命令＝裸 shell，SAT 配的 section 走同一条路）');
/* 同一颗壳的两个形态（2026-11-30 用户口径）：开外来应用那扇 Shell 与完整终端
   在配色与其他方面完全相同，唯一区别是**不挂左栏 SESSIONS**；「终端」那一行才带栏。 */
assert.match(shellCode, /createFullTerminal\(body, ctx, \{[\s\S]{0,400}?\bbare: true/,
  'shellApp 没带 bare: true——外来应用那扇 Shell 又把左栏 SESSIONS 挂回来了');
assert.match(shellCode,
  /key: 'terminal'[\s\S]{0,600}?factory: \(body, ctx, section\) => createFullTerminal\(body, ctx, \{ command: section \|\| '' \}\)/,
  '终端那一行必须是带左栏的完整终端（bare 只属于外来应用那几扇，不许把这栏也撤掉）');

/* 退役的两层壳：注释里提它们的名字无妨（历史口径要留），import 与调用不行。 */
for (const [mod, fn] of [['term-functional.js', 'createFunctionalTerminal'], ['app-host.js', 'createAppHostWindow']]) {
  assert.ok(!shellCode.includes(`from './${mod}'`), `${mod} 又被 import 了——那层壳已按用户明令退役`);
  assert.ok(!shellCode.includes(`${fn}(`), `${fn}() 又被调用了——那层壳已按用户明令退役`);
}
for (const p of ['web/desk/js/term-functional.js', 'web/desk/css/term-functional.css']) {
  assert.ok(!existsSync(new URL(`../../${p}`, import.meta.url)), `${p} 还在盘上：用户令是「一个都不要留」`);
}

/* ---- ② 登记面：命令只能是裸程序名或空串 ---------------------------------- */
const rows = [...shellCode.matchAll(/factory: shellApp\('([^']*)'\)/g)].map((m) => m[1]);
assert.ok(rows.length >= 2, '登记面一个外来程序都没有：这颗壳又成了没人接的插座');
for (const row of rows) {
  assert.ok(!row.includes('/') && !row.includes('\\'),
    `命令要么是裸程序名、要么是空串（裸 shell），不许写路径：${row}`);
}

/* 裸程序名一律按系统 PATH 解析：后端在开窗阶段 which 一次，缺程序时给出安装提示；
   仓库不再自带 tools/ 目录，也不再动服务进程的 PATH。 */
assert.match(execPy, /def resolve_app_program\(argv: list\[str\]\) -> list\[str\]:/,
  'PATH 解析函数不见了：应用窗会开了才报 command not found');
assert.match(execPy, /shutil\.which\(head\)/,
  '裸程序名没走 shutil.which——系统 PATH 上的命令解析不到');
assert.ok(!execPy.includes('APP_TOOLS_DIR') && !execPy.includes('tools_path_entries')
  && !execPy.includes('tools_path_names') && !execPy.includes('expose_tools_on_path'),
  'terminal_exec.py 还在挂 tools/ 那套目录逻辑：第三方程序应只从系统 PATH 来');
assert.ok(!mainPy.includes('expose_tools_on_path'),
  '开机流程还在改 PATH：仓库已不再自带可执行文件');
assert.match(shellCode, /function openMissingApp\(app\)/,
  '缺程序时没有提示窗：点开应用会得到一个空壳');
assert.match(shellCode, /if \(!appAvailable\(app\)\) \{\s*openMissingApp\(app\);/,
  '开窗入口没走 appAvailable 判断');

console.log('shell_app: 一壳到底/退役两层/裸名登记/系统 PATH 解析 全部对上');
