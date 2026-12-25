"""交接页和恢复确认的本地 UI 回归。模拟 HTTP，不接触用户项目。"""
import re
import shutil
import subprocess

import pytest

from test_web_v06 import WEB, run_console

HTML = (WEB / "handoff.html").read_text(encoding="utf-8")


def test_interrupted_project_links_to_preview():
    shell = (WEB / "app.html").read_text(encoding="utf-8")
    assert 'href="#handoff"' in shell and '/handoff?embed=1' in shell
    assert "innerHTML" not in HTML
    run_console("""
    const project = {project_id:'a"/b',status:"interrupted",roles:[]};
    const html = coProject(project);
    assert(html.includes('href="/#handoff?project=a%22%2Fb"'));
    assert(!html.includes('data-op="retry"'));
    assert(coProject({...project,status:"failed"}).includes('data-op="retry"'));
    """)


STUBS = """
const assert = require("node:assert/strict");
const window = globalThis, location = {search:"?embed=1&project=a%2Fb"};
const localStorage = {getItem: () => "en"}, matchMedia = () => ({matches:false});
class Element {
  constructor() { this.children = []; this.value = ""; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  setAttribute(name, val) { this[name] = val; }
  focus() {}
  get textContent() { return (this.own || "") + this.children.map(c => c.textContent).join(""); }
  set textContent(text) { this.own = text; this.children = []; }
}
const nodes = new Map(), writes = [], reads = [];
const document = { readyState:"loading", addEventListener(){}, createElement:() => new Element(),
  getElementById(id) { if (!nodes.has(id)) nodes.set(id,new Element()); return nodes.get(id); } };
const recovery = {revision:"version-1",keep:["verified"],rerun:["downstream"],issues:["问题"],
  tokens_used:13,token_budget:300,can_resume:true,can_redispatch:false};
const project = {project_id:"a/b",title:"<tag>",status:"interrupted",cwd:"work",summary:"<unsafe>",
  context:{root:"repo",head:"abcd",workspace:"xyz",kind:"git"},recovery,
  entries:[{seq:5,kind:"handoff",summary:"<note>",reason:"reason-1",actor:"console",state:"stale",
    root:"other",head:"eeee",receipt_state:"current",
    artifacts:[{path:"file",size:9,sha256:"hash",state:"missing"}]},
    {seq:4,kind:"decision",state:"unverified",summary:"decision-1"}]};
const other = {...project,project_id:"second",recovery:null};
let postError = "";
async function fetch(url, opts) {
  let data;
  if (opts.method === "POST") {
    writes.push({url,headers:opts.headers,body:JSON.parse(opts.body)});
    data = postError ? {error:postError} : {ok:true};
  } else {
    reads.push(url);
    data = url === "/api/handoffs" ? {projects:[other,project]} :
      url === "/api/collab/a%2Fb/handoff" ? project : other;
  }
  return {ok:!data.error,json:async () => JSON.parse(JSON.stringify(data))};
}
"""


def run_handoff(checks):
    if not shutil.which("node"):
        pytest.skip("控制台交互检查需要 Node.js")
    script, = re.findall(r"<script>(.*?)</script>", HTML, re.S)
    code = "\n".join([STUBS, (WEB / "i18n.js").read_text(encoding="utf-8"), script,
                      "(async () => { await new Promise(resolve => setImmediate(resolve));",
                      checks, "})().catch(err => { console.error(err); process.exitCode = 1; });"])
    result = subprocess.run(["node", "-"], input=code, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_handoff_timeline_drafts_and_append():
    run_handoff(r"""
    assert.deepEqual(reads,["/api/handoffs","/api/collab/a%2Fb/handoff"]);
    assert.equal(hf("title").textContent,"<tag>");
    assert.equal(hf("summary-state").textContent,"已过期");
    const text = hf("entries").textContent;
    for (const word of ["<note>","reason-1","other","eeee","有效","已过期","缺失","未验证","file","hash"])
      assert(text.includes(word),word);
    assert(text.indexOf("#5") < text.indexOf("#4"));
    assert.equal(I18N.t("未验证"),"Unverified");
    assert.equal(I18N.t("项目交接"),"Project handoff");
    const submit = () => hf("form").onsubmit({preventDefault(){}});
    hf("kind").value = "decision";
    hf("note").value = "  text  ";
    hf("reason").value = "  ";
    hf("form").oninput();
    assert(hf("reason").required);
    await submit();
    assert.equal(writes.length,0);
    hf("reason").value = "  because";
    for (const path of ["../out","D:\\file","f\n".repeat(11),"a".repeat(501)]) {
      hf("files").value = path;
      await submit();
      assert.equal(writes.length,0);
    }
    hf("files").value = "build/data.txt\r\n\n src/module.py";
    hf("form").oninput();
    await load("second");
    assert.equal(hf("note").value,"");
    assert(hf("recovery").hidden);
    await load("a/b");
    assert.equal(hf("note").value,"  text  ");
    await Promise.all([submit(),submit()]);
    assert.equal(writes.length,1);
    assert.equal(writes[0].url,"/api/collab/a%2Fb/handoff");
    assert.equal(writes[0].headers["X-AgentHub"],"1");
    assert.deepEqual(writes[0].body,{kind:"decision",summary:"text",reason:"because",
      artifacts:["build/data.txt","src/module.py"]});
    assert.equal(hf("note").value,"");
    hf("note").value = "next steps";
    await submit();
    assert.deepEqual(writes[1].body,{kind:"handoff",summary:"next steps",reason:"",artifacts:[]});
    """)


def test_recovery_requires_confirmation_and_fresh_revision():
    run_handoff("""
    assert(!hf("resume").disabled && hf("redispatch").disabled);
    assert(hf("roles").textContent.includes("downstream"));
    hf("redispatch").onclick();
    await hf("commit").onclick();
    assert.equal(writes.length,0);
    hf("resume").onclick();
    assert(!hf("confirm").hidden);
    hf("cancel").onclick();
    await hf("commit").onclick();
    assert.equal(writes.length,0);
    postError = "交接信息已变化，请刷新后重新核对";
    hf("resume").onclick();
    await hf("commit").onclick();
    assert.equal(writes[0].url,"/api/collab/a%2Fb/recover");
    assert.equal(writes[0].headers["X-AgentHub"],"1");
    assert.deepEqual(writes[0].body,{action:"resume",revision:"version-1"});
    assert(hf("resume").disabled && hf("redispatch").disabled);
    assert(hf("recovery-status").textContent.includes("Refresh"));
    hf("resume").onclick();
    await hf("commit").onclick();
    assert.equal(writes.length,1);
    postError = "";
    Object.assign(recovery,{can_resume:false,can_redispatch:true,revision:"version-2"});
    await hf("refresh").onclick();
    assert(!hf("redispatch").disabled && hf("resume").disabled);
    hf("redispatch").onclick();
    await load("second");
    await hf("commit").onclick();
    assert.equal(writes.length,1);
    await load("a/b");
    hf("redispatch").onclick();
    await Promise.all([hf("commit").onclick(),hf("commit").onclick()]);
    assert.equal(writes.length,2);
    assert.deepEqual(writes[1].body,{action:"redispatch",revision:"version-2"});
    """)
