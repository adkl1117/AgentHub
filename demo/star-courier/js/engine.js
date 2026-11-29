// 引擎（占位版）：能玩但很简陋。负责的 agent 会做完整的操控、碰撞和状态机。接口见 CONTRACT.md。
(function () {
  const W = 960, H = 600;
  const keys = {};
  let ctx = null, last = 0, t = 0;
  let S = null;

  function load(i, keep) {
    const L = window.LEVELS[i];
    S = {
      mode: keep ? keep.mode : "title", level: i, levelCount: window.LEVELS.length, levelName: L.name,
      score: keep ? keep.score : 0, lives: keep ? keep.lives : 3, timeLeft: L.time,
      ship: { x: L.shipStart.x, y: L.shipStart.y, vx: 0, vy: 0, a: 0 },
      parcels: L.parcels.map(p => ({ ...p })), asteroids: L.asteroids.map(a => ({ ...a })),
      stations: L.stations, cargo: null, delivered: 0, total: L.parcels.length,
    };
  }

  function step(dt) {
    t += dt;
    if (S.mode !== "playing") return;
    const sh = S.ship;
    if (keys.ArrowLeft || keys.a) sh.a -= 3 * dt;
    if (keys.ArrowRight || keys.d) sh.a += 3 * dt;
    if (keys.ArrowUp || keys.w) { sh.vx += Math.cos(sh.a) * 260 * dt; sh.vy += Math.sin(sh.a) * 260 * dt; }
    sh.x = (sh.x + sh.vx * dt + W) % W; sh.y = (sh.y + sh.vy * dt + H) % H;
    for (const a of S.asteroids) {
      a.x += a.vx * dt; a.y += a.vy * dt;
      if (a.x < a.r || a.x > W - a.r) a.vx *= -1;
      if (a.y < a.r || a.y > H - a.r) a.vy *= -1;
    }
    for (const p of S.parcels) {
      if (!S.cargo && !p.taken && Math.hypot(p.x - sh.x, p.y - sh.y) < 22) { p.taken = true; S.cargo = { to: p.to, color: S.stations.find(s => s.id === p.to).color }; }
    }
    if (S.cargo) {
      const st = S.stations.find(s => s.id === S.cargo.to);
      if (Math.hypot(st.x - sh.x, st.y - sh.y) < st.r + 8) { S.cargo = null; S.score += 100; S.delivered++; }
    }
    S.timeLeft -= dt;
    if (S.delivered === S.total) S.mode = S.level + 1 < window.LEVELS.length ? "clear" : "win";
    else if (S.timeLeft <= 0) S.mode = "over";
  }

  function draw() {
    Art.drawBackground(ctx, W, H, t);
    for (const s of S.stations) Art.drawStation(ctx, s.x, s.y, s.r, s.color, s.label);
    for (const p of S.parcels) if (!p.taken) Art.drawParcel(ctx, p.x, p.y, S.stations.find(s => s.id === p.to).color, t);
    for (const a of S.asteroids) Art.drawAsteroid(ctx, a.x, a.y, a.r, a.seed || 0);
    Art.drawShip(ctx, S.ship.x, S.ship.y, S.ship.a, !!(keys.ArrowUp || keys.w));
    UI.drawHUD(ctx, S);
    if (S.mode !== "playing") UI.drawScreen(ctx, S.mode, S);
  }

  function frame(now) {
    const dt = Math.min(0.05, (now - (last || now)) / 1000); last = now;
    step(dt); draw();
    requestAnimationFrame(frame);
  }

  function onKey(e, down) {
    keys[e.key.length === 1 ? e.key.toLowerCase() : e.key] = down;
    if (down && e.key === " ") {
      if (S.mode === "title") S.mode = "playing";
      else if (S.mode === "clear") { load(S.level + 1, { ...S, mode: "playing" }); }
      else if (S.mode === "over" || S.mode === "win") { load(0); S.mode = "playing"; }
    }
  }

  window.Game = {
    start(canvas) {
      ctx = canvas.getContext("2d");
      load(0);
      window.addEventListener("keydown", e => onKey(e, true));
      window.addEventListener("keyup", e => onKey(e, false));
      requestAnimationFrame(frame);
    },
    step(dt) { step(dt); if (ctx) draw(); },
    state() { return S; },
  };
})();
