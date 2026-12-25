"use strict";
(() => {
const $=id=>document.getElementById(id),en=I18N.lang==="en",t=(a,b)=>en?b:a;
const el=(tag,txt,cls)=>{const x=document.createElement(tag);if(txt!=null)x.textContent=txt;if(cls)x.className=cls;return x};
const kinds={"":t("所有类型","All types"),loop:t("收敛迭代","Iteration"),grid:t("整图扫描","Graph sweep"),workflow:t("工作流","Workflow"),experiment:t("自动化实验","Experiment"),job:t("单次计算","Single job"),study:t("拉杆扫描","Bar study")};
const state=s=>en?s:({done:"已完成",running:"运行中",queued:"排队",interrupted:"中断",failed:"失败",cancelled:"已取消",blocked:"受阻",timeout:"超时",cancelling:"取消中"})[s]||s;
const colors=["#1457df","#00837f","#944bc1","#c15d12"],letter=i=>"ABCD"[i];
const time=x=>new Date(x*1000).toLocaleString(I18N.loc,{hour12:false});
const num=(n,d=7)=>Number.isFinite(n)?String(Number(n.toPrecision(d))):"—";
const msg=x=>{$("message").textContent=x||"";$("message").hidden=!x};
if(en){for(const x of document.querySelectorAll("[data-en]"))x.textContent=x.dataset.en;$("search").placeholder="Project or ID";document.title="Results · AgentHub"}
for(const [k,v] of Object.entries(kinds))$("kind").add(new Option(v,k));
const measures={value:t("指标值","Value"),abs_error:t("绝对误差","Absolute error"),rel_error:t("相对误差 (%)","Relative error (%)"),order:t("收敛阶","Order")};
const chosen=new Map();
let page=1,queryId=0,itemId=0,searchTimer,series=[],grouped=[],lastKey="",manualMeasure=false;
const endpoint=(params)=>"/api/results?"+new URLSearchParams(params);
async function get(data){
  const res=await fetch(endpoint(data),{cache:"no-store"});
  const body=await res.json();if(!res.ok)throw Error(body.error||res.statusText);return body;
}
async function list(){
  const rev=++queryId;
  try{
    const data=await get({kind:$("kind").value,query:$("search").value.trim(),page});
    if(rev!==queryId)return;
    const items=$("items");items.replaceChildren();
    for(const run of data.items){
      const x=el("button");x.dataset.id=run.id;x.title=run.id;
      x.append(el("b",run.project),el("small",kinds[run.kind]+" · "+time(run.created_at)),el("small",[
        run.metric||run.case_id,run.status?state(run.status):""].filter(Boolean).join(" · ")));
      x.onclick=()=>toggle(run.id);items.append(x);
    }
    if(!data.items.length)items.append(el("small",t("没有匹配的记录","No records")));
    $("prev").disabled=page===1;$("next").disabled=!data.more;$("page").textContent=page;mark();
  }catch(e){if(rev===queryId)msg(e.message)}
}
function mark(){
  for(const x of $("items").children)if(x.dataset.id){
    x.classList.toggle("picked",chosen.has(x.dataset.id));x.setAttribute("aria-pressed",String(chosen.has(x.dataset.id)));
  }
}
function toggle(id){
  msg("");
  if(chosen.has(id))chosen.delete(id);
  else if(chosen.size===4)return msg(t("对比上限为四条，请先移除一条。","Remove a run before adding a fifth."));
  else chosen.set(id,null);
  for(const id of ["csv","json","print"])$(id).disabled=true;
  mark();refresh();
}
async function refresh(){
  const rev=++itemId;
  try{
    const values=await Promise.all([...chosen.keys()].map(async id=>{
      try{return await get({id})}catch(e){return {id,missing:e.message}}
    }));
    if(rev!==itemId)return;
    for(const run of values) {
      if(run.missing){msg(run.missing);chosen.delete(run.id)}
      else chosen.set(run.id,run);
    }
    const query=new URLSearchParams();for(const id of chosen.keys())query.append("id",id);
    history.replaceState(null,"",location.pathname+(query.size?"?"+query:""));
    draw();mark();
  }catch(e){msg(e.message)}
}
$("refresh").onclick=()=>{msg("");list();refresh()};
$("prev").onclick=()=>{page--;list()};$("next").onclick=()=>{page++;list()};
$("search").oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{page=1;list()},200)};
$("kind").onchange=()=>{page=1;list()};
function rows(){
  const items=[];
  [...chosen.values()].forEach((run,i)=>{
    if(!run)return;
    const add=row=>items.push({run,row,i,key:JSON.stringify([row.case_id,row.metric,row.unit])});
    const targets=new Set(run.rows.map(r=>JSON.stringify([r.job_id,r.metric])));
    run.rows.forEach(add);
    for(const {metrics,units,...source} of run.sources||[]){
      for(const [metric,unit] of Object.entries(units)){
        const value=Object.hasOwn(metrics,metric)?metrics[metric]:null;
        if(!targets.has(JSON.stringify([source.job_id,metric])))add({...source,metric,value,unit});
      }
    }
  });
  return items;
}
function draw(){
  const selected=$("chosen");selected.replaceChildren();
  [...chosen.values()].forEach((d,i)=>{
    const line=el("div"),head=el("div",null,"row"),badge=el("span",letter(i),"key");
    badge.style.background=colors[i];
    head.append(badge,el("b",d.project),el("span",kinds[d.kind]+" · "+state(d.status)));
    if(d.total){
      const count=d.completed??new Set(d.rows.filter(r=>!["running","queued","cancelling"].includes(r.status)).map(r=>r.case_no)).size;
      const early=d.kind==="loop"&&d.status==="done"&&count<d.total;
      head.append(el("span",count+" / "+d.total+(early?t(" · 达标早停"," · Stopped on tolerance"):"")));
    }
    head.append(el("span",null,"space"));
    if(d.status==="running"&&["loop","grid"].includes(d.kind)){
      const stop=el("button",t("取消实验","Cancel batch"),"danger");
      stop.onclick=async()=>{
        if(!confirm(t("停止当前工作流和后续各组？","Stop current and pending workflows?")))return;
        try{
          const r=await fetch("/api/series/"+d.id+"/cancel",{method:"POST",headers:{"X-AgentHub":"1","Content-Type":"application/json"},body:"{}"});
          if(!r.ok)throw Error((await r.json()).error);refresh();list();
        }catch(e){msg(e.message)}
      };
      head.append(stop);
    }
    const remove=el("button",t("移除","Remove"));remove.onclick=()=>toggle(d.id);head.append(remove);
    line.append(head,el("small",time(d.created_at)+" · "+d.id));
    if(d.axes)line.append(el("small",Object.entries(d.axes).map(([k,v])=>k+" = ["+v.join(", ")+"]").join("  ·  ")));
    if(d.error)line.append(el("p",d.error,"bad"));
    selected.append(line);
  });
  $("empty-state").hidden=chosen.size>0;
  series=rows();
  const metrics=new Map(series.map(({key,row:r})=>[key,r.case_id+" · "+r.metric+(r.unit?" ("+r.unit+")":"")]));
  const select=$("metric"),old=select.value;
  select.replaceChildren(...[...metrics].map(([k,v])=>new Option(v,k)));
  if(metrics.has(old))select.value=old;
  $("chart-panel").hidden=$("measurements").hidden=!series.length;
  for(const id of ["csv","json","print"])$(id).disabled=!chosen.size;
  if(series.length)measure();
}
function measure(){
  const key=$("metric").value,select=$("quantity");
  if(key!==lastKey)manualMeasure=false;
  const old=manualMeasure?select.value:"";lastKey=key;
  grouped=series.filter(x=>x.key===key);
  const fields=Object.keys(measures).filter(k=>k==="value"||grouped.some(x=>Number.isFinite(x.row[k])));
  select.replaceChildren(...fields.map(k=>new Option(measures[k],k)));
  select.value=fields.includes(old)?old:fields.includes("abs_error")&&grouped.some(x=>x.run.kind==="loop"||x.run.convergence)?"abs_error":"value";
  table();plot();
}
$("metric").onchange=measure;$("quantity").onchange=()=>{manualMeasure=true;plot()};
function table(){
  const header=el("tr");
  for(const h of (en?["Run · point","Parameters","Value","Reference","Abs. error","Rel. error","Order","Outcome","Source"]:
    ["记录 · 序号","参数","指标值","参考值","绝对误差","相对误差","收敛阶","状态","来源"]))header.append(el("th",h));
  $("head").replaceChildren(header);$("rows").replaceChildren();
  for(const {run:d,row:r,i} of grouped){
    const tr=el("tr"),expanded=el("details"),params=el("td"),source=el("td");
    const keys=d.axes?Object.keys(d.axes):Object.keys(r.params);
    const short=keys.slice(0,2).map(k=>k+"="+r.params[k]).join(", ");
    expanded.append(el("summary",short||t("查看详情","Details")),el("pre",JSON.stringify(r,null,2)));
    params.append(expanded);
    const label=letter(i)+" · "+r.case_no+(r.node?" "+r.node:"")+(r.attempt>1?" #"+r.attempt:"");
    tr.append(el("td",label),params,el("td",num(r.value)),el("td",num(r.reference)),el("td",num(r.abs_error)),
      el("td",Number.isFinite(r.rel_error)?num(r.rel_error*100,5)+"%":"—"),el("td",num(r.order,5)));
    const mark=el("td",r.accepted===true?t("通过","Pass"):r.accepted===false?t("未达标","Outside"):state(r.status));
    if(r.error){mark.title=r.error;mark.className="bad"}
    if(r.accepted===false)mark.className="bad";tr.append(mark);
    const a=el("a",r.workflow_id?t("工作流","Graph"):t("作业","Job"));
    a.href="/results?id="+encodeURIComponent(r.workflow_id||r.job_id);source.append(a);tr.append(source);
    $("rows").append(tr);
  }
}
function plot(){
  const svg=$("plot");svg.replaceChildren();$("legend").replaceChildren();
  if(!grouped.length||!svg.clientWidth)return;
  const quantity=$("quantity").value,width=Math.max(300,svg.clientWidth),height=256;
  svg.setAttribute("viewBox","0 0 "+width+" "+height);svg.style.height=height+"px";
  function shape(tag,attributes,txt,parent=svg){
    const x=document.createElementNS("http://www.w3.org/2000/svg",tag);
    for(const [k,v] of Object.entries(attributes))x.setAttribute(k,String(v));
    if(txt!=null)x.textContent=txt;parent.append(x);return x;
  }
  const axes=new Set(grouped.map(x=>x.run.axis)),axis=axes.size===1?[...axes][0]:"";
  const lines=new Map();
  for(const {run,row:r,i} of grouped){
    const id=letter(i)+(r.node?" · "+r.node:"");
    if(!lines.has(id))lines.set(id,new Map());
    const val=r[quantity],points=lines.get(id),attempt=r.attempt??1;
    if((points.get(r.case_no)?.attempt??0)>attempt)continue;
    points.set(r.case_no,{attempt,x:axis?r.params[axis]:r.case_no,y:Number.isFinite(val)?val*(quantity==="rel_error"?100:1):null});
  }
  const all=[...lines.values()].flatMap(s=>[...s.values()]).filter(p=>Number.isFinite(p.y)&&Number.isFinite(p.x));
  if(!all.length){$("stats").textContent=t("暂无可绘制的数值","No measurements yet");svg.style.height="0";return}
  const xs=all.map(p=>p.x),ys=all.map(p=>p.y);
  const x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
  const ratio=(n,a,b)=>a===b ? .5 : (n-a)/(b-a);
  const X=x=>76+(width-108)*ratio(x,x0,x1),Y=y=>202-184*ratio(y,y0,y1);
  function label(x,y,txt,anchor="middle"){
    return shape("text",{x,y,"font-size":11,fill:"#576883","text-anchor":anchor},txt);
  }
  for(let k=0;k<=(y0===y1?0:4);k++){
    const v=y0+(y1-y0)*k/4, y=Y(v);
    shape("line",{x1:76,x2:width-32,y1:y,y2:y,stroke:"#dce4ef"});label(68,y+4,num(v,4),"end");
  }
  const coords=[...new Set(xs)].sort((a,b)=>a-b);
  let prev=-Infinity;
  for(const v of coords)if(X(v)-prev>52){label(X(v),223,num(v,5));prev=X(v)}
  label(width/2,248,axis||t("组序号","Point"));
  let idx=0;
  for(const [name,points] of lines){
    const color=colors[idx++%colors.length],legend=el("span","● "+name);legend.style.color=color;$("legend").append(legend);
    let last=null;
    for(const p of [...points.values()].sort((a,b)=>a.x-b.x)){
      if(!Number.isFinite(p.y)||!Number.isFinite(p.x)){last=null;continue}
      const x=X(p.x),y=Y(p.y);
      if(last)shape("line",{x1:last.x,x2:x,y1:last.y,y2:y,stroke:color,"stroke-width":2.4});
      const c=shape("circle",{cx:x,cy:y,r:4.7,fill:color,stroke:"white","stroke-width":1.5});
      shape("title",{},name+" · "+p.x+" → "+num(p.y,10),c);last={x,y};
    }
  }
  const partial=chosen.size-new Set(grouped.map(x=>x.i)).size;
  const versions=new Set(grouped.map(x=>x.row.digest).filter(Boolean));
  $("stats").textContent=$("metric").selectedOptions[0].textContent+" · "+measures[quantity]+" · "+num(y0)+" – "+num(y1)+
    (versions.size>1?t(" · 来源工程版本不同，请核对输入和模型。"," · Different solver snapshots. Check inputs and model assumptions."):"")+
    (partial?t(" · "+partial+" 条记录无此指标或单位不一致。"," · "+partial+" records omitted due to metric or unit mismatch."):"")+
    (grouped.some(x=>x.row.attempt>1)?t(" · 图中采用每组最后一次尝试。"," · Latest attempts plotted."):"");
}
function download(ext,body,mime){
  const a=el("a");a.href=URL.createObjectURL(new Blob([body],{type:mime}));a.download="agenthub-results."+ext;a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),2000);
}
function cell(v){
  let s=v==null?"":typeof v==="object"?JSON.stringify(v):String(v);
  if(typeof v==="string"&&/^[\s\u0000-\u001f]*[=+@\-]/.test(s))s="'"+s;
  return '"'+s.replaceAll('"','""')+'"';
}
$("csv").onclick=()=>{
  const keys=["case_no","node","case_id","metric","unit","value","reference","abs_error","rel_error","order","accepted","status","params","inputs","engine","digest","version","attempt","job_id","workflow_id","error"];
  const lines=[["id","project","kind","created_at","result_status",...keys],...series.map(({run:d,row:r})=>[d.id,d.project,d.kind,new Date(d.created_at*1000).toISOString(),d.status,...keys.map(k=>r[k])])];
  download("csv","\uFEFF"+lines.map(line=>line.map(cell).join(",")).join("\r\n"),"text/csv;charset=utf-8");
};
$("json").onclick=()=>download("json",JSON.stringify([...chosen.values()].filter(Boolean),null,2),"application/json");
$("print").onclick=()=>window.print();
new ResizeObserver(plot).observe($("chart-panel"));
for(const id of new URLSearchParams(location.search).getAll("id").slice(0,4))if(id)chosen.set(id,null);
list();refresh();
setInterval(()=>{if(!document.hidden&&[...chosen.values()].some(d=>d?.status==="running"||d?.status==="queued"||d?.status==="cancelling")){refresh();list()}},2500);
})();
