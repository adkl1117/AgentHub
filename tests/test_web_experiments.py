"""The browser shell for experiments. All test submissions stay in memory."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


WEB = Path(__file__).resolve().parents[1] / "agenthub" / "web"
HTML = (WEB / "experiments.html").read_text(encoding="utf-8")


def test_experiment_page():
    assert 'href="/engineering"' in HTML and "data-lang-btn" in HTML
    assert "innerHTML" not in HTML and "eval(" not in HTML
    assert "Finite grid search" in HTML and "@media" in HTML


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
  thermal:{id:"thermal",engine:"python",label:"Thermal",available:true,
    parameters:{horizon:{type:"number",unit:"s",default:2,min:0,max:20},
      smooth:{type:"boolean",default:true},method:{type:"choice",choices:["fit","raw"],default:"fit"}},
    files:{series:["warm.csv","cool.csv"]},metrics:{prediction:{unit:"K"}}},
  cantilever:{id:"cantilever",engine:"kratos",label:"Beam",available:true,
    parameters:{elements:{type:"integer",default:16,min:1,max:256},force:{type:"number",default:20}},metrics:{tip:{}}},
  other:{id:"other",engine:"python",label:"<lab>",available:true,
    parameters:{a:{type:"number",default:1}},metrics:{y:{}}},
  disabled:{id:"disabled",engine:"matlab",label:"Unavailable",available:false,reason:"missing",parameters:{},metrics:{y:{}}}
};
const row={case_no:1,attempt:1,job_id:"j1",status:"done",params:{elements:2},value:2,
    reference:2,accepted:true,order:null,abs_error:0,rel_error:0,error:""};
const a={id:"exp1",project:"<script>",metric:"tip",case_id:"cantilever",status:"done",objective:"error",
  axes:{elements:[2,4]},reference:"analytic",best:1,total:2,passed:1,report:"r1",order:2,rows:[row,
      {...row,case_no:2,params:{elements:4},accepted:false,error:"<bad>",status:"failed",value:null}]};
const b={...a,id:"exp2",report:"r2",best:null,order:null,reference:null,passed:0,rows:[]};
const recent=[a,b];
async function fetch(url,options) {
  if(options.method==="POST") {
    posts.push({url,headers:options.headers,body:JSON.parse(options.body)});
    return {ok:!fail,json:async()=>fail?{error:fail}:a};
  }
  if(delayed && url.endsWith(delayed)) await new Promise(resolve=>{release=resolve;});
  const obj=url.endsWith("engineering")?{cases:samples}:url.endsWith("experiments")?{experiments:recent}:
    url.endsWith("exp1")?a:b;
  return {ok:true,json:async()=>JSON.parse(JSON.stringify(obj))};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const submit=()=>xp("form").onsubmit({preventDefault(){}});
const change=id=>{xp("case").value=id;xp("case").onchange();};
const axis=key=>controls.get(key).axis, param=key=>controls.get(key).input;
"""


def run_ui(checks):
    if not shutil.which("node"):
        pytest.skip("Node.js required")
    script, = re.findall(r"<script>(.*?)</script>", HTML, re.S)
    code = "\n".join([STUB, (WEB / "i18n.js").read_text(encoding="utf-8"), script,
                      """(async()=>{await flush();
                      for (const [k,v] of Object.entries({threads:1,timeout:120,retries:0,
                         priority:5,rtol:.01,atol:0,project:" Test "})) xp(k).value=String(v);
                      """, checks, "})().catch(err=>{console.error(err);process.exitCode=1;});"])
    result = subprocess.run(["node", "-"], input=code, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_presets_and_bounded_grid():
    run_ui("""
    assert(xp("lang").hidden);
    assert.equal(xp("case").value,"cantilever");
    assert.equal(xp("metric").value,"tip");
    assert.equal(axis("elements").value,"2,4,8,16");
    assert.equal(xp("convergence").value,"elements");
    await Promise.all([submit(),submit()]);
    assert.equal(posts.length,1);
    assert.equal(posts[0].url,"/api/experiments");
    assert.equal(posts[0].headers["X-AgentHub"],"1");
    assert.deepEqual(posts[0].body,{project:"Test",case_id:"cantilever",metric:"tip",
      axes:{elements:[2,4,8,16]},params:{force:20},reference:"analytic",rtol:.01,atol:0,
      retries:0,objective:"error",convergence:"elements",direction:"refine",threads:1,timeout_sec:120,priority:5});
    for (const bad of ["0,1","1.5","",",2","1,",Array.from({length:33},(_,i)=>i+1).join(",")]) {
      axis("elements").value=bad;
      await submit();
    }
    assert.equal(posts.length,1);
    axis("elements").value="2,4";
    axis("force").value="10，20";
    await submit();
    assert(xp("notice").textContent.includes("single axis"));
    xp("convergence").value="";
    await submit();
    assert.deepEqual(posts[1].body.axes,{elements:[2,4],force:[10,20]});
    change("thermal");
    param("series").value="cool.csv";
    param("smooth").value="false";
    param("method").value="raw";
    await submit();
    assert.deepEqual(posts[2].body.params,{series:"cool.csv",smooth:false,method:"raw"});
    assert.deepEqual(posts[2].body.axes,{horizon:[2,4,6,8,10]});
    """)


def test_user_formula_and_reference_modes():
    run_ui("""
    change("other");
    axis("a").value="0,1,2";
    tick();await flush();
    assert.equal(axis("a").value,"0,1,2");
    assert.equal(xp("reference").value,"none");
    await submit();
    assert.equal(posts[0].body.reference,null);
    xp("reference").value="formula";
    referenceMode();
    xp("formula").value="a ** 2";
    await submit();
    assert.deepEqual(posts[1].body.reference,{formula:"a ** 2"});
    xp("reference").value="constant";
    referenceMode();
    xp("constant").value="0";
    fail="reference mismatch";
    await submit();
    assert.equal(posts[2].body.reference,0);
    assert.equal(xp("notice").textContent,fail);
    assert(!xp("fields").disabled);
    change("disabled");
    assert.equal(xp("info").textContent,"missing");
    await submit();
    assert.equal(posts.length,3);
    """)


def test_results_plot_and_history_race():
    run_ui("""
    assert.equal(xp("progress").textContent,"1 / 2");
    assert.equal(xp("best").textContent,"#1 · 2");
    assert.equal(xp("order").textContent,"2");
    assert(xp("failures").textContent.includes("<bad>"));
    const graph=xp("plot").children[0];
    assert.equal(graph.tag,"svg");
    assert(!JSON.stringify(graph).includes("NaN"));
    delayed="exp1";
    const old=load(a.id);
    await load(b.id);
    release();await old;
    assert.equal(xp("report").textContent,"r2");
    assert.equal(xp("order").textContent,"—");
    assert.equal(xp("best").textContent,"—");
    assert.equal(xp("plot").children.length,0);
    """)
