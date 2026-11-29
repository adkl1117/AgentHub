// 关卡（占位版，只有 1 关）：负责的 agent 会补到至少 5 关。接口见 CONTRACT.md。
window.LEVELS = [
  {
    name: "试飞",
    time: 90,
    shipStart: { x: 480, y: 300 },
    stations: [
      { id: "a", x: 120, y: 110, r: 34, color: "#4fa3ff", label: "蓝" },
      { id: "b", x: 840, y: 490, r: 34, color: "#ffb347", label: "橙" },
    ],
    parcels: [
      { x: 760, y: 140, to: "a" },
      { x: 200, y: 470, to: "b" },
    ],
    asteroids: [
      { x: 300, y: 300, r: 26, vx: 30, vy: 18, seed: 1 },
      { x: 660, y: 300, r: 30, vx: -24, vy: 22, seed: 2 },
    ],
  },
];
