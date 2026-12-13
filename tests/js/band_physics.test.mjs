// node tests/js/band_physics.test.mjs
// 2026-11-14 滚动带（规格 v1.0 §5.2）：手感指标里能脱离浏览器判定的那五条，
// 全部钉在 band_physics.js 这层纯数学上（先例 term_reflow / virt_list）：
// ① 阈值：按下位移不到 6px = 点击聚焦，过 6px 才进拖拽
// ② 惯性：指数衰减的解析停点 == 逐帧积分的收敛值（同一曲线的两种写法）
// ③ 吸附：抬手落点永远等于「某个窗口的规范位」，绝不留在两窗之间
// ④ 跳转：质量-弹簧-阻尼的形状 ≠ 线性缓动，且临界阻尼不回弹
// ⑤ 降级：reducedMotion ⇒ 关惯性与弹簧（instant），落点仍须吸附
import assert from 'node:assert/strict';
import {
  TAP_SLOP_PX, GLIDE_TAU_S, GLIDE_STOP_V_PX_S, SPRING_K, SPRING_C, SPRING_M, SETTLE_PX,
  isTap, glideStep, glideStop, springStep, springProfile,
  slotCenters, trackRange, canonicalX, snapIndex, clampX, jumpPlan, releasePlan,
} from '../../web/desk/js/band_physics.js';

let group = 0;
const T = (name, fn) => { group += 1; fn(); };

// 一排常用轨道：5 扇宽度不等的窗口（档位制：尺寸由内容类型决定，互不相等）
const GAP = 16;
const { centers: C, trackW: TRACK } = slotCenters([384, 544, 704, 896, 544], GAP);
const VIEW = 1440;

// ① 阈值：六像素这条线（判据原文「位移 < 6px 算点击聚焦」）
T('阈值 6px：不到就判点击，到了才判拖拽', () => {
  assert.equal(TAP_SLOP_PX, 6);
  assert.equal(isTap(0, 0), true);
  assert.equal(isTap(5.99, 0), true, '5.99px 仍在阈值内');
  assert.equal(isTap(6, 0), false, '正好 6px 不再算点击（判据是「< 6」）');
  assert.equal(isTap(4, 4), true, '斜向按合成位移算：√32 ≈ 5.66 < 6');
  assert.equal(isTap(5, 5), false, '√50 ≈ 7.07 已越线');
  assert.equal(isTap(-6, 0), false, '反方向同判');
  assert.equal(isTap(0, 900), false, '纵向大位移同样进拖拽判定');
  assert.equal(isTap(20, 0, 30), true, 'slop 可注入（降级/触控笔场景不另写一套数学）');
  assert.equal(isTap('x', 'y'), true, '非数输入按 0 处理，不许出 NaN');
});

// ② 惯性：解析停点与逐帧积分同一条曲线（判据原文「外推指针速度，指数衰减」）
T('惯性：解析停点 == 逐帧收敛值', () => {
  assert.ok(GLIDE_TAU_S > 0 && GLIDE_STOP_V_PX_S > 0);
  for (const v0 of [6000, 2000, 1000, 300, 60, 31, 29, -1500, 0]) {
    const an = glideStop(0, v0);
    // v0 在判停速度之内：压根不滑
    if (Math.abs(v0) <= GLIDE_STOP_V_PX_S) {
      assert.deepEqual(an, { pos: 0, vel: 0, travel: 0 }, `v0=${v0} 不该有惯性`);
      continue;
    }
    // τ=0.26 ⇒ 整段衰减的极限位移 = (|v|-v_stop)·τ，方向随速度
    assert.ok(Math.abs(an.travel - Math.sign(v0) * GLIDE_TAU_S * (Math.abs(v0) - GLIDE_STOP_V_PX_S)) < 1e-9);
    let pos = 0; let vel = v0; let n = 0;
    while (n < 5000) {
      const g = glideStep(pos, vel, 1000 / 60);
      pos = g.pos; vel = g.vel; n += 1;
      if (!g.gliding) break;
    }
    assert.equal(vel, 0, '惯性收尾必须把速度清零（不许带着速度交棒）');
    // 同一条衰减曲线：逐帧（右矩形和，末帧整帧计速）与解析极限的差
    // 上限 = 一帧的走量（|v|/60）——v0 贴着判停速度时整帧误差本就最大
    const tol = Math.max(Math.abs(an.travel) * 0.06, Math.abs(v0) / 60);
    assert.ok(Math.abs(pos - an.pos) <= tol + 1e-9,
      `v0=${v0}：逐帧 ${pos.toFixed(2)} 与解析 ${an.pos.toFixed(2)} 差 ${(pos - an.pos).toFixed(2)}px（容差 ${tol.toFixed(2)}）`);
  }
  // 帧距抖动（8 / 16.7 / 33ms = 120/60/30fps）只让收敛点散在解析停点的一小段邻域里：
  // 显式积分在慢帧上少滑一点点，但绝不改变「吸到哪一扇」——判据是吸附结果与帧率无关
  const an = glideStop(0, 6000);
  const a = [];
  for (const dt of [16.7, 8.3, 33.3]) {
    let pos = 0; let vel = 6000; let n = 0;
    while (n++ < 5000) { const g = glideStep(pos, vel, dt); pos = g.pos; vel = g.vel; if (!g.gliding) break; }
    a.push(pos);
  }
  const spread = Math.max(...a) - Math.min(...a);
  assert.ok(spread < Math.abs(an.travel) * 0.08, `不同帧距的收敛点须聚拢在停点 ±8% 内：${a.map((x) => x.toFixed(1))}`);
  const idx = a.map((p) => snapIndex(p, C, VIEW, TRACK));
  assert.ok(idx.every((i) => i === idx[0]), `30/60/120fps 甩同一把应吸到同一扇：${idx}`);
});

