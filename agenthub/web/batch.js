"use strict";
window.openBatch=({project,nodes,cases,modal,request,t})=>{
  const el=(tag,txt)=>{const x=document.createElement(tag);if(txt!=null)x.textContent=txt;return x};
  const field=(id,title,choices,value)=>{
    const label=el("label",title),x=el(choices?"select":"input");
    x.id="batch-"+id;
    for(const [key,name] of choices||[])x.add(new Option(name||key,key));
    if(value!=null)x.value=value;
    label.append(x);x.box=label;return x;
  };
  const notes=el("small",project+" · "+nodes.length+t(" 个节点，每组都运行整个工作流。"," nodes. Every point runs the complete graph."));
  const axes=[],metrics=[];
  for(const n of nodes){
    const c=cases[n.case_id];
    for(const [k,s] of Object.entries(c.parameters)){
      if(!Graph.numeric(s)||Object.hasOwn(n.bind||{},k))continue;
      if(n.case_id==="modal"&&n.files?.["section.csv"]&&["length","area"].includes(k))continue;
      axes.push([n.name+"."+k,n.name+"."+k+(s.unit?" ("+s.unit+")":"")]);
    }
    for(const [k,s] of Object.entries(c.metrics))metrics.push([n.name+"."+k,n.name+"."+k+(s.unit?" ("+s.unit+")":"")]);
  }
  if(!axes.length)throw Error(t("没有可调整的数值参数","No unbound numeric inputs"));
  const beam=nodes.find(n=>n.case_id==="cantilever")?.name;
  const mode=field("mode",t("运行方式","Mode"),[["loop",t("收敛迭代 · 达标即停","Iterate until accepted")],["grid",t("多轴扫描 · 跑完所有组合","Grid sweep · all combinations")]],beam?"loop":"grid");
  const metric=field("metric",t("目标指标","Response"),metrics,beam?beam+".tip":metrics[0][0]);
  const box=el("div"),more=el("button",t("＋ 添加扫描轴","+ Add axis")),count=el("small");
  more.type="button";more.className="outline";
  const ref=field("reference",t("独立参考值","Independent reference"),[["analytic",t("示例解析解","Example solution")],["constant",t("指定常数","Constant")],["formula",t("目标节点参数公式","Target node formula")],["none",t("仅扫描","No reference")]]);
  const source=field("source",t("常数或公式","Constant or formula"),null,"");
  const rt=field("rtol",t("相对容限 (0.01 = 1%)","Relative tolerance"),null,"0.01");
  const at=field("atol",t("绝对容限","Absolute tolerance"),null,"0");
  const pair=el("div");pair.style.cssText="display:grid;grid-template-columns:1fr 1fr;gap:12px";pair.append(rt.box,at.box);
  const rows=[];
  const matrix=()=>{
    const result={};let total=1;
    for(const row of rows){
      const name=row.axis.value,vs=row.values.value.split(/[,，]/).map(s=>s.trim());
      if(Object.hasOwn(result,name))throw Error(t("扫描轴不能重复","Duplicate axis"));
      if(vs.some(x=>!x||!Number.isFinite(Number(x))))throw Error(t("请输入用逗号分隔的数值","Enter comma-separated numbers"));
      total*=vs.length;result[name]=vs.map(Number);
    }
    if(total>32)throw Error(t("最多 32 组","At most 32 points"));
    return {result,total};
  };
  function update(){
    const loop=mode.value==="loop";
    more.hidden=loop||rows.length===axes.length;
    ref.options[3].disabled=loop;
    if(loop&&ref.value==="none")ref.value="constant";
    source.box.hidden=!["constant","formula"].includes(ref.value);pair.hidden=ref.value==="none";
    try{
      const {total}=matrix();
      count.className="";count.textContent=(loop?t("上限 ","At most "):t("共 ","Total "))+total+t(" 组"," points")+(loop?t(" · 使用严格单调的正数列，首次达标即停止。"," · Strictly monotonic positive values. Stop on acceptance."):"");
    }catch(e){count.className="bad";count.textContent=e.message}
  }
  function defaults(){
    const target=nodes.find(n=>n.name===metric.value.split(".")[0]);
    ref.value=["cantilever","section","thermal","modal"].includes(target.case_id)?"analytic":mode.value==="grid"?"none":"constant";
    update();
  }
  function append(){
    const used=rows.map(r=>r.axis.value);
    const key=(!rows.length&&axes.some(x=>x[0]===beam+".elements"))?beam+".elements":axes.find(x=>!used.includes(x[0]))?.[0];
    if(!key)return;
    const axis=field("axis"+rows.length,t("扫描轴","Axis"),axes,key);
    const values=field("values"+rows.length,t("取值，用逗号隔开","Values, comma separated"));
    const line=el("div");line.style.cssText="display:grid;grid-template-columns:1fr 1.15fr auto;align-items:end;gap:8px;margin-bottom:8px";
    function seed(){
      const [id,k]=axis.value.split("."),n=nodes.find(v=>v.name===id);
      const value=Graph.own(n.params,k)??cases[n.case_id].parameters[k].default;
      values.value=k==="elements"?"2,4,8,16":String(value);
      update();
    }
    const row={line,axis,values};rows.push(row);
    axis.onchange=seed;values.oninput=update;line.append(axis.box,values.box);
    if(rows.length>1){
      const remove=el("button","×");remove.type="button";remove.title=t("移除此轴","Remove axis");
      remove.onclick=()=>{line.remove();rows.splice(rows.indexOf(row),1);update()};line.append(remove);
    }
    box.append(line);seed();
  }
  mode.onchange=()=>{if(mode.value==="loop")for(const row of rows.splice(1))row.line.remove();defaults()};
  ref.onchange=update;metric.onchange=defaults;more.onclick=append;append();defaults();
  modal(t("整图迭代与扫描","Workflow experiments"),[notes,mode.box,metric.box,box,count,more,ref.box,source.box,pair],async()=>{
    const number=x=>{if(!x.value.trim()||!Number.isFinite(Number(x.value)))throw Error(t("请核对数值","Check numeric input"));return Number(x.value)};
    const reference=ref.value==="none"?null:ref.value==="constant"?number(source):ref.value==="formula"?{formula:source.value.trim()}:"analytic";
    const data=await request("/api/series",{project,nodes,mode:mode.value,axes:matrix().result,metric:metric.value,reference,
      rtol:reference===null?0:number(rt),atol:reference===null?0:number(at)});
    location.assign("/results?id="+encodeURIComponent(data.id));
  },t("运行实验","Start experiment"));
};
