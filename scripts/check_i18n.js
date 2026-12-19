// 漏翻检查（不进 pytest）：起带假 agent 的 AgentHub，造数据（写权限请求、运行中调用、待决定工单、授权…），
// 英文模式下打开各页面收集含中文的可见文本（translate="no" 子树除外），并核对中文模式下界面没被改动。
// 用法：node scripts/check_i18n.js      需要：playwright、python
const { chromium } = require('playwright');
const { spawn, execFileSync } = require('child_process');
const path = require('path');
const PORT = 8791, B = `http://127.0.0.1:${PORT}`;
const ROOT = path.resolve(__dirname, '..');
const sleep = ms => new Promise(r => setTimeout(r, ms));
let fails = 0;
const ok = (c, msg) => { console.log((c ? 'PASS ' : 'FAIL ') + msg); if (!c) fails++; };
const HAN = /[一-鿿]/;

// 页面内：收集含中文且不在 translate="no" 子树里的文本 / 属性
function collect() {
  const SKIP = '[translate="no"],.raw,script,style,noscript,pre.diff';
  const out = [];
  const w = document.createTreeWalker(document.documentElement, NodeFilter.SHOW_TEXT);
  for (let n; (n = w.nextNode());) {
    if (/[一-鿿]/.test(n.nodeValue) && !(n.parentElement && (n.parentElement.closest(SKIP) || n.parentElement.tagName === 'TEXTAREA'))) out.push('text: ' + n.nodeValue.trim());
  }
  document.querySelectorAll('*').forEach(el => {
    if (el.closest(SKIP)) return;
    for (const a of ['placeholder', 'title', 'aria-label']) { const v = el.getAttribute(a); if (v && /[一-鿿]/.test(v)) out.push(`${a}: ${v}`); }
    if (el.tagName === 'INPUT' && /button|submit/.test(el.type) && /[一-鿿]/.test(el.value)) out.push('value: ' + el.value);
  });
  if (/[一-鿿]/.test(document.title)) out.push('document.title: ' + document.title);
  if (document.documentElement.lang !== 'en') out.push('html lang is ' + document.documentElement.lang);
  return out;
}
// 页面内：用于中文模式对比的快照（数字归一，去掉会走的时间）
function snapshot() {
  const norm = s => s.replace(/\d+/g, 'N').replace(/\s+/g, ' ').trim();
  const attrs = [];
  document.querySelectorAll('[placeholder],[title],[aria-label]').forEach(el => ['placeholder', 'title', 'aria-label'].forEach(a => { if (el.hasAttribute(a)) attrs.push(a + '=' + norm(el.getAttribute(a))); }));
  return { text: norm(document.body.innerText), attrs: attrs.map(norm).sort(), title: norm(document.title), lang: document.documentElement.lang };
}

