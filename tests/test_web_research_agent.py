"""Interaction tests use an in-memory service. Never issue real model calls."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


WEB = Path(__file__).resolve().parents[1] / "agenthub" / "web"
HTML = (WEB / "research-agent.html").read_text(encoding="utf-8")


def test_agent_form_limits():
    assert "innerHTML" not in HTML
    assert "data-lang-btn" in HTML and "@media (max-width:850px)" in HTML
    assert re.search(r'id="ra-budget".*min="1" max="1000000" value="120000"', HTML)
    assert re.search(r'maxlength="800" id="ra-goal"', HTML)
    assert "真实派发 Codex 并消耗额度" in HTML
    assert "最多求解两次" in HTML and "configured model" in HTML
    assert "solve(参数=算术表达式)" in HTML and "不会执行任意代码" in HTML
    assert 'id="ra-adjustable"' in HTML and 'id="ra-report-path"' in HTML


STUB = r"""
const assert=require("node:assert/strict"),window=globalThis,location={search:"?embed=1"};
const localStorage={getItem:()=>"en"}, nodes=new Map(),posts=[];
let tick,fail="",delayed="",release;
function setInterval(cb){tick=cb;}
class Node {
  constructor(){this.children=[];this.value="";this.attrs={};this.scrollTop=0;}
  setAttribute(n,v){this.attrs[n]=v;}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  get textContent(){return String(this.own ?? "")+this.children.map(c=>c.textContent ?? c).join("");}
  set textContent(value){this.own=value;this.children=[];}
  get valueAsNumber(){return Number(this.value);}
  reportValidity(){return true;}
  focus(){}
}
const document={readyState:"loading",addEventListener(){},querySelectorAll:()=>[],
  createElement:()=>new Node(),getElementById(id){
    if(!nodes.has(id)) nodes.set(id,new Node());return nodes.get(id);
  }};
const examples={
  custom:{id:"custom",engine:"python",label:"Custom",available:true,parameters:{x:{type:"number",default:2}},
    files:{f:["a.csv","b.csv"]},metrics:{y:{unit:"s"}}},
  cantilever:{id:"cantilever",engine:"kratos",label:"Beam",available:true,
    parameters:{elements:{type:"integer",default:8}},metrics:{tip:{unit:"mm"}}},
  absent:{id:"absent",engine:"matlab",label:"Unavailable",available:false,reason:"missing",metrics:{x:{}}}
};
const runs=[
  {id:"one",project:"<img>",status:"reviewing",case_id:"cantilever",metric:"tip",goal:"Goal",
    tokens_used:254,token_budget:120000,rounds:[{job_id:"id",value:0,reference:2,accepted:false,
      params:{elements:2},verdict:"pass",analysis:"<b>close</b>",script:"<script>run</script>"}]},
  {id:"two",project:"other",status:"failed",error:"limit",report:"<h1>safe</h1>",report_path:"D:/<report>.md"}];