// ③ 吸附：落点永远等于某个窗口的规范位（判据原文「绝不刚好停在两个窗口之间」）
T('吸附：落点必为窗口边界，永不停在两窗之间', () => {
  const offsets = C.map((_, i) => canonicalX(i, C, VIEW, TRACK));
  assert.equal(new Set(offsets).size, offsets.length, '每扇窗的规范位互不相同');
  assert.ok(offsets.every((x) => x >= trackRange(VIEW, TRACK, C).lo - 1e-9 && x <= trackRange(VIEW, TRACK, C).hi + 1e-9), '规范位不许越出带的行程');
  // 规范位的定义（§5.1 焦点窗停正中）：那一窗的中心正落在带视口正中，首末窗也不例外
  offsets.forEach((x, i) => assert.ok(Math.abs(VIEW / 2 - (x + C[i])) < 1e-9, `第 ${i} 扇没被真正居中`));
  // 在整个行程上撒点 × 15 档甩速：releasePlan 的 target 必是 offsets 里的一员
  const { lo, hi } = trackRange(VIEW, TRACK, C);
  const speeds = [-6000, -2400, -900, -320, -120, -40, -29, 0, 29, 40, 120, 320, 900, 2400, 6000];
  const hits = new Set();
  for (let k = 0; k < 400; k += 1) {
    const x = lo + ((hi - lo) * k) / 399;
    for (const v of speeds) {
      const p = releasePlan(x, v, C, VIEW, TRACK);
      assert.ok(Number.isInteger(p.index) && p.index >= 0 && p.index < C.length, `index=${p.index} 不是有效窗口序号`);
      assert.ok(offsets.some((o) => Math.abs(o - p.target) < 1e-9), `target=${p.target} 不在规范位集合里`);
      assert.equal(p.target, canonicalX(p.index, C, VIEW, TRACK), 'target 必须就是该序号的规范位');
      // 停稳之后再看一次：吸附是自洽的（幂等），不会抖到隔壁去
      assert.equal(snapIndex(p.target, C, VIEW, TRACK), p.index, '落位后重算序号必须还是它');
      hits.add(p.index);
    }
  }
  assert.equal(hits.size, C.length, '撒点应能到达每一扇窗（轨道数学不能有永远吸不到的窗口）');
  // 甩过头也一样：停在尽头那扇，不消失在空白里
  assert.equal(releasePlan(lo - 5000, -6000, C, VIEW, TRACK).target, offsets[offsets.length - 1]);
  assert.equal(releasePlan(hi + 5000, 6000, C, VIEW, TRACK).target, offsets[0]);
  // 空轨道没有崩法，只有确定落点
  assert.deepEqual(releasePlan(12, 900, [], VIEW, 0), { index: -1, target: 0, gliding: false, velocity: 0 });
});

