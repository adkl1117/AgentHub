"""运行控制台原脚本，用内存中的 DOM 和 HTTP 替身验证操作，不访问实际实例。"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


WEB = Path(__file__).resolve().parents[1] / "agenthub" / "web"
HTML = (WEB / "index.html").read_text(encoding="utf-8")


def test_console_views_and_policy_defaults():
    shell = (WEB / "app.html").read_text(encoding="utf-8")
    for view in ("quality", "collab"):
        assert f'href="#{view}"' in shell
        assert f'/console?embed=1&view={view}"' in shell
        assert f'data-view="{view}"' in HTML
    assert '<option value="balanced" selected>' in HTML
    assert '<option value="medium" selected>' in HTML
    assert re.search(r'id="co-limit"[^>]+min="1" max="5"[^>]+value="3"', HTML)
    assert re.search(r'id="co-budget"[^>]+min="0"[^>]+value="0"', HTML)
    assert 'id="co-reuse" checked' in HTML
    review = re.search(r'<input[^>]*id="co-node-review"[^>]*>', HTML)
    assert review and 'type="checkbox"' in review[0] and 'checked' not in review[0]
    assert '<option value="30" selected>' in HTML


STUBS = """
const assert = require("node:assert/strict");
const window = globalThis, location = { search: "" }, localStorage = { getItem: () => "en" };
const nodes = new Map(), writes = [], reads = [];
const node = () => ({
  value: "", handlers: {}, dataset: {}, elements: {},
  classList: { contains: () => true },
  reportValidity: () => true, focus() {}, querySelectorAll: () => [],
  querySelector(sel) { return this[sel] ??= node(); },
  addEventListener(name, fn) { this.handlers[name] = fn; }
});
const document = { readyState: "loading", addEventListener() {},
  getElementById(id) { if (!nodes.has(id)) nodes.set(id, node()); return nodes.get(id); }
};
function FormData(form) {
  return Object.entries(form.elements).map(([name, el]) => [name, el.value]);
}
let reply = {};
async function fetch(url, opts = {}) {
  if (opts.method === "POST") writes.push({url, headers: opts.headers, body: JSON.parse(opts.body)});
  else reads.push(url);
  return {ok:true, json:async () => reply};
}
function setInterval() {}
"""


def run_console(checks):
    if not shutil.which("node"):
        pytest.skip("控制台交互检查需要 Node.js")
    scripts = re.findall(r"<script>(.*?)</script>", HTML, re.S)
    code = "\n".join([STUBS, (WEB / "i18n.js").read_text(encoding="utf-8"), *scripts,
                      "tick = async () => {};", "(async () => {", checks,
                      "})().catch(err => { console.error(err); process.exitCode = 1; });"])
    result = subprocess.run(["node", "-"], input=code, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_quality_filter_drafts_and_acceptance():
    run_console(r"""
    assert.equal(I18N.t("评测与验收"), "Quality & acceptance");
    assert(!reads.some(url => url.includes("/quality")));
    document.getElementById("quality").classList.contains = () => false;
    qa("days").value = "7";
    const row = {call_id:"a/b", status:"done", decision:"pending", summary:"<b>unsafe</b>"};
    reply = {summary:{first_pass_rate:.5}, groups:[{model:"<img>",tokens_per_accepted:null}],
      recent:[row,{call_id:"other",status:"failed"}]};
    await loadQuality();
    assert.equal(reads.at(-1), "/api/quality?days=7");
    assert.match(qa("stats").innerHTML, /50%/);
    assert.match(qa("groups").innerHTML, /&lt;img&gt;/);
    const list = qa("recent");
    assert(!list.innerHTML.includes("<b>unsafe"));
    assert.equal(list.innerHTML.match(/<form/g).length, 1);
    const f = node();
    f.dataset.call = row.call_id;
    f.elements = {decision:{value:"rejected"}, note:node()};
    const save = () => list.handlers.submit({preventDefault(){},target:f});
    await save();
    assert.equal(writes.length,0);
    f.elements.note.value = "  </textarea><img>  ";
    list.handlers.input({target:{form:f}});
    qa("pending").checked = true;
    qa("pending").onchange();
    assert(!list.innerHTML.includes("other"));
    assert.match(list.innerHTML,/&lt;\/textarea&gt;&lt;img&gt;/);
    await save();
    assert.equal(writes[0].url,"/api/calls/a%2Fb/acceptance");
    assert.equal(writes[0].headers["X-AgentHub"],"1");
    assert.deepEqual(writes[0].body,{decision:"rejected",note:"</textarea><img>"});
    assert.equal(reads.filter(url => url.includes("/quality")).length, 2);
    assert(!qaDrafts.has(row.call_id));
    """)


def test_preview_matches_dispatch_and_budget_pause():
    run_console("""
    assert.equal(I18N.t("预览调度"), "Preview schedule");
    const policy = {mode:"performance",complexity:"complex",max_concurrent:5,token_budget:1234,reuse_session:false};
    coForm.elements = {title:{value:"Test"},goal:{value:"Check"},cwd:node()};
    coForm.elements.cwd.value = " /work ";
    coJSON.value = '[{"name":"check"}]';
    co("mode").value = policy.mode;
    co("complexity").value = policy.complexity;
    co("limit").valueAsNumber = policy.max_concurrent;
    co("budget").valueAsNumber = policy.token_budget;
    co("reuse").checked = false;
    reply = {...policy,concurrency:1,model:"<img>",reasons:["<b>unsafe"]};
    await co("simulate").onclick();
    assert.equal(writes.length,1);
    assert.equal(writes[0].url,"/api/collab/preview");
    assert.deepEqual(writes[0].body.policy,policy);
    assert.equal(writes[0].body.cwd,"/work");
    assert.match(co("plan").innerHTML,/&lt;b&gt;unsafe/);
    assert(!co("plan").innerHTML.includes("<img>"));
    await submitProject(false);
    assert.equal(writes[1].url,"/api/collab");
    assert.deepEqual(writes[0].body,writes[1].body);
    const role = {name:"Check",status:"need_human",scope_violations:["<path>"],encoding_issues:["bad.py"],
      call_ids:["a","b"],tokens:345,missing_tokens:1};
    const paused = coProject({status:"need_human",roles:[role],
      plan:{...reply,tokens_used:1345,budget_blocked:true}});
    assert.match(paused,/data-op="budget"/);
    assert.match(paused,/min="1346"/);
    assert.match(paused,/&lt;path&gt;/);
    assert.match(paused,/bad.py/);
    assert.match(paused,/a → b/);
    assert.match(paused,/345 token/);
    assert.doesNotMatch(paused,/data-op="(retry|rework|accept)"/);
    assert.match(coProject({status:"need_human",roles:[role]}),/data-op="retry"/);
    const project = node(), btn = node();
    project.dataset.id = "p1";
    btn.dataset.op = "budget";
    btn.closest = sel => sel === "[data-op]" ? btn : sel === ".co-project" ? project : null;
    const field = project.querySelector(".co-budget input");
    field.checkValidity = () => field.valueAsNumber > 1345;
    const resume = () => document.getElementById("collab").handlers.click({target:btn});
    field.valueAsNumber = 1345;
    await resume();
    assert.equal(writes.length,2);
    field.valueAsNumber = 2000;
    await resume();
    assert.equal(writes[2].url,"/api/collab/p1/budget");
    assert.deepEqual(writes[2].body,{token_budget:2000});
    for (const w of writes) assert.equal(w.headers["X-AgentHub"],"1");
    """)


def test_optional_node_reviews_preview_and_approval_gate():
    run_console("""
    assert.equal(I18N.t("逐节点审查"), "Review each node");
    for (const reason of ["节点审查无法识别执行者的推理强度 'bad'","退回须提供连续编号的具体建议",
      "执行者没有逐条回应并说明采纳或拒绝的理由","实际审查强度与计划不符","两轮审查结束，审查者未放行"])
      assert.doesNotMatch(I18N.t(reason),/[一-龥]/);
    coForm.elements = {title:{value:"Project"},goal:{value:"Test"},cwd:node()};
    coForm.elements.cwd.value = " /work ";
    coJSON.value = '[{"name":"build"}]';
    co("budget").valueAsNumber = 0;
    co("node-review").checked = true;
    reply = {node_review:true,roles:[{name:"review",review_of:"<build>",effort:"xhigh"}]};
    await co("simulate").onclick();
    assert.equal(writes[0].body.policy.node_review,true);
    assert.match(co("plan").innerHTML,/审查目标/);
    assert.match(co("plan").innerHTML,/&lt;build&gt;/);
    assert.match(co("plan").innerHTML,/xhigh/);
    await submitProject(false);
    assert.deepEqual(writes[1].body,writes[0].body);

    const reviewer = {name:"review",review_of:"build",status:"need_human",review_history:[
      {round:1,verdict:"changes",feedback:"<unsafe>",effort:"high",call_id:"first",
      target_call_id:"task1",response_call_id:"task2",responses:[
        {id:1,decision:"accept",reason:"fixed"},
        {id:2,decision:"reject",reason:"<script>unsafe"}]},
      {round:2,verdict:"invalid",feedback:"Missing verdict",effort:"xhigh",call_id:"second",responses:[]}
    ]};
    const project = {status:"need_human",roles:[{name:"build",status:"done"},reviewer],plan:{node_review:true}};
    const gate = coProject(project);
    for (const text of ["first","second","task1","task2","high","xhigh","采纳意见","拒绝意见","fixed","无有效结论",
      "&lt;unsafe&gt;","&lt;script&gt;unsafe","节点未获审查者放行"]) assert(gate.includes(text), text);
    assert.doesNotMatch(gate,/<script>|<unsafe>|data-op="(retry|rework|accept|budget)"|<textarea/);
    assert.match(gate,/data-op="cancel"/);
    project.plan.budget_blocked = true;
    project.plan.token_budget = project.plan.tokens_used = 20;
    const budget = coProject(project);
    assert.match(budget,/data-op="budget"/);
    assert.doesNotMatch(budget,/data-op="(retry|rework|accept)"/);
    project.roles[0].review_block = "<reason>";
    for (const status of ["need_human","failed","interrupted"]) {
      project.status = status;
      const blocked = coProject(project);
      assert.match(blocked,/&lt;reason&gt;/);
      assert.deepEqual(blocked.match(/data-op="[^"]+"/g), ['data-op="cancel"']);
    }
    delete project.roles[0].review_block;
    project.plan.budget_blocked = false;
    project.status = "failed";
    assert.match(coProject(project),/data-op="retry"/);
    project.status = "done";
    reviewer.status = "done";
    reviewer.review_history[1].verdict = "pass";
    assert.match(coProject(project),/st-pass/);
    assert.doesNotMatch(coProject(project),/data-op=/);
    """)
