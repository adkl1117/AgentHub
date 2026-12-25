/* Pure workflow operations. Display coordinates stay outside the solver graph. */
"use strict";
const Graph = (() => {
  const numeric = p => ["number","integer"].includes(p?.type);
  const object = x => !!x && typeof x === "object" && !Array.isArray(x);
  const own = (o,k) => Object.hasOwn(o || {},k) ? o[k] : undefined;
  const fail = (zh,en) => { throw Error(typeof I18N !== "undefined" && I18N.lang==="en" ? en : zh); };
  const id = s => typeof s==="string" && /^[a-zA-Z][a-zA-Z0-9_-]{0,47}$/.test(s);
  function edges(nodes) {
    const links=[];
    for (const n of nodes) {
      for (const type of ["bind","files"]) {
        for (const [input,path] of Object.entries(n[type]||{})) {
          if (typeof path!=="string" || path.indexOf(".")<=0) fail("无效来源","Invalid source");
          const dot=path.indexOf(".");
          links.push({type,from:path.slice(0,dot),output:path.slice(dot+1),to:n.name,input});
        }
      }
      for (const from of n.depends_on||[]) links.push({from,to:n.name,type:"depends_on",output:"",input:""});
    }
    return links;
  }
  function check(nodes,cases) {
    if (!Array.isArray(nodes)||nodes.length>16) fail("最多 16 个节点","Up to 16 nodes");
    const specs=new Map();
    for (const n of nodes) {
      if (!object(n)||!id(n.name)||specs.has(n.name)) fail("节点名无效或重复","Invalid or duplicate node ID");
      if (Object.keys(n).some(k=>!["name","case_id","params","bind","files","depends_on","priority","threads","timeout_sec"].includes(k)) ||
          ["params","bind","files"].some(k=>k in n&&!object(n[k])) ||
          ("depends_on" in n && (!Array.isArray(n.depends_on)||!n.depends_on.every(id))))
        fail("节点字段不正确","Invalid node fields");
      const c=typeof n.case_id==="string" && own(cases,n.case_id);
      if (!c?.available) fail(n.name+" 工程未登记或不可用",n.name+" is unavailable");
      specs.set(n.name,c);
      for (const [k,v] of Object.entries(n.params||{})) {
        const p=own(c.parameters,k),choices=p?.choices || own(c.files,k);
        if (Object.hasOwn(n.bind||{},k)) fail("固定值与连线重复 "+k,"Input is already bound: "+k);
        if (choices ? !choices.includes(v) : numeric(p) ?
          typeof v!=="number"||!Number.isFinite(v)||Math.abs(v)>1e150||v<p.min||v>p.max||(p.type==="integer"&&!Number.isSafeInteger(v))
          : p?.type!=="boolean"||typeof v!=="boolean") fail("无效参数 "+n.name+"."+k,"Invalid parameter "+n.name+"."+k);
      }
      for (const [key,max] of [["threads",4],["priority",9],["timeout_sec",3600]])
        if (key in n&&(!Number.isInteger(n[key])||n[key]<1||n[key]>max)) fail("资源设置无效","Invalid resources");
    }
    const deps=new Map(nodes.map(n=>[n.name,new Set()]));
    for (const link of edges(nodes)) {
      const a=specs.get(link.from), b=specs.get(link.to);
      if (!a) fail("来源节点不存在","Missing source");
      if (link.type==="bind") {
        const p=own(b.parameters,link.input),m=own(a.metrics,link.output);
        if (!numeric(p)||!m) fail("请选择数值端口","Choose numeric ports");
        if (m.unit&&p.unit&&m.unit!==p.unit) fail("单位不符 "+m.unit+" / "+p.unit,"Unit mismatch "+m.unit+" / "+p.unit);
      }
      if (link.type==="files" && (!a.artifacts.includes(link.output)||!b.inputs.includes(link.input)))
        fail("文件端口不匹配","Invalid file port");
      deps.get(link.to).add(link.from);
    }
    const levels=[];
    while (deps.size) {
      const ready=[...deps.keys()].filter(k=>[...deps.get(k)].every(src=>!deps.has(src)));
      if (!ready.length) fail("连线会形成闭环，请用迭代模式","Cycle detected. Use iteration mode.");
      levels.push(ready);
      ready.forEach(k=>deps.delete(k));
    }
    return levels;
  }
  function unlink(nodes,e) {
    const n=nodes.find(x=>x.name===e.to);
    if(e.type==="depends_on") n.depends_on=n.depends_on.filter(x=>x!==e.from);
    else delete n[e.type][e.input];
  }
  function connect(nodes,a,b) {
    if(a.side==="in") [a,b]=[b,a];
    if(a.side!=="out"||b.side!=="in"||a.type!==b.type)
      fail("请连接同类输出和输入端口","Connect matching input and output ports");
    const n=nodes.find(x=>x.name===b.name);
    if(a.type==="depends_on") {
      n.depends_on=[...new Set([...(n.depends_on||[]),a.name])];
    } else {
      n[a.type] ||= {};
      Object.defineProperty(n[a.type],b.key,{value:a.name+"."+a.key,enumerable:true,configurable:true,writable:true});
      if(a.type==="bind"&&n.params) delete n.params[b.key];
    }
  }
  function rename(nodes,old,name) {
    if (!id(name)||nodes.some(n=>n.name===name&&name!==old)) fail("节点名无效或重复","Invalid or duplicate name");
    for (const e of edges(nodes).filter(e=>e.from===old)) {
      const n=nodes.find(x=>x.name===e.to);
      if (e.type==="depends_on") n.depends_on=n.depends_on.map(x=>x===old?name:x);
      else n[e.type][e.input]=name+"."+e.output;
    }
    nodes.find(x=>x.name===old).name=name;
  }
  function remove(nodes,name) {
    edges(nodes).filter(e=>e.from===name).forEach(e=>unlink(nodes,e));
    nodes.splice(nodes.findIndex(n=>n.name===name),1);
  }
  return {numeric,own,edges,check,connect,unlink,rename,remove};
})();
if (typeof module!=="undefined") module.exports=Graph;
