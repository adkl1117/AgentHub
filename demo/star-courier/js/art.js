// 美术（占位版）：负责的 agent 会把它换成正式的矢量美术。接口见 CONTRACT.md。
window.Art = {
  drawBackground(ctx, w, h, t) {
    ctx.fillStyle = "#060d1f";
    ctx.fillRect(0, 0, w, h);
  },
  drawShip(ctx, x, y, angle, thrusting) {
    ctx.save(); ctx.translate(x, y); ctx.rotate(angle);
    ctx.fillStyle = "#e6eefa";
    ctx.beginPath(); ctx.moveTo(14, 0); ctx.lineTo(-10, 9); ctx.lineTo(-10, -9); ctx.closePath(); ctx.fill();
    ctx.restore();
  },
  drawAsteroid(ctx, x, y, r, seed) {
    ctx.fillStyle = "#6b7280"; ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill();
  },
  drawStation(ctx, x, y, r, color, label) {
    ctx.strokeStyle = color; ctx.lineWidth = 3; ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.stroke();
    ctx.fillStyle = color; ctx.font = "14px sans-serif"; ctx.textAlign = "center"; ctx.fillText(label, x, y + 5);
  },
  drawParcel(ctx, x, y, color, t) {
    ctx.fillStyle = color; ctx.fillRect(x - 7, y - 7, 14, 14);
  },
};
