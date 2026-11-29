// 用 Node 在无浏览器环境里跑一遍游戏：加载四个模块、检查接口、按键玩几百帧。
// 用法：node checks/smoke.js   （checks/check_game.py 会在装了 Node 时自动调用）
const fs = require("fs"), path = require("path"), vm = require("vm");
const root = path.resolve(__dirname, "..");
const fail = m => { console.error("FAIL: " + m); process.exit(1); };

const noop = () => {};
const ctx = new Proxy({}, {
  get: (o, k) => k in o ? o[k] : (k === "measureText" ? () => ({ width: 10 }) :
    k === "createLinearGradient" || k === "createRadialGradient" ? () => ({ addColorStop: noop }) : noop),
  set: (o, k, v) => { o[k] = v; return true; },
});
const listeners = {};
let rafCb = null;
const win = {
  addEventListener: (k, f) => (listeners[k] ||= []).push(f), removeEventListener: noop,
  requestAnimationFrame: f => { rafCb = f; return 1; }, cancelAnimationFrame: noop,
  performance: { now: () => Date.now() }, Math, Date, console, innerWidth: 960, innerHeight: 600,
  document: { addEventListener: (k, f) => (listeners[k] ||= []).push(f), getElementById: () => null, createElement: () => ({ getContext: () => ctx }) },
  AudioContext: undefined, localStorage: { getItem: () => null, setItem: noop },
};
win.window = win; win.globalThis = win; win.self = win;
const sandbox = vm.createContext(win);
for (const f of ["art", "levels", "ui", "engine"]) {
  const file = path.join(root, "js", f + ".js");
  try { vm.runInContext(fs.readFileSync(file, "utf8"), sandbox, { filename: file }); }
  catch (e) { fail(`加载 js/${f}.js 出错：${e.stack || e}`); }
}
const { Art, LEVELS, UI, Game } = win;
for (const [o, n, fns] of [[Art, "Art", ["drawBackground", "drawShip", "drawAsteroid", "drawStation", "drawParcel"]],
                           [UI, "UI", ["drawHUD", "drawScreen"]], [Game, "Game", ["start", "step", "state"]]]) {
  if (!o) fail(`window.${n} 不存在`);
  for (const k of fns) if (typeof o[k] !== "function") fail(`${n}.${k} 不是函数`);
}
if (!Array.isArray(LEVELS) || LEVELS.length < 1) fail("LEVELS 必须是非空数组");
LEVELS.forEach((L, i) => {
  const ids = new Set((L.stations || []).map(s => s.id));
  if (!L.name || !(L.time > 0) || !L.shipStart) fail(`第 ${i + 1} 关缺少 name/time/shipStart`);
  if (!(L.parcels || []).length) fail(`第 ${i + 1} 关没有包裹`);
  for (const p of L.parcels) if (!ids.has(p.to)) fail(`第 ${i + 1} 关有包裹送往不存在的站点 ${p.to}`);
  for (const o of [L.shipStart, ...L.stations, ...L.parcels, ...(L.asteroids || [])])
    if (!(o.x >= 0 && o.x <= 960 && o.y >= 0 && o.y <= 600)) fail(`第 ${i + 1} 关有坐标超出 960×600`);
});
// 每个美术和界面函数都调一次
Art.drawBackground(ctx, 960, 600, 1); Art.drawShip(ctx, 1, 2, 0.5, true); Art.drawAsteroid(ctx, 1, 2, 20, 3);
Art.drawStation(ctx, 1, 2, 30, "#4fa3ff", "蓝"); Art.drawParcel(ctx, 1, 2, "#4fa3ff", 1);
const st = { level: 0, levelCount: LEVELS.length, levelName: "x", score: 0, timeLeft: 10, cargo: { to: "a", color: "#fff" }, lives: 3, delivered: 0, total: 1 };
UI.drawHUD(ctx, st); for (const n of ["title", "clear", "over", "win"]) UI.drawScreen(ctx, n, st);
// 开始游戏并按键跑 600 帧
Game.start({ getContext: () => ctx, width: 960, height: 600 });
const key = (type, k) => (listeners[type] || []).forEach(f => f({ key: k, code: k, preventDefault: noop }));
if (!Game.state() || Game.state().mode !== "title") fail("开始后应该处在 title 状态");
key("keydown", " "); key("keyup", " ");
if (Game.state().mode !== "playing") fail("在 title 按空格后应进入 playing");
key("keydown", "ArrowUp");
for (let i = 0; i < 600; i++) { if (i % 50 === 0) key(i % 100 ? "keyup" : "keydown", "ArrowLeft"); Game.step(1 / 60); }
const s = Game.state();
for (const k of ["mode", "score", "timeLeft", "lives"]) if (!(k in s)) fail(`Game.state() 缺少字段 ${k}`);
if (rafCb) rafCb(16);
console.log(`OK：${LEVELS.length} 关，跑了 600 帧，当前 ${s.mode}，分数 ${s.score}`);