(async () => {
  const py = spawn('python3', [path.join(__dirname, 'i18n_harness.py'), String(PORT)], { stdio: 'inherit' });
  const cleanup = () => { try { py.kill(); } catch (e) {} };
  process.on('exit', cleanup);
  const b = await chromium.launch();
  try {
    for (let i = 0; i < 50; i++) { try { if ((await fetch(B + '/api/health')).ok) break; } catch (e) {} await sleep(300); }
    const mk = async lang => {
      const ctx = await b.newContext({ viewport: { width: 1400, height: 1000 } });
      if (lang === 'en') await ctx.addInitScript(() => localStorage.setItem('agenthub.lang', 'en'));
      return ctx;
    };
    const api = async (p, body, hdr) => (await fetch(B + p, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AgentHub': '1' }, body: JSON.stringify(body || {}) })).json();

    // ---- 造数据（职责/任务用英文）
    await api('/__test/main');
    const home = (await api('/__test/home')).home;
    await api('/api/grants', { platform: '*', path: home + '/proj2', hours: 4 });
    await api('/__test/call', { resp: 'Quick job', task: 'Say hi' });
    await api('/__test/call', { resp: 'Long running job', task: 'SLEEP now', cwd: 'proj2' });
    const w1 = await api('/__test/call', { resp: 'Edit training script', task: 'Change train.py', write: true, write_paths: ['src'], cwd: 'proj' });
    await api('/__test/ticket', { title: 'Alert needing a decision' });
    await api('/api/events', { kind: 'issue', title: 'Question one', body: 'why?', source: 'manual' });
    await api('/api/events', { kind: 'issue', title: 'Question one', body: 'why?', source: 'manual' });
    await api('/api/events', { kind: 'bug', title: 'Bug two', body: 'crash', source: 'script', project: 'demo' });
    await api('/api/events', { kind: 'change', title: 'Change three', body: 'WANT_CODE', source: 'agent', project: 'demo' });
    await sleep(6000);

    const VIEWS = ['/#decide', '/#collab', '/#flow', '/#tickets', '/#agents', '/#release', '/console', '/flow'];
    // ---- 英文模式
    const en = await mk('en'), p = await en.newPage();
    const errs = []; p.on('pageerror', e => errs.push(e.message)); p.on('console', m => { if (m.type() === 'error' && !/status of 400/.test(m.text())) errs.push('console: ' + m.text()); });
    const dialogs = []; p.on('dialog', d => { dialogs.push(d.message()); d.dismiss(); });
    const leftovers = {};
    const gather = async name => {
      for (const f of p.frames()) {
        let r; try { r = await f.evaluate(collect); } catch (e) { continue; }
        r.forEach(t => (leftovers[t] ||= new Set()).add(name + ' ' + (f === p.mainFrame() ? '' : new URL(f.url()).search)));
      }
    };
    for (const v of VIEWS) {
      await p.goto(B + v); await sleep(3500);
      await gather(v);
      const fr = p.frames().find(f => f !== p.mainFrame()) || p.mainFrame();
      // 悬停 data-tip，看 tooltip
      if (v === '/#flow' || v === '/flow') {
        const tips = await fr.$$('[data-tip]');
        for (const t of tips.slice(0, 25)) { try { await t.hover({ timeout: 800 }); await sleep(30); } catch (e) {} await gather(v + ' tip'); }
        const row = await fr.$('.flow'); if (row) { await row.click({ timeout: 1500 }).catch(() => {}); await sleep(2500); await gather(v + ' gantt'); }
        const tips2 = await fr.$$('.gbar'); for (const t of tips2.slice(0, 10)) { try { await t.hover({ timeout: 800 }); } catch (e) {} await gather(v + ' gbar'); }
      }
      if (v === '/#tickets') {
        const tr = await fr.$('tr.tk'); if (tr) { await tr.click({ timeout: 1500 }).catch(() => {}); await sleep(2500); await gather(v + ' detail'); }
      }
      if (v === '/#decide' || v === '/console') {
        // 授权表单出错 / 发布出错 / 推送二次确认 / 通知按钮
        const f2 = p.frames().find(f => f.url().includes('view=decide')) || p.mainFrame();
        if (await f2.$('#gd')) { await f2.fill('#gd', 'relative/path'); await f2.click('#grantform button[type=submit]'); await sleep(800); await gather(v + ' grant-err'); }
      }
      if (v === '/#release' || v === '/console') {
        const f3 = p.frames().find(f => f.url().includes('view=release')) || p.mainFrame();
        if (await f3.$('[data-rel]')) { await f3.click('[data-rel]'); await sleep(800); await gather(v + ' release-err'); await f3.click('[data-push]'); await sleep(300); await gather(v + ' push-armed'); }
      }
      if (v === '/#tickets' || v === '/console') {
        const f4 = p.frames().find(f => f.url().includes('view=tickets')) || p.mainFrame();
        if (await f4.$('#evform')) {
          await f4.fill('#evform [name=title]', 'Another question'); await f4.fill('#evform [name=body]', 'details');
          await f4.click('#evform button[type=submit]'); await sleep(800); await gather(v + ' submitted');
          await f4.fill('#evform [name=title]', 'Another question'); await f4.fill('#evform [name=body]', 'details');
          await f4.click('#evform button[type=submit]'); await sleep(800); await gather(v + ' dup');
        }
      }
    }
    // 取消调用的确认框文字
    {
      const f5 = (await p.goto(B + '/console'), await sleep(2500), p.mainFrame());
      if (await f5.$('[data-cancel]')) { await f5.click('[data-cancel]'); await sleep(300); }
    }
    // 写权限卡片按钮：只读运行 -> “已…”提示
    {
      await p.goto(B + '/console'); await sleep(2500);
      const card = await p.$(`.card.w[data-c="${w1.call_id}"]`);
      ok(!!card, 'write-permission card shown');
      if (card) { await card.$eval('button[data-w="readonly"]', el => el.click()); await sleep(250); await gather('write readonly msg'); }
    }
    dialogs.forEach(d => { if (HAN.test(d)) (leftovers['dialog: ' + d] ||= new Set()).add('dialog'); });
    console.log('dialogs:', dialogs);
    // 假 agent（tests/fake_agent.py）自己输出的中文，属于 agent 内容，不翻译
    const AGENT_OUT = /不是问题，已答复|要改 out\.txt|写了 out\.txt/;
    const keys = Object.keys(leftovers).filter(k => !AGENT_OUT.test(k));
    keys.forEach(k => console.log('  LEFT  ' + k + '   <= ' + [...leftovers[k]].join(' | ')));
    ok(keys.length === 0, `English mode: ${keys.length} untranslated Chinese strings remain`);
    ok(errs.length === 0, 'no pageerror/console error in English mode ' + errs.join('; '));
    await en.close();

    // ---- 中文模式 vs 原版（HEAD）页面：同一份数据，文字应一致（新增语言按钮除外）
    const orig = f => execFileSync('git', ['show', `HEAD:agenthub/web/${f}`], { cwd: ROOT, encoding: 'utf8', maxBuffer: 1 << 26 });
    const ORIG = { '/': orig('app.html'), '/console': orig('index.html'), '/flow': orig('flow.html') };
    const snaps = async useOrig => {
      const ctx = await mk('zh'), pg = await ctx.newPage(); const e2 = []; pg.on('pageerror', e => e2.push(e.message));
      if (useOrig) await pg.route(u => ['/', '/console', '/flow'].includes(new URL(u).pathname), r => r.fulfill({ contentType: 'text/html; charset=utf-8', body: ORIG[new URL(r.request().url()).pathname] }));
      const res = {};
      for (const v of VIEWS) {
        await pg.goto(B + v); await sleep(3500);
        res[v] = [];
        for (const f of pg.frames()) { try { const s = await f.evaluate(snapshot); res[v].push(s); } catch (e) {} }
      }
      await ctx.close(); return { res, e2 };
    };
    const neu = await snaps(false), old = await snaps(true);
    ok(neu.e2.length === 0, 'no pageerror in Chinese mode');
    for (const v of VIEWS) {
      const strip = s => ({ ...s, text: s.text.replace(/ ?English ?/g, ' ').replace(/\s+/g, ' ').trim(), attrs: s.attrs.filter(a => !/Switch to English/.test(a)) });
      const A = neu.res[v].map(strip), O = old.res[v].map(strip);
      const same = JSON.stringify(A) === JSON.stringify(O);
      ok(same, `Chinese mode identical to original: ${v}`);
      if (!same) { console.log('   frames', A.length, O.length); A.forEach((a, i) => { const o = O[i] || {}; if (a.text !== o.text) { let j = 0; while (j < a.text.length && a.text[j] === (o.text || '')[j]) j++; console.log('   diff at', j, '\n   new :', a.text.slice(Math.max(0, j - 60), j + 120), '\n   old :', (o.text || '').slice(Math.max(0, j - 60), j + 120)); } else { for (const k of ['attrs', 'title', 'lang']) if (JSON.stringify(a[k]) !== JSON.stringify(o[k])) console.log('   differs:', k, JSON.stringify(a[k]).slice(0, 300), '|', JSON.stringify(o[k]).slice(0, 300)); } }); }
    }

    // ---- 切换按钮
    const zc = await mk('zh'), zp = await zc.newPage();
    await zp.goto(B + '/#flow'); await sleep(2000);
    ok((await zp.innerText('#langbtn')) === 'English', 'button shows English in zh mode');
    await zp.click('#langbtn'); await sleep(2500);
    ok((await zp.evaluate(() => localStorage.getItem('agenthub.lang'))) === 'en', 'click saves en');
    ok((await zp.innerText('#langbtn')) === '中文' && (await zp.innerText('#nav')).includes('Work streams'), 'shell switched to English');
    const ifr = zp.frames().find(f => f !== zp.mainFrame());
    ok(ifr && (await ifr.evaluate(() => document.documentElement.lang)) === 'en', 'iframe switched to English');
    await zp.click('#langbtn'); await sleep(2500);
    ok((await zp.innerText('#nav')).includes('工作串'), 'switched back to Chinese');
    await zc.close();
  } catch (e) { console.log('ERROR', e); fails++; }
  await b.close(); cleanup();
  console.log(fails ? `\n${fails} check(s) failed` : '\nall checks passed');
  process.exit(fails ? 1 : 0);
})();
