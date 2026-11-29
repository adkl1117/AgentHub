// 界面（占位版）：负责的 agent 会做正式的 HUD 和各个画面。接口见 CONTRACT.md。
window.UI = {
  drawHUD(ctx, s) {
    ctx.fillStyle = "#cfe0ff"; ctx.font = "16px sans-serif"; ctx.textAlign = "left";
    ctx.fillText(`第 ${s.level + 1} 关  分数 ${s.score}  时间 ${Math.ceil(s.timeLeft)}  生命 ${s.lives}  已送 ${s.delivered}/${s.total}`, 16, 26);
  },
  drawScreen(ctx, name, s) {
    const text = { title: "星港快递 · 按空格开始", clear: "过关！按空格继续", over: "任务失败 · 按空格重来", win: "全部送达！按空格再玩一次" }[name];
    ctx.fillStyle = "rgba(0,0,0,.55)"; ctx.fillRect(0, 0, 960, 600);
    ctx.fillStyle = "#fff"; ctx.font = "32px sans-serif"; ctx.textAlign = "center"; ctx.fillText(text, 480, 300);
  },
};
