/* ============================================================================
   edesk v2 · band_physics.js — 滚动带的物理层（纯函数，零 DOM、零 rAF）。

   规格《eDesk 终端核心与滚动桌面规格说明 v1.0》§5.2 的手感指标里，能脱离
   浏览器判定的那几条全部住在这里，scroll_band.js 只做「测量 DOM → 调这里的
   数学 → 写一个几何自定义属性」：
     · 惯性：v(t) = v0·e^(−t/τ) 指数衰减，停点解析可算（glideStop）。
     · 吸附：停点绝不留在两窗之间——一律回落到「某个窗口的规范位」
             （canonicalX / snapIndex 是同一条数学的两个方向）。
     · 跳转：质量-弹簧-阻尼 m·ẍ = −k·x − c·ẋ，半隐式欧拉定步长积分
             （ζ≈1，临界阻尼：快出慢收、不回弹彩蛋）。禁止线性缓动。
     · 阈值：按下位移 < 6px 判点击聚焦，≥ 6px 才进拖拽。
     · 降级：reducedMotion ⇒ jumpPlan 给 instant，调用方即时落位。

   先例：term_reflow.js / virt_list.js（纯几何、可单测）。
   单位口径：位置 px、速度 px/s、时间 ms（内部换算 s）。
   ========================================================================== */

/** §5.2 阈值：按下后位移小于六像素算点击聚焦。 */
export const TAP_SLOP_PX = 6;

/** §5.2 惯性：指数衰减时间常数（秒）。τ=0.26s ≈ 1000px/s 的快甩走 260px。 */
export const GLIDE_TAU_S = 0.26;

/** 惯性判停速度（px/s）：低于它就把接力交给弹簧做吸附。 */
export const GLIDE_STOP_V_PX_S = 30;

/** §5.2 跳转：质量-弹簧-阻尼参数。c = 2√(k·m) = 28.99 ⇒ ζ≈1 临界阻尼。 */
export const SPRING_K = 210;
export const SPRING_C = 29;
export const SPRING_M = 1;

/** 收敛判据：位移与速度双双落进这两个阈值即视为停住（并硬钳到目标）。 */
export const SETTLE_PX = 0.5;
export const SETTLE_V_PX_S = 8;

/** 积分子步长上限（秒）：一帧拖到 50ms 也拆成 ≤4ms 的小步，防发散。 */
const MAX_SUBSTEP_S = 1 / 240;

const num = (n, dflt = 0) => { const v = Number(n); return Number.isFinite(v) ? v : dflt; };
const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);

/* ---- §5.2 阈值 ----------------------------------------------------------- */

/** 按下后的位移是否还够不上「拖拽」——小于六像素就是点击聚焦。 */
export function isTap(dx, dy, slopPx = TAP_SLOP_PX) {
  return Math.hypot(num(dx), num(dy)) < num(slopPx, TAP_SLOP_PX);
}

/* ---- §5.2 惯性：指数衰减 ------------------------------------------------- */

/** 逐帧推进惯性：v *= e^(−dt/τ)，位移按当帧速度累加。 */
export function glideStep(pos, vel, dtMs, opts = {}) {
  const tau = Math.max(0.01, num(opts.tauS, GLIDE_TAU_S));
  const stop = Math.max(0, num(opts.stopVelocity, GLIDE_STOP_V_PX_S));
  const dt = clamp(num(dtMs), 0, 50) / 1000;
  const v = num(vel);
  const decay = Math.exp(-dt / tau);
  const next = v * decay;
  if (Math.abs(next) < stop) return { pos: num(pos) + v * dt, vel: 0, gliding: false };
  return { pos: num(pos) + next * dt, vel: next, gliding: true };
}

/** 惯性的解析停点：整段衰减累加的极限位移 = (|v0| − v_stop)·τ（带符号）。
 *  与逐帧 glideStep 的收敛值同一条曲线的两种写法（单测钉两者一致）。 */
