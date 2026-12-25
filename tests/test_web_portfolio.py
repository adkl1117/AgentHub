"""Portfolio UI tests against an isolated in-memory API."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


WEB = Path(__file__).resolve().parents[1] / "agenthub" / "web"
HTML = (WEB / "portfolio.html").read_text(encoding="utf-8")


def test_portfolio_markup():
    assert "innerHTML" not in HTML
    assert 'id="port-project" list="port-options" maxlength="80"' in HTML
    for field, low, high in (("priority", 1, 9), ("threads", 1, 4), ("budget", 0, 10**9)):
        assert f'id="port-{field}" min="{low}" max="{high}"' in HTML
    assert "python -m agenthub.backup --help" in HTML and "download=" not in HTML
    assert "@media (max-width:650px)" in HTML


STUB = """
const assert=require("node:assert/strict"),window=globalThis,location={search:"?embed=1"};
const localStorage={getItem:()=>"en"}, nodes=new Map(), posts=[];
let tick,fail="",release,delay=false;
function setInterval(cb){tick=cb;}
class Node {
  constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.scrollTop=0;this.value="";}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  get textContent(){return String(this.own ?? "")+this.children.map(c=>c.textContent ?? c).join("");}
  set textContent(value){this.own=value;this.children=[];}
  get valueAsNumber(){return Number(this.value);}
  reportValidity(){return true;}
  focus(){}
  scrollIntoView(){}
}
const document={readyState:"loading",addEventListener(){},querySelectorAll:()=>[],
  createElement:tag=>new Node(tag),getElementById(id){
    if(!nodes.has(id)) nodes.set(id,new Node(id));return nodes.get(id);
  }};
const project={project:"<project>",priority:7,threads:2,budget:0,reserved:240,used:1.75,
               queued:3,running:1,blocked:2,done:8,failed:1};
const page={generated_at:1,limits:{parallel:2,threads:4,agents:5},projects:[project],
  collab:[{project_id:"p",title:"<title>",status:"running",priority:4,
           tokens_used:5000,token_budget:10000,missing_tokens:2}],
  deliveries:[{kind:"role",project:"<title>",status:"delivery",id:"a",at:1,summary:"<script>alert(1)"}],
  report:{path:"<path>",error:"<error>",interval_sec:300}};
async function fetch(url,options){
  if(options.method==="POST"){
    const body=JSON.parse(options.body);
    posts.push({url,headers:options.headers,body});
    return {ok:!fail,json:async()=>fail?{error:fail}:{ok:true}};
  }
  assert.equal(url,"/api/portfolio");
  const response=JSON.parse(JSON.stringify(page));
  if(delay) await new Promise(resolve=>{release=resolve;});
  return {ok:true,json:async()=>response};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const submit=()=>port("form").onsubmit({preventDefault(){}});
"""


def run_ui(checks):
    if not shutil.which("node"):
        pytest.skip("控制台交互检查需要 Node.js")
    script, = re.findall(r"<script>(.*?)</script>", HTML, re.S)
    code = "\n".join([STUB, (WEB / "i18n.js").read_text(encoding="utf-8"), script,
                      "(async()=>{await flush();", checks,
                      "})().catch(err=>{console.error(err);process.exitCode=1;});"])
    result = subprocess.run(["node", "-"], input=code, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_policy_and_report():
    run_ui("""
    assert(port("lang").hidden);
    assert(port("projects").textContent.includes("240 / Unlimited"));
    assert(port("collab").textContent.includes("5,000 / 10,000"));
    assert(port("deliveries").textContent.includes("<script>alert(1)"));
    assert.equal(port("path").textContent,"<path>");
    assert.equal(port("report-error").textContent,"<error>");
    port("project").value="   ";
    await submit();
    assert.equal(posts.length,0);
    const row=port("projects").children[0].children[1].children[0];
    row.children.at(-1).children[0].onclick();
    assert.equal(port("project").value,"<project>");
    assert.equal(port("priority").value,7);
    port("budget").value=500;
    await Promise.all([submit(),submit()]);
    assert.equal(posts.length,1);
    assert.deepEqual(posts[0].body,{project:"<project>",priority:7,threads:2,budget:500});
    assert.equal(posts[0].url,"/api/portfolio/policy");
    assert.equal(posts[0].headers["X-AgentHub"],"1");
    assert.equal(port("notice").textContent,"Policy saved");
    await port("report").onclick();
    assert.deepEqual(posts[1].body,{});
    assert.equal(posts[1].url,"/api/portfolio/report");
    assert.equal(posts[1].headers["X-AgentHub"],"1");
    assert.equal(port("report-notice").textContent,"Report generated");
    fail="<server error>";
    await submit();
    assert.equal(port("notice").textContent,fail);
    assert(!port("fields").disabled && !port("report").disabled);
    """)


def test_refresh_draft_and_stale_response():
    run_ui("""
    port("project").value="<project>";
    port("project").oninput();
    assert.equal(port("threads").value,2);
    port("budget").value=1234;
    delay=true;
    tick();
    delay=false;
    page.report.path="new";
    page.projects=[];
    await port("refresh").onclick();
    release();
    await flush();
    assert.equal(port("path").textContent,"new");
    assert.equal(port("projects").textContent,"No records yet");
    assert.equal(port("budget").value,1234);
    assert.equal(port("project").value,"<project>");
    """)
