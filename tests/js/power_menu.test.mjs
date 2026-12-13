// node tests/js/power_menu.test.mjs
// ⏻ 那颗钮在桌面＝壳层电源菜单（关机/重启/休眠三条），2026-11-20 无头实测抓到的真 bug：
// powerItems 把 disabled 写反（`!lock`）——模块**挂载**时 lock=undefined，!lock=true ⇒
// 整单皆灰 ⇒ menu.js「整单皆灰拒开」⇒ ⏻ 只吐一句「电源暂时不可用」toast，菜单永远出不来。
// 这里钉死方向：未挂载才灰（lock 有话说），挂载必须可点。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');
const strip = (s) => s.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ');
const desk = strip(read('web/desk/js/desktop.js'));
const island = strip(read('web/desk/js/island.js'));
const menu = strip(read('web/desk/js/menu.js'));

const items = /function powerItems\(\)\s*\{[\s\S]*?\n  \}/.exec(desk);
assert.ok(items, 'powerItems 整块不见了');
assert.doesNotMatch(items[0], /disabled:\s*!lock/, 'disabled 不许再写反：挂载时 lock=undefined，!lock 会把三条全灰掉');
assert.equal((items[0].match(/disabled:\s*Boolean\(lock\)/g) || []).length, 3, '三条电源项的灰否只看 lock 有没有话说');
assert.match(items[0], /关机[\s\S]*重启[\s\S]*休眠/, '电源只留这三条（用户批复）');
assert.match(desk, /setPowerMenu\?\.\(shellSysMenu\)/, '桌面必须把 ⏻ 接去壳层菜单');
assert.match(island, /requestPower,\n/, '岛的真通道 requestPower 必须在返回面上（桌面靠它判挂载）');
assert.match(menu, /if \(!rows\.some\(\(it\) => !it\.sep && !it\.disabled\)\) return false/,
  '整单皆灰拒开这条闸还在＝写反 disabled 的后果就是菜单永远出不来');

console.log('power_menu: ⏻ 三条电源项挂载即可点／未挂载才灰／壳层接线在 全部对上');