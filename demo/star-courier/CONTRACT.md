# 模块接口约定（所有 agent 必须遵守）

四个脚本按 art → levels → ui → engine 的顺序用普通 `<script>` 加载，全部挂在 `window` 上，不用 import/export，不依赖任何外部库或图片、字体、网络资源。画布固定 960×600。

**只改分配给你的那个文件**，不要改 index.html、CONTRACT.md、checks/ 和别人的文件。需要别人配合时，在你的文件里用合理的默认值兜底。

## Art（js/art.js）

```js
window.Art = {
  drawBackground(ctx, w, h, t) {},          // t：秒，可做星空缓动
  drawShip(ctx, x, y, angle, thrusting) {},  // angle：弧度，0 朝右；thrusting：是否在喷火
  drawAsteroid(ctx, x, y, r, seed) {},       // seed：整数，用来决定形状，同一 seed 形状要稳定
  drawStation(ctx, x, y, r, color, label) {},// color：CSS 颜色；label：一两个字
  drawParcel(ctx, x, y, color, t) {},        // 包裹颜色 = 目的站颜色
};
```

## Levels（js/levels.js）

```js
window.LEVELS = [   // 至少 5 关，难度递增
  {
    name: "第一关的名字",
    time: 90,                                   // 秒
    shipStart: { x: 480, y: 300 },
    stations: [{ id: "a", x: 120, y: 100, r: 34, color: "#4fa3ff", label: "蓝" }],
    parcels: [{ x: 600, y: 420, to: "a" }],     // to = 站点 id
    asteroids: [{ x: 300, y: 200, r: 26, vx: 20, vy: -10, seed: 1 }], // 速度单位：像素/秒，碰到边缘反弹
  },
];
```

坐标都在 960×600 内，站点、包裹、出生点之间不能重叠，出生点离小行星至少 120 像素。

## UI（js/ui.js）

```js
window.UI = {
  // state = { level, levelCount, levelName, score, timeLeft, cargo, lives, delivered, total }
  // cargo：null 或 { to, color }
  drawHUD(ctx, state) {},
  // name: "title" | "clear" | "over" | "win"
  drawScreen(ctx, name, state) {},
};
```

## Engine（js/engine.js）

```js
window.Game = {
  start(canvas) {},  // 绑定键盘，开始 requestAnimationFrame 循环
  step(dt) {},       // 推进 dt 秒（测试也会直接调用它）
  state() {},        // 返回当前状态对象（至少包含 UI 需要的字段和 mode）
};
```

- 状态机：title → playing → clear → playing（下一关）…… → win；撞毁 3 次或超时 → over；在 title/clear/over/win 按空格继续或重开。
- 飞船有惯性和最高速度，出屏幕从另一边出现。一次只能带一个包裹，靠近包裹自动拾取，靠近对应颜色站点自动投递（+100 分，剩余时间转换成过关奖励）。
- 撞到小行星：扣一条命，回到出生点，短暂无敌。
- 只通过 Art、UI、LEVELS 画图和取数据。
