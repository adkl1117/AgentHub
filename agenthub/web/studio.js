"use strict";
(() => {
const $=id=>document.getElementById(id), en=I18N.lang==="en", t=(zh,eng)=>en?eng:zh;
const canvas=$("canvas"), world=$("world"), ns="http://www.w3.org/2000/svg";
const colors={bind:"#1862f3",files:"#ec7909",depends_on:"#8291ae"};
const icons={
 branch:"M12 7v3M5 17v-3q0-4 7-4t7 4v3M9 4a3 3 0 1 0 6 0a3 3 0 1 0-6 0M2 20a3 3 0 1 0 6 0a3 3 0 1 0-6 0M16 20a3 3 0 1 0 6 0a3 3 0 1 0-6 0",
 undo:"M9 5l-6 6 6 6M3 11h11q7 0 7 9",redo:"M15 5l6 6-6 6m6-6H10Q3 11 3 20",
 down:"M6 9l6 6 6-6",plus:"M12 4v16M4 12h16",minus:"M4 12h16",x:"M5 5l14 14m0-14L5 19",
 repeat:"M4 11V8a3 3 0 0 1 3-3h13l-3-3m3 3-3 3M20 13v3a3 3 0 0 1-3 3H4l3 3m-3-3 3-3",
 play:"M5 4l14 8-14 8Z",spark:"M4 21l-2-2L14 7l3 3ZM10 11l3 3M6 2v5M3.5 4.5h5M19 14v6m-3-3h6M19 2v4m-2-2h4",
 library:"M3 4h7v7H3zM14 4h7v7h-7zM3 15h7v6H3zM14 15h7v6h-7z",panel:"M2 3h20v18H2zM14 3v18",
 plot:"M3 3v18h18M6 15l4-6 4 3 7-8",help:"M2 12a10 10 0 1 0 20 0a10 10 0 1 0-20 0M9 9a3 3 0 1 1 5 2q-2 1-2 3m0 3v.1",
 search:"M3 10a7 7 0 1 0 14 0a7 7 0 1 0-14 0M16 16l5 5",
 freecad:"M12 2l10 5v10l-10 5-10-5V7ZM2 7l10 5 10-5M12 12v10",
 kratos:"M9 2h6l.6 3.2 3 .8 2.6 4-2 2 2 2-2.6 4-3 .8L15 22H9l-.6-3.2-3-.8-2.6-4 2-2-2-2 2.6-4 3-.8ZM8.5 12a3.5 3.5 0 1 0 7 0 3.5 3.5 0 1 0-7 0",
 matlab:"M1 12h5l3-9 5 18 3-9h6",python:"M6 7l-5 5 5 5M18 7l5 5-5 5M15 3L9 21",
 file:"M5 2h9l5 5v15H5zM14 2v6h5M9 12h6m-6 4h6",
 grip:"M9 5v1m0 5v1m0 5v1m6-13v1m0 5v1m0 5v1",
 fit:"M3 9V3h6M15 3h6v6M3 15v6h6m6 0h6v-6",layout:"M2 8h6v8H2zM16 2h6v7h-6zM16 15h6v7h-6zM8 12h4V5h4M12 12v7h4",
 more:"M5 12h.2M12 12h.2M19 12h.2"
};
function el(tag,txt,cls) {
  const x=document.createElement(tag); if(txt!=null)x.textContent=txt;if(cls)x.className=cls;return x;
}
function svg(tag,attrs) {
  const x=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs)) x.setAttribute(k,v);return x;
}
function icon(name) {
  const s=svg("svg",{width:18,height:18,viewBox:"0 0 24 24",fill:name==="play"?"currentColor":"none",stroke:"currentColor","stroke-width":name==="more"?3.4:1.9,"stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":true});
  s.append(svg("path",{d:icons[name]||icons.file}));return s;
}
function btn(txt,click,cls) {
  const x=el("button",txt,cls);x.type="button";x.onclick=click;return x;
}
if(en){
  document.title="Workflow studio · AgentHub";$("project").value="Cantilever study";$("filter").placeholder="Search nodes";
  for(const x of document.querySelectorAll("[data-en]")) x.textContent=x.dataset.en;
}
for(const x of document.querySelectorAll("[data-icon]")) x.append(icon(x.dataset.icon));
for(const x of document.querySelectorAll("[data-tip]")){
  x.title=t(...x.dataset.tip.split("|"));x.setAttribute("aria-label",x.title);
}
const preset=[{name:"geo",case_id:"section",params:{width:40,height:70}},
  {name:"beam",case_id:"cantilever",bind:{inertia:"geo.inertia"}},
  {name:"freq",case_id:"modal",bind:{inertia:"geo.inertia"},files:{"section.csv":"geo.section.csv"}}];
