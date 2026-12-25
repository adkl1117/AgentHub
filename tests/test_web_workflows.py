"""Workflow authoring, validation, cancellation and result selection."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


WEB = Path(__file__).resolve().parents[1] / "agenthub" / "web"
HTML = (WEB / "workflows.html").read_text(encoding="utf-8")


def test_workflow_markup():
    assert "innerHTML" not in HTML
    assert 'href="/engineering"' in HTML
    assert 'id="wf-json"' in HTML
    assert 'id="wf-project" maxlength="80"' in HTML
    assert "@media (max-width:850px)" in HTML


STUB = r"""
const assert=require("node:assert/strict"), window=globalThis,location={search:"?embed=1"};
const localStorage={getItem:()=>"en"}, nodes=new Map(),posts=[];
let tick,fail="",delayed="",release;
function setInterval(cb){tick=cb;}
function confirm(){return true;}
class Node {
  constructor(tag){this.tag=tag;this.children=[];this.value="";this.scrollTop=0;}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  get textContent(){return String(this.own ?? "")+this.children.map(c=>c.textContent ?? c).join("");}
  set textContent(value){this.own=value;this.children=[];}
  reportValidity(){return true;}
  focus(){}
}
const document={readyState:"loading",addEventListener(){},querySelectorAll:()=>[],
  createElement:tag=>new Node(tag),getElementById(id){
    if(!nodes.has(id)) nodes.set(id,new Node(id));return nodes.get(id);
  }};
const available={cases:{}};
for (const id of ["section","cantilever","modal","thermal"]) available.cases[id]={
  id,label:"<"+id+">",engine:"test",parameters:{x:{default:2}},metrics:{y:{}},files:{file:["1.csv","2.csv"]},
  inputs:["mesh.csv"],artifacts:["data.csv"],available:true};
const flow={id:"w1",project:"P",status:"running",nodes:[
  {name:"a",case_id:"section",status:"done",metrics:{test:2.5},job_id:"id1"},
  {name:"b",case_id:"modal",status:"running",job_id:"id2"}]};
const other={id:"w2",project:"Q",status:"failed",nodes:[{name:"a",case_id:"thermal",status:"failed",error:"<err>"}]};
const history={workflows:[flow,other]};
async function fetch(url,options){
  if(options.method==="POST"){
    const body=JSON.parse(options.body);
    posts.push({url,headers:options.headers,body});
    return {ok:!fail,json:async()=>fail?{error:fail}:flow};
  }
  const response=JSON.parse(JSON.stringify(url.endsWith("engineering")?available:
    url.endsWith("workflows")?history:url.endsWith("w2")?other:flow));
  if(delayed && url.endsWith(delayed)) await new Promise(resolve=>{release=resolve;});
  return {ok:true,json:async()=>response};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const submit=()=>wf("form").onsubmit({preventDefault(){}});
"""


def run_ui(checks):
    if not shutil.which("node"):
        pytest.skip("Node.js is required for the in-memory page test")
    script, = re.findall(r"<script>(.*?)</script>", HTML, re.S)
    code = "\n".join([STUB, (WEB / "i18n.js").read_text(encoding="utf-8"), script,
                      "(async()=>{await flush();", checks,
                      "})().catch(err=>{console.error(err);process.exitCode=1;});"])
    result = subprocess.run(["node", "-"], input=code, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_preset_and_custom_workflow():
    run_ui("""
    assert(wf("lang").hidden);
    assert.deepEqual(layers(parse()).map(level=>level.map(n=>n.n.name)),[["geo"],["beam","freq"]]);
    assert(wf("preview").textContent.includes("geo.section.csv"));
    assert(wf("nodes").textContent.includes("test = 2.5"));
    wf("project").value="   ";
    await submit();
    assert.equal(posts.length,0);
    wf("project").value="Run";
    await Promise.all([submit(),submit()]);
    assert.equal(posts.length,1);
    assert.equal(posts[0].url,"/api/workflows");
    assert.equal(posts[0].headers["X-AgentHub"],"1");
    assert.deepEqual(posts[0].body,{project:"Run",nodes:preset});
    wf("template").value="custom";
    wf("reset").onclick();
    assert(wf("submit").disabled);
    wf("case").value="thermal";
    wf("case").onchange();
    assert(wf("ports").textContent.includes("mesh.csv"));
    wf("add").onclick();
    tick();await flush();
    assert.deepEqual(parse(),[{name:"step1",case_id:"thermal",params:{x:2,file:"1.csv"}}]);
    assert(!wf("submit").disabled);
    fail="invalid";
    await submit();
    assert.equal(wf("notice").textContent,"invalid");
    assert(!wf("fields").disabled);
    """)


def test_invalid_graph_and_stale_responses():
    run_ui("""
    wf("project").value="Run";
    for (const invalid of ["{","{}", "[]",
        JSON.stringify([...preset,preset[0]]),
        JSON.stringify([{name:"a",case_id:"section",depends_on:["a"]}]),
        JSON.stringify([{name:"bad id",case_id:"section"}]),
        JSON.stringify([{name:"a",case_id:"thermal",files:{"mesh.csv":"b.data.csv"}}]),
        JSON.stringify([{name:"a",case_id:"thermal",params:{x:2},bind:{x:"b.value"}}]),
        JSON.stringify([{name:"a",case_id:"unknown"}]),
        JSON.stringify(Array.from({length:17},(_,i)=>({name:"n"+i,case_id:"thermal"})))]) {
      wf("json").value=invalid;
      wf("json").oninput();
      assert(wf("submit").disabled);
      await submit();
    }
    assert.equal(posts.length,0);
    delayed="w1";
    const pending=inspect("w1");
    await inspect("w2");
    delayed="";release();await pending;
    assert.equal(wf("id").textContent,"w2");
    assert(wf("nodes").textContent.includes("<err>"));
    assert(wf("cancel").hidden);
    await inspect("w1");
    await wf("cancel").onclick();
    assert.equal(posts.length,0);
    await inspect("w2");await inspect("w1");
    await wf("cancel").onclick();
    assert.equal(posts.length,0);
    await wf("cancel").onclick();
    assert.equal(posts[0].url,"/api/workflows/w1/cancel");
    """)
