/* Optional Edge smoke test. All requests are intercepted, including model calls. */
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const source = name => path.resolve(__dirname, "../agenthub/web", name);
const url = "http://127.0.0.1:18888/";
const cases = {square:{available:true,id:"square",label:"<square>"},private:{id:"private",label:"Private",available:true}};
const nodes = [{name:"a",case_id:"square",params:{x:4}}];
const base = {id:"project-abcdef",project:"Probe",nodes:[],tokens_used:0,token_budget:1000,status:"running"};
const done = {...base,nodes,status:"done",tokens_used:100,review:{reviewer_call:"call-f00000",effort:"high"}};

async function scenario(browser,width,lang){
  const page = await browser.newPage({viewport:{width,height:760}});
  const errors = [], sent = [];
  let outcome = done;
  page.setDefaultTimeout(7500);
  page.on("pageerror",err=>errors.push(err.message));
  await page.route("**/*",route=>{
    const req = route.request(), endpoint = req.url().slice(url.length);
    if(req.url()===url)return route.fulfill({contentType:"text/html",body:"<!doctype html><button id='launch'>Open</button>"});
    if(endpoint==="api/engineering")return route.fulfill({json:{cases}});
    if(endpoint==="api/planner"){
      sent.push({body:req.postDataJSON(),csrf:req.headers()["x-agenthub"]});
      return route.fulfill({json:base});
    }
    if(endpoint==="api/planner/"+base.id)return route.fulfill({json:outcome});
    if(endpoint==="api/planner/"+base.id+"/cancel")return route.fulfill({json:{...base,status:"cancelled"}});
    errors.push(endpoint);return route.abort();
  });
  await page.goto(url);
  await page.addStyleTag({path:source("studio.css")});
  await page.addScriptTag({path:source("planner.js")});
  await page.evaluate(lang=>{
    window.I18N={lang};
    window.applied=[];
    document.querySelector("#launch").onclick=()=>openPlanner({project:"Probe",apply:items=>applied.push(items)});
  },lang);
  const click=name=>page.locator("#planner-"+name).click();
  async function draft(){
    await page.locator("#launch").click();
    await page.locator('input[value="private"]').uncheck();
    await page.locator("#planner-goal").fill("square x");
    await page.locator("#planner-budget").fill("1000");
    await click("submit");
    await page.locator("#planner-cancel").waitFor();
    assert.deepEqual(sent.at(-1),{csrf:"1",body:{project:"Probe",goal:"square x",case_ids:["square"],token_budget:1000}});
  }
  await draft();
  await page.locator("#planner-apply").waitFor();
  assert.equal(await page.locator("#planner-dialog square").count(),0);
  assert.deepEqual(await page.evaluate(()=>applied),[]);
  assert.equal(await page.locator("#planner-dialog").evaluate(d=>d.scrollWidth<=d.clientWidth+1),true);
  assert.deepEqual(JSON.parse(await page.locator("#planner-dialog pre").textContent()),nodes);
  outcome={...base,status:"rejected",error:"modified"};
  await click("apply");
  await page.getByText("modified").waitFor();
  assert.deepEqual(await page.evaluate(()=>applied),[]);
  outcome=done;
  await page.keyboard.press("Escape");
  await page.locator("#planner-dialog").waitFor({state:"detached"});
  await page.locator("#launch").click();
  await click("apply");
  await page.locator("#planner-dialog").waitFor({state:"detached"});
  assert.deepEqual(await page.evaluate(()=>applied),[nodes]);
  assert.equal(sent.length,1);
  await draft();
  await click("cancel");
  await page.locator("#planner-back").waitFor();
  assert.deepEqual(await page.evaluate(()=>applied),[nodes]);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log("Planner dialog OK",lang,width);
}

(async()=>{
  const browser=await chromium.launch({channel:"msedge",headless:true});
  try{await scenario(browser,1366,"zh");await scenario(browser,390,"en");}
  finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
