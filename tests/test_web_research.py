"""The browser shell for registered cases. All test submissions stay in memory."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


WEB = Path(__file__).resolve().parents[1] / "agenthub" / "web"
HTML = (WEB / "research.html").read_text(encoding="utf-8")


def test_research_markup():
    assert "innerHTML" not in HTML
    assert 'id="rs-project" autocomplete="off" maxlength="80"' in HTML
    for path in ("bar", "workflows", "experiments", "research-agent"):
        assert f'href="/{path}"' in HTML
    assert "python -m agenthub.casebook register" in HTML
    assert "@media (max-width:850px)" in HTML
    assert "data-lang-btn" in HTML


STUB = r"""
const assert=require("node:assert/strict"), window=globalThis,location={search:"?embed=1"};
const localStorage={getItem:()=>"en"}, nodes=new Map(),posts=[];
let tick,fail="",delayed="",release;
function setInterval(cb){tick=cb;}
class Node {
  constructor(tag){this.tag=tag;this.children=[];this.value="";this.attrs={};this.scrollTop=0;}
  setAttribute(n,v){this.attrs[n]=v;}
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
  createElement:tag=>new Node(tag),createElementNS:(_,tag)=>new Node(tag),getElementById(id){
    if(!nodes.has(id)) nodes.set(id,new Node(id));return nodes.get(id);
  }};
const samples={
  temp:{id:"temp",engine:"python",label:"Thermal",entry:"solve.py",digest:"123",available:true,
    parameters:{scale:{type:"number",label:"<scale>",unit:"K",default:2,min:-1,max:4},
      smooth:{type:"boolean",default:true},method:{type:"choice",choices:["fit","raw"],default:"fit"}},
    files:{series:["a.csv","b.csv"]},metrics:{rate:{unit:"K/s"}}},
  mesh:{id:"mesh",engine:"kratos",label:"Beam",entry:"main.py",digest:"abc",available:true,
    parameters:{n:{type:"integer",default:16}},metrics:{u:{}}},
  disabled:{id:"disabled",engine:"matlab",label:"N/A",entry:"x.m",digest:"456",available:false,
    reason:"missing",parameters:{},metrics:{x:{}}}
};
const task={id:"j1",status:"done",project:"<script>",case_id:"temp",case_label:"Thermal",engine:"python",
  digest:"123",metrics:{rate:-2},curves:{fit:[[1,0],[1,1]]},matrices:{A:[[1,2],[3,4]]},
  artifacts:[{name:"<output>",size:3,sha256:"hash"}],log:"<script>test</script>",params:{scale:3}};
const second={id:"j2",status:"running",case_id:"mesh",case_label:"Beam",engine:"kratos",project:"P"};
const data={cases:samples,jobs:[task,second],limits:{parallel:2,threads:4}};
async function fetch(url,options){
  if(options.method==="POST"){
    const body=JSON.parse(options.body);
    posts.push({url,headers:options.headers,body});
    return {ok:!fail,json:async()=>fail?{error:fail}:task};
  }
  const response=JSON.parse(JSON.stringify(url.endsWith("engineering")?data:url.endsWith("j2")?second:task));
  if(delayed && url.endsWith(delayed)) await new Promise(resolve=>{release=resolve;});
  return {ok:true,json:async()=>response};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const submit=()=>rs("form").onsubmit({preventDefault(){}});
const change=id=>{rs("case").value=id;rs("case").onchange();};
const param=key=>controls.get(key).input;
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


def test_dynamic_case_form_and_submission():
    run_ui("""
    assert.equal(rs("lang").hidden,true);
    assert.equal(rs("case").value,"temp");
    assert.equal(param("scale").step,"any");
    assert.equal(param("scale").min,-1);
    assert.equal(param("series").value,"a.csv");
    param("scale").value="3.5";
    param("series").value="b.csv";
    param("method").value="raw";
    param("smooth").value="false";
    tick();await flush();
    assert.equal(param("scale").value,"3.5");
    change("mesh");
    assert.equal(param("n").step,"1");
    assert.equal(controls.size,1);
    change("disabled");
    assert(rs("submit").disabled);
    assert(rs("manifest").textContent.includes("missing"));
    await submit();
    assert.equal(posts.length,0);
    change("temp");
    assert(!rs("submit").disabled);
    rs("project").value="  ";
    await submit();
    assert.equal(posts.length,0);
    rs("project").value=" Run 1 ";
    rs("threads").value=2;rs("timeout").value=90;rs("priority").value=4;
    await Promise.all([submit(),submit()]);
    assert.equal(posts.length,1);
    assert.equal(posts[0].url,"/api/engineering");
    assert.equal(posts[0].headers["X-AgentHub"],"1");
    assert.deepEqual(posts[0].body,{project:"Run 1",case_id:"temp",engine:"python",threads:2,timeout_sec:90,priority:4,
      params:{series:"b.csv",method:"raw",smooth:false,scale:3.5}});
    fail="invalid";
    await submit();
    assert.equal(rs("notice").textContent,"invalid");
    assert(!rs("fields").disabled);
    data.cases={};
    await refresh();
    assert(rs("submit").disabled && rs("register").open);
    """)


def test_curve_matrix_and_files():
    run_ui("""
    assert.equal(rs("log").textContent,task.log);
    assert(rs("result").textContent.includes("-2 K/s"));
    assert(rs("artifacts").textContent.includes("<output>"));
    assert(rs("matrices").textContent.includes("2 × 2"));
    const graph=rs("curves").children[0].children[1];
    assert.equal(graph.tag,"svg");
    assert(!graph.children.find(c=>c.tag==="polyline").attrs.points.includes("NaN"));
    const big=matrix("B",Array.from({length:101},(_,i)=>[i]));
    const [prev,item,next]=big.children.at(-1).children;
    assert.equal(item.textContent,"1–100 / 101");
    next.onclick();
    assert(next.disabled && !prev.disabled);
    assert.equal(item.textContent,"101–101 / 101");
    prev.onclick();
    assert(prev.disabled && !next.disabled);
    task.digest="archived";
    task.metric_specs={rate:{label:"Old metric",unit:"Archived unit"}};
    await refresh(true);
    assert(rs("result").textContent.includes("Archived unit"));
    """)


def test_action_confirmation_and_stale_response():
    run_ui("""
    delayed="j1";
    const pending=loadJob("j1");
    await loadJob("j2");
    delayed="";release();await pending;
    assert.equal(rs("title").textContent,"Beam");
    await rs("cancel").onclick();
    assert.equal(posts.length,0);
    await loadJob("j1");await loadJob("j2");
    await rs("cancel").onclick();
    assert.equal(posts.length,0);
    await rs("cancel").onclick();
    assert.equal(posts[0].url,"/api/engineering/j2/cancel");
    task.status="failed";task.error="failed to run";task.can_retry=true;
    await refresh(true);
    assert.equal(rs("detail-error").textContent,task.error);
    assert(!rs("retry").hidden);
    await rs("retry").onclick();
    assert.equal(posts[1].url,"/api/engineering/j1/retry");
    """)
