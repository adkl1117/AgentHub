"""工程计算页的接口、草稿、并发刷新和任务操作。所有网络请求由内存替身响应。"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


WEB = Path(__file__).resolve().parents[1] / "agenthub" / "web"
HTML = (WEB / "engineering.html").read_text(encoding="utf-8")


def test_engineering_navigation_and_defaults():
    shell = (WEB / "app.html").read_text(encoding="utf-8")
    assert 'href="#engineering"' in shell and '/engineering?embed=1' in shell
    assert "innerHTML" not in HTML
    assert re.search(r'id="eng-project"[^>]+list="eng-projects"[^>]+maxlength="80"', HTML)
    for key, value in {"length": 1000, "area": 100, "young": 200000, "force": 1000}.items():
        assert re.search(fr'id="eng-{key}"[^>]+value="{value}" required', HTML)
    for key, high, value in [("threads", 4, 1), ("timeout", 3600, 120), ("priority", 9, 5)]:
        assert re.search(fr'id="eng-{key}"[^>]+min="1" max="{high}" value="{value}" required', HTML)


STUBS = """
const assert = require("node:assert/strict"), window = globalThis, location = {search:"?embed=1"};
const localStorage = {getItem: () => "en"}, nodes = new Map(), writes = [], reads = [];
let timer;
function setInterval(callback) {timer = callback;}
class Element {
  constructor() {this.children=[]; this.value=""; this.dataset={}; this.scrollTop=0;}
  append(...items) {this.children.push(...items);}
  replaceChildren(...items) {this.children=items;}
  setAttribute(name,val) {this[name]=val;}
  reportValidity() {return true;}
  focus() {}
  scrollIntoView() {}
  get textContent() {return (this.own || "") + this.children.map(c=>c.textContent).join("");}
  set textContent(value) {this.own=value; this.children=[];}
}
const document = { readyState:"loading", addEventListener(){}, createElement:()=>new Element(),
  getElementById(id) {if(!nodes.has(id)) nodes.set(id,new Element()); return nodes.get(id);} };
const input = {length:1000,area:100,young:200000,force:1000};
for (const [k,v] of Object.entries({...input,threads:1,timeout:120,priority:5}))
  document.getElementById("eng-"+k).valueAsNumber=v;
const first = {id:"a/b",project:"<project>",engine:"python",status:"done",params:input,value:.05,
  version:"Python 3",folder:"<folder>",log:"<script>unsafe",priority:5,timeout_sec:120,threads:1,attempt:1};
const second = {...first,id:"second",status:"failed",value:null,error:"<error>",log:"second log"};
const dashboard = {engines:{python:{available:true,label:"Python",executable:"/py"},
  matlab:{available:false,label:"MATLAB",reason:"<missing>"},kratos:{available:true,label:"Kratos"}},
  jobs:[first,second],limits:{threads:4,parallel:2}};