async function fetch(url,options){
  if(options.method==="POST"){
    const body=JSON.parse(options.body);
    posts.push({url,headers:options.headers,body});
    return {ok:!fail,json:async()=>fail?{error:fail}:runs[0]};
  }
  const response=JSON.parse(JSON.stringify(url.endsWith("engineering")?{cases:examples}:
    url.endsWith("research-agent")?{runs}:runs.find(r=>url.endsWith("/"+r.id))));
  if(delayed && url.endsWith(delayed)) await new Promise(resolve=>{release=resolve;});
  return {ok:true,json:async()=>response};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const review=()=>ra("form").onsubmit({preventDefault(){}});
const change=id=>{ra("case").value=id;ra("case").onchange();};
const reference=id=>{ra("reference").value=id;ra("reference").onchange();};
"""


def run_ui(checks):
    if not shutil.which("node"):
        pytest.skip("Node.js is required for the in-memory page test")
    script, = re.findall(r"<script>(.*?)</script>", HTML, re.S)
    code = "\n".join([STUB, (WEB / "i18n.js").read_text(encoding="utf-8"), script,
                      """(async()=>{
                      await flush();
                      ra("budget").value=120000;ra("timeout").value=120;
                      ra("rtol").value=0.01;ra("atol").value=0;
                      ra("project").value=" Project ";
                      """, checks, "})().catch(err=>{console.error(err);process.exitCode=1;});"])
    result = subprocess.run(["node", "-"], input=code, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_dispatch_confirmation_and_form_edits():
    run_ui("""
    assert(ra("lang").hidden);
    assert.equal(ra("case").value,"cantilever");
    assert.equal(ra("metric").value,"tip");
    assert.equal(JSON.parse(ra("params").value).elements,2);
    review();
    assert(!ra("confirmation").hidden);
    assert.equal(posts.length,0);
    ra("goal").value="changed";
    await ra("confirm").onclick();
    assert.equal(posts.length,0);
    assert(ra("confirmation").hidden);
    review();
    ra("form").oninput();await ra("confirm").onclick();
    assert.equal(posts.length,0);
    review();
    tick();await flush();
    assert.equal(ra("goal").value,"changed");
    assert(!ra("confirmation").hidden);
    await Promise.all([ra("confirm").onclick(),ra("confirm").onclick()]);
    assert.equal(posts.length,1);
    assert.equal(posts[0].url,"/api/research-agent");
    assert.equal(posts[0].headers["X-AgentHub"],"1");
    assert.deepEqual(posts[0].body,{project:"Project",case_id:"cantilever",metric:"tip",params:{elements:2},adjustable:["elements"],
      goal:"changed",reference:"analytic",rtol:.01,atol:0,token_budget:120000,timeout_sec:120});
    """)


def test_references_validation_and_failed_post():
    run_ui("""
    change("custom");
    assert.deepEqual(JSON.parse(ra("params").value),{x:2,f:"a.csv"});
    assert.equal(ra("reference").value,"constant");
    ra("goal").value="custom";
    for (const value of ["","NaN","Infinity"]) {
      ra("source").value=value;
      review();assert(ra("confirmation").hidden);
    }
    ra("source").value="0";
    review();
    assert.equal(JSON.parse(ra("preview").textContent).reference,0);
    ra("edit").onclick();
    reference("formula");
    ra("source").value="x * pi";
    review();
    fail="quota";
    await ra("confirm").onclick();
    assert.deepEqual(posts[0].body.reference,{formula:"x * pi"});
    assert.deepEqual(posts[0].body.adjustable,[]);
    assert.equal(ra("notice").textContent,"quota");
    assert(!ra("fields").disabled && ra("confirmation").hidden);
    for (const value of ["{","null","[]",'{"x":1e999}']) {
      ra("params").value=value;
      review();assert(ra("confirmation").hidden);
    }
    change("absent");
    assert(ra("submit").disabled);
    assert(ra("case-info").textContent.includes("missing"));
    """)


def test_parameter_authorization_and_confirmation():
    run_ui("""
    assert.deepEqual(adjustable(),["elements"]);
    assert.equal(allowedInputs.get("elements").id,"ra-adjust-elements");
    examples.custom.parameters.count={type:"integer",default:4};
    examples.custom.parameters.smooth={type:"boolean",default:true};
    examples.custom.parameters.method={type:"choice",choices:["fit","raw"],default:"fit"};
    await refresh();
    change("custom");
    assert.deepEqual([...allowedInputs.keys()],["x","count"]);
    assert.deepEqual(adjustable(),[]);
    assert(ra("policy").textContent.includes("without a rerun"));
    ra("goal").value="A goal";
    ra("source").value="1";
    review();
    assert.deepEqual(JSON.parse(ra("preview").textContent).adjustable,[]);
    const x=allowedInputs.get("x");
    x.checked=true;x.onchange();
    assert(ra("confirmation").hidden);
    await ra("confirm").onclick();
    assert.equal(posts.length,0);
    const count=allowedInputs.get("count");
    count.checked=true;count.onchange();
    examples.absent.reason="changed";
    await refresh();
    assert.deepEqual(adjustable(),["x","count"]);
    review();await ra("confirm").onclick();
    assert.deepEqual(posts[0].body.adjustable,["x","count"]);
    change("cantilever");
    assert.deepEqual(adjustable(),["elements"]);
    allowedInputs.get("elements").checked=false;
    allowedInputs.get("elements").onchange();
    review();await ra("confirm").onclick();
    assert.deepEqual(posts[1].body.adjustable,[]);
    change("custom");
    assert.deepEqual(adjustable(),[]);
    """)


def test_detail_cancel_and_late_result():
    run_ui("""
    assert(ra("rounds").textContent.includes("Numerical fail"));
    assert(ra("rounds").textContent.includes("pass"));
    assert(ra("rounds").textContent.includes("<script>run</script>"));
    assert(ra("info").textContent.includes("254 / 120000"));
    await ra("cancel").onclick();
    assert.equal(posts.length,0);
    await select("two");
    assert(ra("cancel").hidden);
    assert.equal(ra("detail-error").textContent,"limit");
    assert.equal(ra("report").textContent,"<h1>safe</h1>");
    assert(!ra("location").hidden);
    assert.equal(ra("report-path").textContent,"D:/<report>.md");
    delete runs[1].report;
    await select("two");
    assert(!ra("final").hidden && ra("report").hidden && !ra("location").hidden);
    delayed="one";
    const late=select("one");
    await select("two");delayed="";release();await late;
    assert.equal(ra("detail-error").textContent,"limit");
    await select("one");
    assert(ra("location").hidden);
    assert.equal(ra("report-path").textContent,"");
    await ra("cancel").onclick();
    assert.equal(posts.length,0);
    await ra("cancel").onclick();
    assert.equal(posts[0].url,"/api/research-agent/one/cancel");
    assert.deepEqual(posts[0].body,{});
    """)
