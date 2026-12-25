/* Reviewed workflow suggestions. This dialog cannot submit a solver job. */
(() => {
  "use strict";
  const t = (zh,en) => window.I18N?.lang === "en" ? en : zh;
  const css = `
#planner-dialog{color-scheme:light;width:min(560px,calc(100vw - 28px));max-width:none;box-sizing:border-box;
  background:white;color:#112348;max-height:92dvh;overflow:auto;box-shadow:0 18px 80px #0e234030;
  border:1px solid #d5deef;border-radius:16px;padding:22px;font:14px/1.5 "Segoe UI","Microsoft YaHei",sans-serif}
#planner-dialog::backdrop{background:#07183655;backdrop-filter:blur(2px)}
#planner-dialog *{box-sizing:border-box} #planner-dialog [hidden]{display:none!important}
#planner-dialog h2{color:#102041;font-weight:650;font-size:19px;margin:0}
#planner-dialog .pl-row{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
#planner-dialog .pl-note{font-size:13px;color:#516581;margin:7px 0 15px;overflow-wrap:anywhere}
#planner-dialog fieldset{margin:0;border:0;padding:0;min-width:0}
#planner-dialog label{display:block;color:#22395d;font:inherit;font-weight:600;margin:12px 0 5px}
#planner-dialog textarea,#planner-dialog input[type=number]{display:block;width:100%;margin-top:5px;border:1px solid #c8d4e5;background:white;color:#112348;padding:8px;border-radius:7px;resize:vertical;font:inherit;font-weight:400}
#planner-dialog input[type=number]{width:134px;display:inline-block;margin-left:10px}
#planner-dialog .pl-cases{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(204px,100%),1fr));gap:7px;max-height:142px;overflow:auto;}
#planner-dialog .pl-cases label{padding:7px;display:flex;align-items:center;gap:8px;font-size:13px;overflow-wrap:anywhere;margin:0;background:#f4f7fc;border-radius:6px;cursor:pointer;font-weight:400}
#planner-dialog input[type=checkbox]{width:16px;height:16px;margin:0;accent-color:#165dff;flex:none}
#planner-dialog button{background:white;color:#173c7b;border:1px solid #cad6eb;border-radius:8px;padding:8px 14px;cursor:pointer;font:inherit;white-space:normal;height:auto}
#planner-dialog button.pl-main{background:#155dfb;color:white;border-color:#155dfb}
#planner-dialog button:hover{filter:brightness(.94)}
#planner-dialog button:disabled{opacity:.55;cursor:default}
#planner-dialog pre{max-height:250px;white-space:pre-wrap;overflow:auto;font:12px/1.5 Consolas,monospace;padding:12px;background:#f4f7fc;border-radius:8px;overflow-wrap:anywhere}
#planner-dialog .pl-footer{display:flex;justify-content:flex-end;flex-wrap:wrap;gap:8px}
#planner-dialog .pl-status{margin:12px 0;font-size:13px;color:#1752b4;overflow-wrap:anywhere}
#planner-dialog .pl-status[data-warn=true]{color:#a2332d}
#planner-dialog .pl-close{border:0;font:22px/1 Arial;padding:4px 8px}
@media(max-width:500px){#planner-dialog{padding:15px}}
`;
  function el(parent,tag,text="",cls=""){
    const node=document.createElement(tag);
    node.className=cls;
    node.textContent=text;
    parent.append(node);
    return node;
  }
  async function request(url,body){
    const res=await fetch(url,body===undefined ? {cache:"no-store"} : {
      method:"POST",headers:{"X-AgentHub":"1","Content-Type":"application/json"},body:JSON.stringify(body)
    });
    const data=await res.json();
    if(!res.ok || (data.error && !data.id)) throw new Error(data.error || "HTTP "+res.status);
    return data;
  }
  const key="agenthub.planner.active";
  let active="";
  try{active=sessionStorage.getItem(key)||"";}catch{}
  if(!/^project-[0-9a-f]{6}$/.test(active))active="";
  function remember(id){
    active=id;
    try{if(id)sessionStorage.setItem(key,id);else sessionStorage.removeItem(key);}catch{}
  }
  window.openPlanner=async ({project,apply})=>{
    if(document.getElementById("planner-dialog")) return;
    const dialog=el(document.body,"dialog");
    dialog.id="planner-dialog";
    dialog.setAttribute("translate","no");
    dialog.setAttribute("aria-labelledby","planner-heading");
    el(dialog,"style",css);
    const head=el(dialog,"div","","pl-row");
    el(head,"h2",t("生成工作流","Generate workflow")).id="planner-heading";
    const close=el(head,"button","×","pl-close");
    close.setAttribute("aria-label",t("关闭","Close"));
    const form=el(dialog,"form");
    const fields=el(form,"fieldset");
    const title=String(project||"").trim()||t("科研工作流","Workflow");
    el(fields,"div",title+" · "+t("勾选可供 Codex 使用的工程。","Choose the cases Codex may use."),"pl-note");
    const choices=el(fields,"div","","pl-cases");
    const label=el(fields,"label",t("研究目标","Research goal"));
    const goal=el(label,"textarea");
    goal.id="planner-goal";goal.rows=3;goal.required=true;goal.maxLength=800;
    goal.placeholder=t("例如，用 40 × 70 × 1200 mm 矩形截面计算悬臂梁端部挠度和一阶固有频率。",
      "Example: Use a 40 × 70 × 1200 mm rectangular beam to compute tip deflection and the first natural frequency.");
    const budget=el(el(fields,"label",t("Token 预算","Token budget")),"input");
    budget.type="number";budget.id="planner-budget";budget.min="1";budget.max="1000000";budget.value="120000";budget.required=true;
    el(fields,"div",t("将向模型发送目标、所选工程的接口、默认值和文件名。请排除敏感信息。已开始的调用可能超出预算。生成草稿不会启动计算。",
      "The goal, selected interfaces, defaults and file names go to the model. Omit private data. A running call may exceed the budget. No solvers will start."),"pl-note");
    const status=el(form,"div","","pl-status");status.setAttribute("role","status");
    const info=el(form,"div","","pl-note");
    const preview=el(form,"pre");preview.hidden=true;
    const buttons=el(form,"div","","pl-footer");
    function action(text,id,main=false){
      const b=el(buttons,"button",text,main?"pl-main":"");b.type="button";b.id="planner-"+id;return b;
    }
    const back=action(t("重新填写","New draft"),"back");
    const cancel=action(t("取消生成","Cancel generation"),"cancel");
    const load=action(t("确认替换画布","Replace canvas"),"apply",true);
    const send=action(t("确认生成并使用额度","Generate and use quota"),"submit",true);
    send.type="submit";send.disabled=true;
    back.hidden=cancel.hidden=load.hidden=true;
    let timer,revision=0,submitting=false;
    const endpoint=()=>"/api/planner/"+encodeURIComponent(active);
    function notice(message,warn=false){
      status.textContent=message;
      status.dataset.warn=String(warn);
    }
    function failed(err){
      notice(err.message,true);
      cancel.hidden=true;
      back.hidden=false;
      send.hidden=true;
      info.textContent=active ? active+" · "+t("关闭后重开可查询。重新填写不会取消已有任务。","Reopen to check. A new draft won't stop this task.") :
        t("若提交时断线，请先核对合作项目。","If disconnected during submission, check Projects before retrying.");
    }
    function show(data){
      fields.hidden=true;
      send.hidden=true;
      const running=data.status==="running", ready=data.status==="done"&&data.nodes.length>0;
      remember(running||ready ? data.id : "");
      cancel.hidden=!running;
      back.hidden=running;
      info.textContent=data.project+" · "+data.id+" · "+data.tokens_used+" / "+data.token_budget+" tokens";
      if(running){
        notice(data.error||t("Codex 正在生成和独立审查。关闭窗口后仍会继续。","Drafting and reviewing. Closing this dialog will not stop the task."),!!data.error);
        timer=setTimeout(()=>update(false),2200);
      }else if(ready){
        notice(t("独立审查与本机校验通过。核对节点后再替换当前画布，运行需另行提交。","Review and local checks passed. Verify the nodes before replacing the canvas. Running is a separate step."));
        if(data.review)info.textContent+=" · "+data.review.reviewer_call+" ("+data.review.effort+")";
        preview.textContent=JSON.stringify(data.nodes,null,2);preview.hidden=false;
        load.hidden=false;
        load.onclick=async ()=>{
          if(load.disabled)return;
          back.disabled=load.disabled=true;
          try{
            const checked=await request(endpoint());
            if(!dialog.open)return;
            if(checked.status!=="done" || JSON.stringify(checked.nodes,null,2)!==preview.textContent) {
              throw new Error(checked.error||t("草稿已变化，请重新核对。","Draft changed. Review it again."));
            }
            await apply(checked.nodes);
            remember("");dialog.close();
          }catch(err){notice(err.message,true);back.disabled=load.disabled=false;}
        };
      }else{
        notice(data.error||t("已取消生成","Generation cancelled"),!!data.error);
      }
    }
    async function update(stop){
      clearTimeout(timer);
      const turn=++revision;
      if(stop)cancel.disabled=true;
      try{
        const data=stop ? await request(endpoint()+"/cancel",{}) : await request(endpoint());
        if(dialog.open && turn===revision)show(data);
      }catch(err){if(dialog.open && turn===revision)failed(err);}
    }
    cancel.onclick=()=>update(true);
    back.onclick=()=>{remember("");dialog.close();dialog.remove();window.openPlanner({project,apply});};
    close.onclick=()=>dialog.close();
    dialog.oncancel=ev=>{if(submitting)ev.preventDefault();};
    dialog.onclose=()=>{clearTimeout(timer);dialog.remove();};
    form.onsubmit=async ev=>{
      ev.preventDefault();
      if(send.disabled||send.hidden||submitting||!form.reportValidity())return;
      const case_ids=Array.from(choices.querySelectorAll("input:checked"),item=>item.value);
      if(!goal.value.trim()||case_ids.length<1||case_ids.length>16){
        notice(t("填写研究目标，并选择 1–16 个可用工程。","Enter a goal and select 1–16 cases."),true);
        return;
      }
      submitting=true;close.disabled=send.disabled=fields.disabled=true;
      notice(t("正在创建审查任务…","Starting review…"));
      try{
        show(await request("/api/planner",{project:title,goal:goal.value.trim(),token_budget:Number(budget.value),case_ids}));
      }catch(err){failed(err);}
      finally{submitting=false;close.disabled=false;}
    };
    dialog.showModal();
    if(active){
      fields.hidden=send.hidden=true;
      await update(false);
      return;
    }
    try{
      const data=await request("/api/engineering");
      const list=Object.values(data.cases).filter(c=>c.available);
      for(const c of list){
        const row=el(choices,"label"),box=el(row,"input");
        box.type="checkbox";box.value=c.id;box.checked=list.length<=16;
        el(row,"span",c.label+" · "+c.id);
      }
      if(list.length)send.disabled=false;
      else notice(t("请先登记可用的计算工程。","Register a working case first."),true);
    }catch(err){failed(err);}
  };
})();
