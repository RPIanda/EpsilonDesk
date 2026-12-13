// node tests/js/virt_list.test.mjs
// 批〇三 B10：等高虚拟列表的几何契约（判据「seq 1 200000 滚动不掉帧」里能被机验的那半）。
// 钉四件事：① 窗口必覆盖视口（宁可多渲染也不许眼前露白）② 渲染行数有硬顶
// ③ 上垫 + 窗口 + 下垫 = 全部内容高度（滚动条长度不许被虚拟掉）
// ④ 退化输入（total=0／rowH≤0／scrollTop 越界）都有确定落点，不抛。
import assert from 'node:assert/strict';
import { windowFor, spacersFor, rowTop, centerOn } from '../../web/desk/js/virt_list.js';

let group = 0;
const T = (name, fn) => { group += 1; fn(); };

// ① 窗口覆盖视口
T('窗口覆盖视口', () => {
  const o = { total: 2000, rowH: 15, viewport: 300, buffer: 0 };
  for (const scrollTop of [0, 15, 100, 1000, 29985]) {
    const w = windowFor({ ...o, scrollTop });
    // 视口顶端那一行与底端那一行都必须在窗口里（只要它们存在）
    const topRow = Math.floor(scrollTop / 15);
    const botRow = Math.min(1999, Math.floor((scrollTop + 300 - 1) / 15));
    assert.ok(w.first <= topRow, `scrollTop=${scrollTop}：视口首行 ${topRow} 被裁掉了`);
    assert.ok(w.last > botRow, `scrollTop=${scrollTop}：视口末行 ${botRow} 没渲染`);
    assert.ok(w.first >= 0 && w.last <= 2000 && w.first <= w.last, '窗口越界');
  }
  // 行数 = ceil(视口/行高) + 1（含被切一半的那行）
  const w = windowFor({ ...o, scrollTop: 7 });
  assert.equal(w.last - w.first, Math.ceil(300 / 15) + 1);
});

// ② 缓冲：上下各多渲染 buffer 行
T('缓冲加在两侧', () => {
  const o = { total: 2000, rowH: 15, viewport: 300, buffer: 5, scrollTop: 900 };
  const bare = windowFor({ ...o, buffer: 0 });
  const w = windowFor(o);
  assert.equal(w.first, bare.first - 5);
  assert.equal(w.last, bare.last + 5);
});

// ③ 硬顶（判据的「DOM ≤200」）
T('渲染行数有硬顶', () => {
  const o = { total: 100000, rowH: 15, viewport: 600, buffer: 1000, maxRows: 200 };
  const w = windowFor(o);
  assert.ok(w.last - w.first <= 200, `硬顶破了：渲染 ${w.last - w.first} 行`);
  // 顶到了也要保住视口（600/15+1 = 41 行 < 200）
  assert.ok(w.last - w.first >= Math.ceil(600 / 15) + 1, '为了封顶把视口裁了');
  // 视口本身就大于硬顶时：**保视口**（宁可超封顶也不许眼前露白）
  const huge = windowFor({ total: 5000, rowH: 15, viewport: 6000, buffer: 0, maxRows: 200 });
  assert.equal(huge.last - huge.first, Math.ceil(6000 / 15) + 1);
});

// ④ 垫高守恒：上垫 + 窗口 + 下垫 == 全部内容高度
T('垫高不吞内容', () => {
  const rowH = 15; const total = 2000; const all = total * rowH;
  for (const scrollTop of [0, 1, 500, 15 * 777, all - 1, all, all + 9999]) {
    const o = { total, rowH, viewport: 300, buffer: 24, maxRows: 200, scrollTop };
    const w = windowFor(o); const p = spacersFor(o);
    assert.equal(p.top + (w.last - w.first) * rowH + p.bottom, all,
      `scrollTop=${scrollTop}：上垫+窗口+下垫 对不上内容总高（滚动条被虚拟掉了）`);
    assert.ok(p.top >= 0 && p.bottom >= 0, `scrollTop=${scrollTop}：垫高为负`);
    assert.equal(p.top, w.first * rowH);
    assert.equal(p.bottom, Math.max(0, total - w.last) * rowH);
  }
  // 滚到最底：下垫必须归零（否则滚动条差一截，「贴底」永远贴不到）
  const bottom = spacersFor({ total, rowH, viewport: 300, buffer: 24, scrollTop: all });
  assert.equal(bottom.bottom, 0);
});

// ⑤ 头尾对齐：顶到头 first=0，尾到头 last=total
T('顶到底部贴边', () => {
  const o = { total: 300, rowH: 20, viewport: 200, buffer: 3 };
  assert.equal(windowFor({ ...o, scrollTop: 0 }).first, 0);
  assert.equal(windowFor({ ...o, scrollTop: 999999 }).last, 300);
  // 历史比窗口还短时：整段都渲染，first=0 且 last=total（不许留空洞）
  const short = windowFor({ total: 5, rowH: 20, viewport: 200, buffer: 3, scrollTop: 0 });
  assert.deepEqual([short.first, short.last], [0, 5]);
});

// ⑥ rowTop / centerOn：钳边界、不为负、单调
T('行顶与居中', () => {
  const o = { total: 100, rowH: 10 };
  assert.equal(rowTop(o, -5), 0);
  assert.equal(rowTop(o, 0), 0);
  assert.equal(rowTop(o, 42), 420);
  assert.equal(rowTop(o, 1000), 990);        // 越界钳到最后一行
  assert.equal(rowTop({}, 3), 0);            // rowH 缺失也不炸
  const c = { total: 100, rowH: 10, viewport: 50 };
  assert.equal(centerOn(c, 0), 0);           // 顶到头不许算出负数
  assert.equal(centerOn(c, 50), 500 - 25);
  let prev = -1;
  for (let i = 0; i < 100; i += 1) { const v = centerOn(c, i); assert.ok(v >= prev, '居中落点非单调'); prev = v; }
});

// ⑦ 退化输入
T('退化输入有确定落点', () => {
  for (const bad of [undefined, null, {}, { total: 0 }, { total: -3 }, { total: 10, rowH: 0 }, { total: 10, rowH: -5 }]) {
    const w = windowFor(bad);
    assert.ok(Number.isInteger(w.first) && Number.isInteger(w.last), JSON.stringify(bad));
    assert.ok(w.first >= 0 && w.last >= w.first);
    const p = spacersFor(bad);
    assert.ok(p.top >= 0 && p.bottom >= 0);
  }
});

console.log(`virt_list: ${group} 组全过`);