const templates=[
 [t("悬臂梁联合仿真","Cantilever study"),preset],
 [t("截面与挠度","Section & deflection"),preset.slice(0,2)],
 [t("截面与频率","Section & frequency"),[preset[0],preset[2]]],
 [t("温度序列拟合","Temperature fit"),[{name:"fit",case_id:"thermal"}]],
 [t("空白工作流","Blank workflow"),[]]
];
let cases={},nodes=[],pos=new Map(),selected="",pan={x:0,y:0,k:1},timer,drag,pending,ready=false;
const past=[],future=[],cards=new Map(),ports=[],key="agenthub.studio.v2";
const point=(x,y)=>({x,y}),cent=()=>point(canvas.clientWidth/2,canvas.clientHeight/2);
const xy=e=>{const b=canvas.getBoundingClientRect();return point(e.clientX-b.left,e.clientY-b.top)};
const local=p=>point((p.x-pan.x)/pan.k,(p.y-pan.y)/pan.k);
const frame=()=>({version:1,project:$("project").value,nodes,positions:Object.fromEntries(pos)});
const snapshot=()=>JSON.stringify(frame());
function notice(msg,bad=false) {
  clearTimeout(timer);const x=$("notice");x.textContent=msg;x.className=bad?"bad":"";x.hidden=!msg;
  timer=setTimeout(()=>x.hidden=true,bad?6500:3200);
}
function report(err){notice(err.message||String(err),true)}
function checkpoint(prev) {
  if(prev!==snapshot()){past.push(prev);if(past.length>80)past.shift();future.length=0}
  $("undo").disabled=!past.length;$("redo").disabled=!future.length;
  try {localStorage.setItem(key,snapshot())}catch{notice(t("自动保存失败，请下载文件","Autosave failed. Download the graph."),true)}
}
function restore(doc) {
  const list=Array.isArray(doc)?doc:doc.nodes;
  Graph.check(list,cases);nodes=structuredClone(list);pos=new Map();
  if(typeof doc.project==="string") $("project").value=doc.project.slice(0,80);
  selected=nodes[0]?.name||"";
  for(const n of nodes){
    const p=Graph.own(doc.positions,n.name);
    if(p&&Number.isFinite(p.x)&&Number.isFinite(p.y)&&Math.max(Math.abs(p.x),Math.abs(p.y))<1e6)
      pos.set(n.name,point(p.x,p.y));
  }
  render(pos.size!==nodes.length);fit();
}
function load(doc) {const prev=snapshot();restore(doc);checkpoint(prev);closeDrawers()}
function change(fn,layout=false) {
  const prev=snapshot(),old=selected;
  try {
    const next=structuredClone(nodes);fn(next);Graph.check(next,cases);nodes=next;
    render(layout);checkpoint(prev);return true;
  }catch(e){selected=old;pos=new Map(Object.entries(JSON.parse(prev).positions));report(e);inspect();return false}
}
function moveHistory(a,b) {
  if(!a.length)return;
  const prev=snapshot();restore(JSON.parse(a.pop()));b.push(prev);checkpoint(snapshot());
}
$("undo").onclick=()=>moveHistory(past,future);
$("redo").onclick=()=>moveHistory(future,past);
$("project").onchange=()=>checkpoint(snapshot());
function engine(c){return ["kratos","freecad","python","matlab"].includes(c.engine)?c.engine:"python"}
function identity(c,subtitle) {
  const i=el("span",null,"icon "+engine(c));i.append(icon(engine(c)));
  const label=el("div",en?c.id:c.label,"name");label.append(el("small",subtitle));
  return [i,label];
}
function closeDrawers(){for(const id of ["library","inspector"]) $(id).classList.remove("open")}
function drawer(id){const open=!$(id).classList.contains("open");closeDrawers();if(open)$(id).classList.add("open")}
for(const id of ["library","inspector"]) $(id+"-toggle").onclick=()=>drawer(id);
for(const x of document.querySelectorAll("aside .close")) x.onclick=closeDrawers;
function add(id,p) {
  const num=nodes.length;
  let name=id.replace(/[^A-Za-z0-9_-]/g,"").slice(0,40);
  if(!/^[a-zA-Z]/.test(name)) name="node";
  let base=name,k=2;while(nodes.some(n=>n.name===name)) name=base+k++;
  if(change(list=>{
    list.push({name,case_id:id});selected=name;
    if(p)pos.set(name,point(p.x-131,p.y-30));
  },!p)){if(!p)fit();closeDrawers();if(!num&&p)fit()}
}
function library(){
  const q=$("filter").value.trim().toLowerCase(),out=$("cases");out.replaceChildren();
  const order=["freecad","kratos","matlab","python"];
  for(const c of Object.values(cases).sort((a,b)=>order.indexOf(a.engine)-order.indexOf(b.engine))){
    if(![c.id,c.label,c.engine].join(" ").toLowerCase().includes(q))continue;
    const b=btn("",()=>add(c.id));b.disabled=!c.available;b.draggable=c.available;b.dataset.case=c.id;
    b.title=c.reason||t("点击添加或拖到画布","Click to add or drag onto the canvas");
    const grip=el("i",null,"grip");grip.append(icon("grip"));
    b.append(...identity(c,({freecad:"FreeCAD",kratos:"Kratos",matlab:"MATLAB",python:"Python"})[c.engine]||c.engine),grip);
    b.ondragstart=e=>e.dataTransfer.setData("application/x-case",c.id);out.append(b);
  }
  if(!out.children.length)out.append(el("small",t("未找到工程","No matching solvers")));
}
$("filter").oninput=library;
canvas.ondragover=e=>e.preventDefault();
canvas.ondrop=e=>{e.preventDefault();const id=e.dataTransfer.getData("application/x-case");if(Graph.own(cases,id)?.available)add(id,local(xy(e)))};
function autoLayout() {
  const groups=Graph.check(nodes,cases);
  pos.clear();
  groups.forEach((g,i)=>{
    const total=g.reduce((h,id)=>h+cards.get(id).offsetHeight+44,-44);
    let y=-total/2;
    for(const id of g){pos.set(id,point(i*388,y));y+=cards.get(id).offsetHeight+44}
  });
}
function bounds(){
  let l=Infinity,r=-Infinity,a=Infinity,b=-Infinity;
  for(const [id,p] of pos){
    l=Math.min(l,p.x);r=Math.max(r,p.x+262);a=Math.min(a,p.y);b=Math.max(b,p.y+cards.get(id).offsetHeight);
  }
  return nodes.length?{l,a,w:r-l,h:b-a}:{l:0,a:0,w:1,h:1};
}
function view(){
  world.style.transform="translate("+pan.x+"px,"+pan.y+"px) scale("+pan.k+")";
  canvas.style.backgroundPosition=pan.x+"px "+pan.y+"px";
  $("scale").textContent=Math.round(100*pan.k)+"%";mini();
}
function fit(){
  const b=bounds(),p=cent();pan.k=Math.max(.08,Math.min(1.13,(2*p.x-52)/b.w,(2*p.y-120)/b.h));
  pan.x=p.x-(b.l+b.w/2)*pan.k;pan.y=p.y-18-(b.a+b.h/2)*pan.k;view();
}
function zoom(k,p=cent()){
  const a=local(p);pan.k=Math.max(.08,Math.min(2.4,k));pan.x=p.x-pan.k*a.x;pan.y=p.y-pan.k*a.y;view();
}
$("fit").onclick=fit;$("plus").onclick=()=>zoom(pan.k*1.2);$("minus").onclick=()=>zoom(pan.k/1.2);$("scale").onclick=()=>zoom(1);
$("arrange").onclick=()=>{change(()=>{},true);fit()};
canvas.onwheel=e=>{e.preventDefault();zoom(pan.k*Math.exp(-e.deltaY*.0015),xy(e))};
function mini() {
  const m=$("map");m.replaceChildren();if(!m.clientWidth||!nodes.length)return;
  const b=bounds(), k=Math.min(112/b.w,64/b.h),left=66-(b.l+b.w/2)*k,top=42-(b.a+b.h/2)*k;
  for(const [id,p] of pos) m.append(svg("rect",{x:left+p.x*k,y:top+p.y*k,width:262*k,height:cards.get(id).offsetHeight*k,rx:2,fill:id===selected?"#5895ff":"#c4d9fa"}));
  m.append(svg("rect",{x:left-pan.x*k/pan.k,y:top-pan.y*k/pan.k,width:canvas.clientWidth*k/pan.k,height:canvas.clientHeight*k/pan.k,fill:"none",stroke:"#184fb475"}));
  m.onclick=e=>{const r=m.getBoundingClientRect();pan.x=cent().x-(e.clientX-r.left-left)/k*pan.k;pan.y=cent().y-(e.clientY-r.top-top)/k*pan.k;view()};
}
function port(row,n,side,type,key) {
  const x=btn("",null,"port "+side+(type==="depends_on"?" order":""));
  x.dataset.key=key;x.dataset.type=type;x.dataset.name=n.name;
  x.style.setProperty("--port",colors[type]);
  x.title=n.name+"."+(key||t("执行顺序","Order"))+" · "+side;
  x.setAttribute("aria-label",x.title);
  x._port={name:n.name,side,type,key};
  x.onclick=e=>{if(!e.detail) choose(x)};
  row.append(x);ports.push(x);
}
function slots(n,c,side) {
  const out=side==="out",col=el("div"),head=el("div",out?t("输出","Outputs"):t("输入","Inputs"),"slot head "+side);
  port(head,n,side,"depends_on","");col.append(head);
  for(const [k,p] of Object.entries(out?c.metrics:c.parameters)){
    const row=el("div",null,"slot "+side);
    row.title=k+(p.unit?" · "+p.unit:"");
    if(out||Graph.numeric(p))port(row,n,side,"bind",k);
    row.append(el("span",en?k:p.label||k));
    const csv=n.case_id==="modal"&&n.files?.["section.csv"]&&["length","area"].includes(k);
    if(!out)row.append(el("em",csv?"CSV":Graph.own(n.bind,k)?"↳":String(Graph.own(n.params,k)??p.default)));
    else if(p.unit)row.append(el("em",p.unit));
    col.append(row);
  }
  for(const k of out?c.artifacts:c.inputs){
    const row=el("div",null,"slot "+side);row.title=k;port(row,n,side,"files",k);row.append(el("span",k));col.append(row);
  }
  return col;
}
function render(layout=false){
  pending=null;ports.length=0;cards.clear();$("nodes").replaceChildren();
  for(const n of nodes){
    const c=cases[n.case_id],card=el("article",null,"card "+engine(c)+(n.name===selected?" active":""));
    card.dataset.id=n.name;
    const bar=el("div",null,"card-top"),more=btn("",()=>select(n.name,true));
    more.append(icon("more"));more.title=t("编辑属性","Edit properties");
    bar.append(...identity(c,n.name+" · "+c.engine),more);
    const body=el("div",null,"ports");body.append(slots(n,c,"in"),slots(n,c,"out"));
    card.append(bar,body);cards.set(n.name,card);$("nodes").append(card);
  }
  if(layout)autoLayout();place();inspect();$("empty").hidden=!!nodes.length;
  for(const k of ["run","batch","fit","arrange"]) $(k).disabled=!nodes.length||posting;
}
function place(){
  for(const [id,p] of pos) cards.get(id).style.transform="translate("+p.x+"px,"+p.y+"px)";
  wires();mini();
}
function centerPort(x){
  const r=x.getBoundingClientRect(),b=canvas.getBoundingClientRect();
  return local(point(r.left+r.width/2-b.left,r.top+r.height/2-b.top));
}
function path(a,b) {
  const d=Math.max(50,Math.abs(b.x-a.x)*.45);
  return "M"+a.x+" "+a.y+" C"+(a.x+d)+" "+a.y+" "+(b.x-d)+" "+b.y+" "+b.x+" "+b.y;
}
function wires(){
  const group=$("wires");group.replaceChildren();
  const used=new Set();
  for(const e of Graph.edges(nodes)){
    const socket=(name,side,key)=>ports.find(x=>x._port.name===name&&x._port.type===e.type&&x._port.side===side&&x._port.key===key);
    const a=socket(e.from,"out",e.output),b=socket(e.to,"in",e.input);
    used.add(a);used.add(b);
    const d=path(centerPort(a),centerPort(b));
    const hit=svg("path",{d,fill:"none",stroke:"transparent","stroke-width":15,class:"hit"});
    const title=svg("title",{});title.textContent=t("点击断开","Click to disconnect")+" · "+a.title+" → "+b.title;hit.append(title);
    hit.onclick=()=>change(list=>Graph.unlink(list,e));
    group.append(hit,svg("path",{d,stroke:colors[e.type],"stroke-width":2.4,"stroke-dasharray":e.type==="depends_on"?"6 4":"none",fill:"none","pointer-events":"none"}));
  }
  for(const x of ports)x.classList.toggle("used",used.has(x));
}
function select(name,open=false){
  selected=name;for(const [id,card] of cards)card.classList.toggle("active",name===id);
  showTab(false);inspect();mini();if(open)$("inspector").classList.add("open");
}
function clearPending(){
  if(pending)pending.classList.remove("pending");
  pending=null;
}
function choose(x){
  if(!pending){
    pending=x;x.classList.add("pending");notice(t("点选另一端口完成连线 · Esc 取消","Select the other port · Esc to cancel"));return;
  }
  const a=pending;clearPending();notice("");
  if(x===a)return;
  change(list=>Graph.connect(list,a._port,x._port));
}
canvas.addEventListener("pointerdown",e=>{
  if(!ready||drag||e.button>1||e.target.closest("#tools,#map,.hit"))return;
  const x=e.target.closest(".port"),card=e.target.closest(".card");
  if(!x&&e.target.closest("button"))return;
  e.preventDefault();canvas.focus({preventScroll:true});
  const p=xy(e);
  if(x)drag={kind:"wire",x,p};
  else{
    clearPending();
    if(card){
      const id=card.dataset.id;select(id);
      drag={kind:"node",id,p,prev:snapshot(),start:{...pos.get(id)}};
    }else drag={kind:"pan",p,start:{...pan}};
  }
  drag.pointer=e.pointerId;
  canvas.setPointerCapture(e.pointerId);
});
canvas.onpointermove=e=>{
  if(!drag||drag.pointer!==e.pointerId)return;
  const p=xy(e),dx=p.x-drag.p.x,dy=p.y-drag.p.y;
  if(!drag.moved&&Math.hypot(dx,dy)<4)return;
  drag.moved=true;
  const a=drag.start;
  if(drag.kind==="pan"){pan.x=a.x+dx;pan.y=a.y+dy;view()}
  if(drag.kind==="node"){pos.set(drag.id,point(a.x+dx/pan.k,a.y+dy/pan.k));place()}
  if(drag.kind==="wire"){
    clearPending();const from=centerPort(drag.x),to=local(p);
    if(!drag.line){
      drag.line=svg("path",{stroke:colors[drag.x._port.type],"stroke-width":2.5,"stroke-dasharray":"5 3",fill:"none","pointer-events":"none"});
      $("wires").append(drag.line);
    }
    drag.line.setAttribute("d",drag.x._port.side==="out"?path(from,to):path(to,from));
  }
};
function end(e,cancel=false) {
  if(!drag||(e&&e.pointerId!==drag.pointer))return;
  const d=drag;drag=null;d.line?.remove();
  if(d.kind==="node"){
    if(cancel){pos.set(d.id,d.start);place()}
    else if(d.moved)checkpoint(d.prev);
    else if(!e.target.closest("button")&&matchMedia("(max-width:960px)").matches)select(d.id,true);
  }
  if(d.kind==="wire"&&!cancel){
    const b=document.elementFromPoint(e.clientX,e.clientY)?.closest(".port");
    if(!d.moved)choose(d.x);
    else if(b&&b!==d.x)change(list=>Graph.connect(list,d.x._port,b._port));
  }
}
canvas.onpointerup=e=>end(e);
canvas.onpointercancel=e=>end(e,true);
canvas.onlostpointercapture=e=>end(e,true);
function dropNode() {
  if(!selected)return;
  change(list=>{Graph.remove(list,selected);pos.delete(selected);selected=list[0]?.name||""});
}
function showTab(history){
  $("runs").hidden=!history;$("fields").hidden=history;
  $("properties").classList.toggle("on",!history);$("history").classList.toggle("on",history);
}
$("properties").onclick=()=>showTab(false);
$("history").onclick=()=>{showTab(true);historyRefresh().catch(report)};
function inspect(){
  const form=$("fields");form.replaceChildren();
  const n=nodes.find(x=>x.name===selected);if(!n){form.append(el("small",t("选择节点以编辑参数","Select a node")));return}
  const c=cases[n.case_id],title=el("div",null,"row");title.append(...identity(c,c.id+" · "+c.engine));
  form.append(title);
  const links=Graph.edges(nodes).filter(e=>e.to===n.name);
  function field(parent,k,label,value,spec,set){
    const wrap=el("label"),caption=el("span",label);
    if(spec.unit)caption.append(el("small",spec.unit));
    const choice=spec.choices|| (spec.type==="boolean"?[true,false]:null);
    const x=el(choice?"select":"input");x.dataset.field=k;x.title=k;x.required=true;
    if(choice)for(const v of choice)x.add(new Option(String(v),String(v)));
    else if(Graph.numeric(spec)){
      x.type="number";x.step=spec.type==="integer"?"1":"any";
      for(const b of ["min","max"])if(spec[b]!=null)x[b]=String(spec[b]);
    }
    x.value=String(value);
    x.onchange=()=>{
      if(!x.reportValidity())return;
      const val=Graph.numeric(spec)?x.valueAsNumber:spec.type==="boolean"?x.value==="true":x.value;
      change(list=>set(list,list.find(y=>y.name===n.name),val));
    };
    x.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();x.blur()}};
    wrap.append(caption,x);parent.append(wrap);
  }
  field(form,"name",t("节点名称","Node ID"),n.name,{},(list,node,v)=>{
    Graph.rename(list,n.name,v);const p=pos.get(n.name);pos.delete(n.name);pos.set(v,p);selected=v;
  });
  form.append(el("h3",t("输入参数","Inputs")));
  function bound(link) {
    const txt=(link.input?link.input+" ← ":"")+link.from+(link.output?"."+link.output:"");
    const b=btn(txt,()=>change(list=>Graph.unlink(list,link)),"bound");
    b.append(icon("x"));b.title=t("断开连接","Disconnect");form.append(b);
  }
  const fields={...c.parameters,...Object.fromEntries(Object.entries(c.files||{}).map(([k,choices])=>[k,{choices,default:choices[0]}]))};
  for(const [k,s] of Object.entries(fields)){
    const wire=links.find(e=>e.type==="bind"&&e.input===k);
    if(wire){bound(wire);continue}
    if(n.case_id==="modal"&&n.files?.["section.csv"]&&["length","area"].includes(k)){
      form.append(el("small",k+" ← section.csv"));continue;
    }
    field(form,k,en?k:s.label||k,Graph.own(n.params,k)??s.default,s,(_,node,v)=>{node.params||={};node.params[k]=v});
  }
  for(const link of links)if(link.type!=="bind")bound(link);
  if(n.case_id==="section"&&nodes.some(m=>m.case_id==="cantilever"&&m.bind?.inertia===n.name+".inertia"&&(m.params?.length??cases.cantilever.parameters.length.default)!==(n.params?.length??c.parameters.length.default)))
    form.append(el("small",t("梁长与下游悬臂梁不同，请确认两处长度。","Check length: different downstream beam length."),"bad"));
  const extra=el("details");extra.append(el("summary",t("计算资源","Resources")));
  for(const [k,label,v,max] of [["threads",t("线程数","Threads"),1,4],["timeout_sec",t("超时 (s)","Timeout (s)"),120,3600],["priority",t("优先级","Priority"),5,9]])
    field(extra,k,label,n[k]??v,{type:"integer",min:1,max},(_,node,val)=>node[k]=val);
  const copy=btn(t("复制节点","Duplicate"),()=>{const name="copy"+Array.from({length:17},(_,i)=>i+1).find(i=>!nodes.some(j=>j.name==="copy"+i));
    if(change(list=>{list.push({...structuredClone(n),name});selected=name},true))fit()},"outline");
  form.append(extra,copy,btn(t("删除节点","Delete node"),dropNode,"danger"));
}
function modal(title,content,submit,button) {
  const d=$("modal");$("modal-title").textContent=title;$("modal-body").replaceChildren(...content);
  $("modal-error").textContent="";$("apply").hidden=!submit;
  $("apply").textContent=button||t("应用","Apply");$("apply").disabled=false;
  $("apply").onclick=async()=>{
    $("apply").disabled=true;
    try{await submit();d.close()}catch(e){$("modal-error").textContent=e.message}
    finally{$("apply").disabled=false}
  };
  d.querySelector(".close").onclick=()=>d.close();
  d.showModal();
}
$("file").onclick=()=>{
  $("actions").hidden=!$("actions").hidden;$("file").setAttribute("aria-expanded",String(!$("actions").hidden));
};
document.addEventListener("click",e=>{if(!e.target.closest("#file")){
  $("actions").hidden=true;$("file").setAttribute("aria-expanded","false");
}});
$("help").onclick=()=>modal(t("操作指南","Canvas shortcuts"),[
  t("从节点库拖入工程，或点选自动排列。拖动节点可移动，滚轮缩放，拖动画布空白处平移。","Drag from the library or click to add. Drag cards to move, scroll to zoom, drag the background to pan."),
  t("拖动或依次点选两个端口。蓝色传数值，橙色传文件，灰色方口只指定先后顺序。连接会替换原输入值，断开后使用默认值。","Drag or tap two ports. Blue carries numbers, orange files, gray squares order. Binding replaces a fixed value. Detaching restores defaults."),
  t("点击连线可断开。选中节点按 Delete 删除，Ctrl+Z 撤销，Ctrl+Y 重做，F 适应视图。","Click a wire to disconnect it. Delete removes a node, Ctrl+Z undoes, Ctrl+Y redoes, F fits."),
  t("草稿自动保存在本机浏览器。用文件菜单保留独立副本。迭代与扫描会运行整张图。","Drafts autosave in this browser. Save a copy from File. Batches run the whole workflow.")
].map(x=>el("p",x)));
$("code").onclick=()=>{
  const text=el("textarea");text.value=JSON.stringify(nodes,null,2);text.spellcheck=false;
  modal(t("编辑节点 JSON","Edit nodes as JSON"),[text],()=>load(JSON.parse(text.value)));
};
function saved(){return new Map(JSON.parse(localStorage.getItem(key+".saved")||"[]"))}
$("save").onclick=()=>{
  const input=el("input");input.value=$("project").value.trim();input.maxLength=80;
  modal(t("保存副本","Save a copy"),[input],()=>{
    const k=input.value.trim(),s=saved();if(!k)throw Error(t("请输入名称","Enter a name"));
    if(s.has(k)&&!confirm(t("覆盖同名存档？","Replace this saved copy?")))return;
    s.set(k,frame());localStorage.setItem(key+".saved",JSON.stringify([...s]));notice(t("已保存在此浏览器","Saved in this browser"));
  });
};
$("load").onclick=()=>{
  try{
    const s=saved(),sel=el("select");for(const k of s.keys())sel.add(new Option(k,k));
    if(!s.size)return notice(t("暂无存档","No saved copies"));
    const remove=btn(t("删除所选存档","Delete saved copy"),()=>{
      if(!confirm(t("删除所选存档？","Delete saved copy?")))return;
      s.delete(sel.value);localStorage.setItem(key+".saved",JSON.stringify([...s]));$("modal").close();
    },"danger");
    modal(t("打开本机存档","Open saved graph"),[sel,remove],()=>load(s.get(sel.value)));
  }catch(e){report(e)}
};
$("export").onclick=()=>{
  const a=el("a");a.href=URL.createObjectURL(new Blob([JSON.stringify(frame(),null,2)],{type:"application/json"}));
  a.download="workflow.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
};
$("open").onclick=()=>$("upload").click();
$("upload").onchange=async e=>{
  const f=e.target.files[0];e.target.value="";if(!f)return;
  try{if(f.size>1048576)throw Error(t("文件超过 1 MiB","File exceeds 1 MiB"));load(JSON.parse(await f.text()))}catch(err){report(err)}
};
async function request(path,body) {
  const r=await fetch(path,body===undefined?{cache:"no-store"}:{
    method:"POST",headers:{"X-AgentHub":"1","Content-Type":"application/json"},body:JSON.stringify(body)});
  const d=await r.json();if(!r.ok||d.error&&!d.id)throw Error(d.error||r.statusText);return d;
}
const status=s=>en?s:({running:"运行中",waiting:"等待依赖",blocked:"受阻",done:"已完成",cancelled:"已取消",failed:"失败",timeout:"超时",interrupted:"中断",queued:"排队",cancelling:"取消中"})[s]||s;
let revision=0,posting=false;
async function historyRefresh(id=$("records").value) {
  const rev=++revision;
  const {workflows}=await request("/api/workflows");
  const flow=workflows.find(w=>w.id===id)||(id?await request("/api/workflows/"+encodeURIComponent(id)):workflows[0]);
  if(rev!==revision)return;
  const list=$("records"),detail=$("detail");
  if(flow&&!workflows.includes(flow))workflows.unshift(flow);
  const items=workflows.map(w=>new Option(w.project+" · "+new Date(w.created_at*1000).toLocaleString(I18N.loc),w.id));
  list.replaceChildren(...items);detail.replaceChildren();
  if(!flow){detail.append(el("small",t("尚无运行记录","No workflows yet")));return}
  list.value=flow.id;
  detail.append(el("b",status(flow.status)),el("small",flow.id));
  if(flow.status==="running")detail.append(btn(t("取消工作流","Cancel workflow"),async()=>{
    if(!confirm(t("取消此工作流？","Cancel workflow?")))return;
    try{await request("/api/workflows/"+flow.id+"/cancel",{});await historyRefresh()}catch(e){report(e)}
  },"danger"));
  for(const n of flow.nodes){
    const item=el("article");item.append(el("b",n.name+" · "+status(n.status)),el("small",n.job_id));
    if(n.error)item.append(el("div",n.error,"bad"));
    for(const [k,v] of Object.entries(n.metrics||{}))item.append(el("div",k+" = "+Number(v.toPrecision(9))+" "+(cases[n.case_id]?.metrics?.[k]?.unit||"")));
    detail.append(item);
  }
  detail.append(btn(t("载入本次参数","Load this workflow"),()=>{
    try{
      const data=flow.nodes.map(n=>{
        const {name,case_id,bind,files,depends_on}=n,params={...n.params};
        const incoming=new Set([...Object.values(bind),...Object.values(files)].map(v=>v.split(".")[0]));
        for(const k in bind)delete params[k];
        return {name,case_id,params,bind,files,depends_on:depends_on.filter(x=>!incoming.has(x))};
      });
      load({project:flow.project,nodes:data});showTab(false);
    }catch(e){report(e)}
  },"outline"));
}
$("records").onchange=()=>historyRefresh().catch(report);
setInterval(()=>{if(!$("runs").hidden&&!document.hidden&&document.activeElement!==$("records"))historyRefresh().catch(report)},3500);
function validate(){
  if(!ready||!nodes.length)throw Error(t("请先添加节点","Add a node"));
  if(!$("project").value.trim())throw Error(t("请输入项目名称","Enter a project name"));
  if(!$("fields").reportValidity())throw Error(t("请修正参数","Correct the input"));
  Graph.check(nodes,cases);
  return {project:$("project").value.trim(),nodes:structuredClone(nodes)};
}
$("run").onclick=async()=>{
  if(posting)return;
  try{
    const data=validate();posting=true;$("run").disabled=true;
    const flow=await request("/api/workflows",data);
    showTab(true);$("inspector").classList.add("open");await historyRefresh(flow.id);
    notice(t("已提交","Workflow submitted"));
  }catch(e){report(e)}finally{posting=false;$("run").disabled=!nodes.length}
};
$("batch").onclick=()=>{try{window.openBatch({...validate(),cases,modal,request,t})}catch(e){report(e)}};
$("generate").onclick=()=>{try{window.openPlanner({project:$("project").value.trim(),apply:load})}catch(e){report(e)}};
document.addEventListener("keydown",e=>{
  if(document.querySelector("dialog[open]")||e.target.matches("input,textarea,select")||e.isComposing)return;
  if(e.key==="Escape"){clearPending();end(null,true);closeDrawers();$("actions").hidden=true;notice("")}
  if(!ready||drag)return;
  if(e.ctrlKey||e.metaKey){
    const action=({z:e.shiftKey?"redo":"undo",y:"redo",s:"save"})[e.key.toLowerCase()];
    if(action){e.preventDefault();$(action).click()}
  }else if(e.key==="Delete")dropNode();
  else if(e.key.toLowerCase()==="f")fit();
});
async function init(){
  $("run").disabled=$("generate").disabled=$("batch").disabled=true;
  cases=(await request("/api/engineering")).cases;library();
  for(const [title,list] of templates){
    const b=btn(title,()=>load({project:title,nodes:list}));b.prepend(icon(list.length?"file":"plus"));
    b.disabled=list.some(n=>!cases[n.case_id]?.available);$("templates").append(b);
  }
  let doc;
  try{doc=JSON.parse(localStorage.getItem(key));if(doc)restore(doc)}
  catch(e){doc=null;report(e)}
  if(!doc)restore(preset.every(n=>cases[n.case_id]?.available)?preset:[]);
  $("undo").disabled=$("redo").disabled=true;
  ready=true;$("generate").disabled=false;
  new ResizeObserver(()=>{if(!drag)fit()}).observe(canvas);
  document.fonts.ready.then(()=>{wires();fit()});
}
init().catch(report);
})();