export function glideStop(pos, vel, opts = {}) {
  const tau = Math.max(0.01, num(opts.tauS, GLIDE_TAU_S));
  const stop = Math.max(0, num(opts.stopVelocity, GLIDE_STOP_V_PX_S));
  const v = num(vel);
  const mag = Math.abs(v);
  if (mag <= stop) return { pos: num(pos), vel: 0, travel: 0 };
  const travel = Math.sign(v) * tau * (mag - stop);
  return { pos: num(pos) + travel, vel: 0, travel };
}

/* ---- §5.2 跳转：质量-弹簧-阻尼 ------------------------------------------- */

/** 一帧弹簧积分（半隐式欧拉 + 定步长子步）。done 时硬钳到 target，
 *  于是「永远停在窗口边界」这件事在数学上也成立。 */
export function springStep(pos, vel, target, dtMs, opts = {}) {
  const k = Math.max(1, num(opts.stiffness, SPRING_K));
  const c = Math.max(0, num(opts.damping, SPRING_C));
  const m = Math.max(0.05, num(opts.mass, SPRING_M));
  const tol = Math.max(0, num(opts.settlePx, SETTLE_PX));
  const vTol = Math.max(0, num(opts.settleVelocity, SETTLE_V_PX_S));
  let x = num(pos);
  let v = num(vel);
  const goal = num(target);
  let left = clamp(num(dtMs), 0, 50) / 1000;
  while (left > 0) {
    const h = left > MAX_SUBSTEP_S ? MAX_SUBSTEP_S : left;
    left -= h;
    const a = (-k * (x - goal) - c * v) / m;
    v += a * h;            // 先更新速度（半隐式：稳定、不发散）
    x += v * h;
  }
  if (Math.abs(x - goal) <= tol && Math.abs(v) <= vTol) {
    return { pos: goal, vel: 0, done: true };
  }
  return { pos: x, vel: v, done: false };
}

/** 把整段弹簧跑完，返回 {frames, samples, overshoot}。
 *  samples 是每帧的位移完成度（0→1），单测用它验「不是线性缓动」；
 *  overshoot 是越过目标的最大幅度（临界阻尼应为 0 ⇒ 没有回弹彩蛋）。 */
export function springProfile(from, to, opts = {}) {
  const fps = Math.max(1, num(opts.fps, 60));
  const dt = 1000 / fps;
  let x = num(from);
  let v = num(opts.velocity, 0);
  const goal = num(to);
  const span = goal - x;
  const samples = [];
  let frames = 0;
  let overshoot = 0;
  while (frames < 600) {
    const s = springStep(x, v, goal, dt, opts);
    x = s.pos; v = s.vel; frames += 1;
    samples.push(span === 0 ? 1 : clamp((x - num(from)) / span, -2, 3));
    const beyond = span >= 0 ? x - goal : goal - x;
    if (beyond > overshoot) overshoot = beyond;
    if (s.done) break;
  }
  return { frames, samples, overshoot, pos: x };
}

/* ---- §5.2 吸附：规范位与边界 --------------------------------------------- */

/** 一排窗口宽度 + 间距 → 每个窗口的中心（带上坐标）与带的总宽。 */
export function slotCenters(widths, gapPx = 0) {
  const gap = Math.max(0, num(gapPx));
  const centers = [];
  let x = 0;
  let trackW = 0;
  for (let i = 0; i < widths.length; i += 1) {
    const w = Math.max(0, num(widths[i]));
    if (i > 0) x += gap;
    centers.push(x + w / 2);
    x += w;
    trackW = x;
  }
  return { centers, trackW };
}

/** 带可移的上下界。给了 centers 就以「每一扇的居中位」为准外扩：
 *  §5.1 要焦点窗永远停正中，那首窗与末窗也必须吸得到——带子在两端多出来的
 *  行程露的是壁纸（新窗从侧边推进去、不挤压旧窗，§5.1），不是空转。
 *  没给 centers（老参数形状）时退回「带比视口短才可正偏」的经典钳位。 */