// ④ 跳转：质量-弹簧-阻尼的形状 ≠ 线性缓动（判据原文「弹簧模型，禁线性缓动」）
T('跳转：弹簧形状非线性、临界阻尼不回弹', () => {
  const zeta = SPRING_C / (2 * Math.sqrt(SPRING_K * SPRING_M));
  assert.ok(Math.abs(zeta - 1) < 0.05, `ζ=${zeta.toFixed(3)} 应≈1（快出慢收、不回弹彩蛋）`);
  const FROM = 0; const TO = 1000;
  const { frames, samples, overshoot, pos } = springProfile(FROM, TO);
  assert.ok(frames > 6 && frames < 120, `收敛用时 ${frames} 帧（0.1–2s 之间才算有手感）`);
  assert.equal(pos, TO, '弹簧收尾硬钳到目标（0.5px 容差内即视为到位）');
  assert.equal(samples[samples.length - 1], 1);
  assert.ok(overshoot <= 1e-9, `临界阻尼 overshoot=${overshoot}，不许越过目标`);
  const midIdx = Math.floor((frames - 1) / 2);
  const mid = samples[midIdx];
  // 线性缓动在中点必定是 0.5；弹簧（临界阻尼）中点完成度显著靠前
  assert.ok(Math.abs(mid - 0.5) > 0.08, `中点完成度 ${mid.toFixed(3)} 与线性缓动无法区分`);
  assert.ok(mid > 0.5, `临界阻尼应该前重后轻：中点 ${mid.toFixed(3)}`);
  for (let i = 1; i < samples.length; i += 1) {
    assert.ok(samples[i] >= samples[i - 1], `第 ${i} 帧完成度回退了（${samples[i]} < ${samples[i - 1]}）`);
  }
  // 单调逼近 + 每帧都在收敛：不许出现「冲过头再拉回来」的彩蛋
  const d0 = Math.abs(springStep(FROM, 0, TO, 16.7).pos - TO);
  const d1 = Math.abs(springStep(springStep(FROM, 0, TO, 16.7).pos, springStep(FROM, 0, TO, 16.7).vel, TO, 16.7).pos - TO);
  assert.ok(d1 < d0, '两帧之后离目标更近');
  // 已经贴在目标上：jumpPlan 直接判 instant，不起 rAF
  assert.equal(jumpPlan(TO, TO - SETTLE_PX / 2).mode, 'instant');
  assert.equal(jumpPlan(TO, TO + SETTLE_PX / 2).mode, 'instant');
  assert.equal(jumpPlan(TO - 40, TO).mode, 'spring');
  // 单帧超长（切后台回来 500ms）不许发散
  const big = springStep(FROM, 0, TO, 500);
  assert.ok(Number.isFinite(big.pos) && big.pos > 0 && big.pos < TO + 1, `超长帧 pos=${big.pos}`);
});

// ⑤ 降级：prefers-reduced-motion ⇒ 关惯性与弹簧、即时跳转但照样吸附
T('降级：减弱动效关惯性与弹簧', () => {
  assert.equal(jumpPlan(0, 900, { reducedMotion: true }).mode, 'instant', '减弱动效不许起弹簧');
  assert.equal(jumpPlan(0, 0, { reducedMotion: true }).mode, 'instant');
  const { lo, hi } = trackRange(VIEW, TRACK, C);
  for (let k = 0; k < 60; k += 1) {
    const x = lo + ((hi - lo) * k) / 59;
    const p = releasePlan(x, 4200, C, VIEW, TRACK, { reducedMotion: true });
    assert.equal(p.gliding, false, '减弱动效不许有惯性段');
    assert.equal(p.velocity, 0, '抬手速度直接归零');
    assert.equal(p.target, canonicalX(p.index, C, VIEW, TRACK), '关掉动效也不能停在两窗之间');
  }
  // 快甩在降级档下不产生任何位移：停点 == 当前位置吸到的那一格
  const still = releasePlan(canonicalX(2, C, VIEW, TRACK), 6000, C, VIEW, TRACK, { reducedMotion: true });
  assert.equal(still.target, canonicalX(2, C, VIEW, TRACK));
});

// ⑥ 轨道数学与退化输入：窄带居中、宽带负偏、非法值不抛
T('轨道数学：居中、钳位与退化输入', () => {
  assert.deepEqual(slotCenters([100, 200, 300], 20), { centers: [50, 220, 490], trackW: 640 });
  assert.deepEqual(slotCenters([], 20), { centers: [], trackW: 0 });
  assert.deepEqual(trackRange(1000, 400), { lo: 0, hi: 600 }, '不带 centers 时仍是经典钳位：带比视口短可正偏');
  assert.deepEqual(trackRange(400, 1000), { lo: -600, hi: 0 }, '带比视口长：只可负偏');
  assert.deepEqual(trackRange(1000, 400, [500]), { lo: 0, hi: 600 }, '给出 centers 也不该把行程缩到居中位之外');
  assert.equal(canonicalX(0, [500], 1000, 0), 0, '首窗中心本就在视口正中 ⇒ 规范位 0');
  assert.equal(canonicalX(0, [200], 1000, 400), 300, '单窗：中心正落视口正中 (500-200)');
  assert.equal(canonicalX(99, C, VIEW, TRACK), canonicalX(C.length - 1, C, VIEW, TRACK), '序号越界即钳到端点');
  assert.equal(canonicalX(0, [], VIEW, 0), 0);
  assert.equal(snapIndex(0, [], VIEW, 0), -1);
  assert.equal(clampX(1e9, VIEW, TRACK), trackRange(VIEW, TRACK).hi);
  assert.equal(clampX(-1e9, VIEW, TRACK), trackRange(VIEW, TRACK).lo);
  assert.equal(Number.isFinite(springStep(NaN, NaN, NaN, NaN).pos), true);
  assert.equal(Number.isFinite(glideStep(NaN, NaN, NaN).pos), true);
  assert.equal(glideStop(100, 0).travel, 0);
});

console.log(`band_physics: ${group} 组全过`);