let rejectPost="", holdFirst=false, release;
const studies=[];
async function fetch(url,opts) {
  const path = url.slice("/api/engineering".length);
  let data;
  if(opts.method==="POST") {
    const body=JSON.parse(opts.body);
    writes.push({url,headers:opts.headers,body});
    if(rejectPost) data={error:rejectPost};
    else if(url==="/api/studies") {
      data={...body,id:"study/1",jobs:[],total:4,accepted:0,status:"running"};
      studies.unshift(data);
    }
    else if(path.endsWith("/retry")) {
      const previous=dashboard.jobs.find(j=>j.id===decodeURIComponent(path.split("/")[1]));
      previous.can_retry=false;
      data={...previous,id:"retry-2",attempt:previous.attempt+1,status:"queued",accepted:null};
      dashboard.jobs.unshift(data);
      if (previous.study_id) studies[0].jobs.push(data);
    }
    else if(path.endsWith("/cancel")) {first.status="cancelled"; data={ok:true};}
    else {data={...first,...body,id:"created",status:"queued"}; dashboard.jobs.unshift(data);}
  } else {
    reads.push(url);
    if(holdFirst && path==="/a%2Fb") await new Promise(resolve=>{release=resolve;});
    if(url==="/api/studies") data={studies};
    else if(url.startsWith("/api/studies/")) data=studies.find(s=>s.id===decodeURIComponent(url.split("/")[3]));
    else data=path ? dashboard.jobs.find(j=>j.id===decodeURIComponent(path.slice(1))) : dashboard;
  }
  return {ok:true,json:async()=>JSON.parse(JSON.stringify(data))};
}
const flush = () => new Promise(resolve=>setImmediate(resolve));
"""


def run_engineering(checks):
    if not shutil.which("node"):
        pytest.skip("控制台交互检查需要 Node.js")
    script, = re.findall(r"<script>(.*?)</script>", HTML, re.S)
    code = "\n".join([STUBS, (WEB / "i18n.js").read_text(encoding="utf-8"), script,
                      "(async () => { await flush();", checks,
                      "})().catch(err => { console.error(err); process.exitCode = 1; });"])
    result = subprocess.run(["node", "-"], input=code, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_submit_and_refresh_keep_inputs():
    run_engineering("""
    assert.equal(I18N.t("工程计算"),"Engineering");
    assert.equal(eng("estimate").textContent,"0.05 mm");
    assert.equal(eng("engine").value,"python");
    assert(eng("engine").children[1].disabled);
    assert(eng("engines").textContent.includes("<missing>"));
    assert.equal(eng("projects").children.length,1);
    assert.equal(eng("projects").children[0].value,"<project>");
    const submit = () => eng("form").onsubmit({preventDefault(){}});
    eng("project").value="  ";
    await submit();
    eng("project").value="  bar study ";
    eng("engine").value="matlab";
    await submit();
    eng("engine").value="kratos";
    eng("force").valueAsNumber=0;
    await submit();
    assert.equal(writes.length,0);
    eng("force").valueAsNumber=250;
    eng("form").oninput();
    assert.equal(eng("estimate").textContent,"0.0125 mm");
    dashboard.engines.python.label="Python 3";
    timer();
    await flush();
    assert.equal(eng("project").value,"  bar study ");
    assert.equal(eng("engine").value,"kratos");
    assert.equal(eng("force").valueAsNumber,250);
    rejectPost="<bad input>";
    await submit();
    assert.equal(eng("message").textContent,"<bad input>");
    rejectPost="";
    await Promise.all([submit(),submit()]);
    assert.equal(writes.length,2);
    assert.equal(writes[1].url,"/api/engineering");
    assert.equal(writes[1].headers["X-AgentHub"],"1");
    assert.deepEqual(writes[1].body,{project:"bar study",engine:"kratos",params:{...input,force:250},
      priority:5,timeout_sec:120,threads:1});
    assert.equal(reads.at(-1),"/api/engineering/created");
    """)


def test_selected_job_logs_errors_and_cancellation():
    run_engineering("""
    assert.equal(reads.at(-1),"/api/engineering/a%2Fb");
    assert.equal(eng("value").textContent,"0.05 mm");
    assert(eng("info").textContent.includes("Python 3"));
    assert(eng("info").textContent.includes("<folder>"));
    assert.equal(eng("log").textContent,"<script>unsafe");
    assert(eng("cancel").hidden);
    holdFirst=true;
    const old=showJob(first.id);
    await eng("jobs").children[1].onclick();
    release();
    await old;
    holdFirst=false;
    assert.equal(eng("error").textContent,"<error>");
    assert.equal(eng("log").textContent,"second log");
    assert.equal(eng("value").textContent,"—");
    first.status="running";
    await showJob(first.id);
    assert(!eng("cancel").hidden);
    await eng("cancel").onclick();
    assert.equal(writes.length,0);
    await showJob(second.id);
    await showJob(first.id);
    await eng("cancel").onclick();
    assert.equal(writes.length,0);
    await Promise.all([eng("cancel").onclick(),eng("cancel").onclick()]);
    assert.equal(writes.length,1);
    assert.equal(writes[0].url,"/api/engineering/a%2Fb/cancel");
    assert.equal(writes[0].headers["X-AgentHub"],"1");
    assert(eng("cancel").hidden);
    """)