function rangeFor(contentW, trackW, centers) {
  const free = num(contentW) - num(trackW);
  let lo = Math.min(0, free);
  let hi = Math.max(0, free);
  if (Array.isArray(centers)) {
    const mid = num(contentW) / 2;
    for (const c of centers) {
      const ideal = mid - num(c);
      if (ideal < lo) lo = ideal;
      if (ideal > hi) hi = ideal;
    }
  }
  return { lo, hi };
}

export function trackRange(contentW, trackW, centers) {
  return rangeFor(contentW, trackW, centers);
}

/** 第 index 个窗口的规范位：让它的中心落在带视口正中（两端也照样居得到）。 */
export function canonicalX(index, centers, contentW, trackW) {
  if (!centers || !centers.length) return 0;
  const i = clamp(Math.trunc(num(index)), 0, centers.length - 1);
  const { lo, hi } = rangeFor(contentW, trackW, centers);
  return clamp(num(contentW) / 2 - num(centers[i]), lo, hi);
}

/** 当前位置对应哪个窗口：中心离带视口正中最近的那个（并列取靠左的）。 */
export function snapIndex(x, centers, contentW, trackW) {
  if (!centers || !centers.length) return -1;
  const ref = num(contentW) / 2 - num(x);     // 带视口正中落在带上坐标哪里
  let best = 0;
  let bestD = Infinity;
  for (let i = 0; i < centers.length; i += 1) {
    const d = Math.abs(num(centers[i]) - ref);
    if (d < bestD - 1e-9) { bestD = d; best = i; }
  }
  return best;
}

/** 把任意位移钳进带的行程（拖拽期间也要用：不许把带拽出尽头留白）。
 *  传 centers 时行程与 canonicalX 同源——凡是吸得到的位置都拽得到。 */
export function clampX(x, contentW, trackW, centers) {
  const { lo, hi } = rangeFor(contentW, trackW, centers);
  return clamp(num(x), lo, hi);
}

/* ---- §5.2 降级：减弱动效 -------------------------------------------------- */

/** 系统开启减弱动效 ⇒ 关惯性与弹簧，改即时跳转。调用方照 mode 分支，
 *  instant 时不许再起 rAF。 */
export function jumpPlan(from, to, opts = {}) {
  const goal = num(to);
  if (opts.reducedMotion) return { mode: 'instant', from: num(from), to: goal };
  if (Math.abs(num(from) - goal) <= Math.max(0, num(opts.settlePx, SETTLE_PX))) {
    return { mode: 'instant', from: num(from), to: goal };
  }
  return { mode: 'spring', from: num(from), to: goal };
}

/** 抬手后的落点：先算惯性解析停点，再吸附到那一扇窗口的规范位。
 *  reducedMotion ⇒ 不做惯性，直接按当前位置所在侧吸附。
 *  布局只剩单窗占满（2026-12-05 用户口径「整个屏幕只有一个应用程序」），
 *  两窗并行那套 pairX/snapPair 已随之退役，这里不再收 opts.pair。 */
export function releasePlan(x, vel, centers, contentW, trackW, opts = {}) {
  if (!centers || !centers.length) {
    return { index: -1, target: 0, gliding: false, velocity: 0 };
  }
  const reduced = Boolean(opts.reducedMotion);
  const projected = reduced
    ? { pos: num(x) }
    : glideStop(x, vel, opts);
  const index = snapIndex(projected.pos, centers, contentW, trackW);
  return {
    index,
    target: canonicalX(index, centers, contentW, trackW),
    gliding: !reduced && Math.abs(num(vel)) > Math.max(0, num(opts.stopVelocity, GLIDE_STOP_V_PX_S)),
    velocity: reduced ? 0 : num(vel),
  };
}
