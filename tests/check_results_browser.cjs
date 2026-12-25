const {chromium}=require("playwright"),assert=require("node:assert/strict");
(async()=>{
  const b=await chromium.launch({channel:"msedge",headless:true});
  const [port,dir,series,exp]=process.argv.slice(2);
  try{
    const page=await b.newPage(),q=s=>page.locator(s);
    page.setDefaultTimeout(7500);
    const base="http://127.0.0.1:"+port;
    await page.goto(base+"/results?id="+series);
    await q("#plot circle").nth(2).waitFor();
    assert.equal(await q("#quantity").inputValue(),"abs_error");
    assert.deepEqual(await q("#plot circle title").allTextContents(),["A · n · 2 → 0.25","A · n · 4 → 0.0625","A · n · 8 → 0.015625"]);
    await q('#items button[data-id="'+exp+'"]').click();
    await q("#rows tr").nth(4).waitFor();
    await q("#metric").selectOption({label:"case · stress (MPa)"});
    for(const media of ["screen","print"]){
      await page.emulateMedia({media});
      assert.equal(await q("#rows tr:visible").count(),5);
      assert.deepEqual(await q("#rows tr td:nth-child(3)").allTextContents(),["20","40","80","20","40"]);
      assert((await q("#stats").innerText()).includes("stress (MPa)"));
      assert(!(await q("#stats").innerText()).includes("tip"));
    }
    await page.emulateMedia({media:"screen"});
    for(const ext of ["csv","json"]){
      const wait=page.waitForEvent("download");await q("#"+ext).click();
      await (await wait).saveAs(dir+"/report."+ext);
    }
    await q("#kind").selectOption("job");
    await q("#items button").nth(2).waitFor();
    for(let i=0;i<3;i++)await q("#items button").nth(i).click();
    await q("#message").waitFor();
    await q("#chosen>div").nth(3).waitFor();assert.equal(await q("#chosen>div").count(),4);
    console.log("Early stop, plot, print, tabulation, fifth selection OK");
    await page.route("**/api/results?id="+exp,async route=>{
      const response=await route.fetch(),data=await response.json();
      data.rows.unshift({...data.rows[0],job_id:"retry",attempt:2,abs_error:.03125,value:.96875});
      data.sources.unshift({...data.sources[0],job_id:"retry",attempt:2,metrics:{tip:.96875}});
      await route.fulfill({response,json:data});
    });
    await page.goto(base+"/results?id="+exp);
    await q("#plot circle").nth(1).waitFor();
    assert.deepEqual(await q("#plot circle title").allTextContents(),["A · 2 → 0.03125","A · 4 → 0.0625"]);
    await q("#metric").selectOption({label:"case · stress (MPa)"});
    assert.deepEqual(await q("#plot circle title").allTextContents(),["A · 4 → 40"]);
    assert.deepEqual(await q("#rows tr td:nth-child(3)").allTextContents(),["—","20","40"]);
    for(const ext of ["csv","json"]){
      const wait=page.waitForEvent("download");await q("#"+ext).click();
      await (await wait).saveAs(dir+"/retry."+ext);
    }
    console.log("Reversed attempts: latest retained");
  }finally{await b.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
