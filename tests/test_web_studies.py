"""工程计算页的参数组合、逐次误差记录和重试操作。"""
import re

from test_web_engineering import HTML, run_engineering


def test_sweep_defaults():
    assert re.search(r'id="eng-rtol"[^>]+min="0" max="1" value="1e-8"', HTML)
    assert re.search(r'id="eng-retries"[^>]+min="0" max="2" value="1"', HTML)
    assert 'id="eng-sweep" hidden disabled' in HTML


def test_grid_validation_and_submission():
    run_engineering("""
    assert.equal(I18N.t("参数扫描"),"Parameter sweep");
    const submit = () => eng("form").onsubmit({preventDefault(){}});
    eng("project").value="Test";
    eng("mode").value="study";
    eng("mode").onchange();
    assert(!eng("sweep").disabled && eng("single").hidden);
    eng("rtol").valueAsNumber=1e-8;
    eng("retries").valueAsNumber=1;
    for (const raw of ["","0","NaN","1,,2","1,","-1","1e16","Infinity","0x20"]) {
      eng("axis-force").value=raw;
      await submit();
    }
    eng("axis-length").value="100,200";
    eng("axis-force").value=Array(17).fill("1").join(",");
    await submit();
    assert.equal(writes.length,0);
    assert(eng("message").textContent.includes("32"));
    eng("axis-force").value=Array(16).fill("1").join(",");
    assert.equal(sweepAxes().total,32);
    eng("axis-force").value="100，2e2";
    eng("form").oninput();
    assert.equal(String(eng("count").textContent),"4");
    await Promise.all([submit(),submit()]);
    assert.equal(writes.length,1);
    assert.equal(writes[0].url,"/api/studies");
    assert.equal(writes[0].headers["X-AgentHub"],"1");
    assert.deepEqual(writes[0].body,{project:"Test",engine:"python",params:input,threads:1,
      priority:5,timeout_sec:120,axes:{length:[100,200],force:[100,200]},rtol:1e-8,retries:1});
    assert(reads.includes("/api/studies/study%2F1"));
    assert(!eng("studies").hidden);
    assert.equal(eng("axis-force").value,"100，2e2");
    eng("mode").value="single";
    eng("mode").onchange();
    await submit();
    assert.equal(writes[1].url,"/api/engineering");
    assert(!("axes" in writes[1].body));
    """)


def test_error_table_and_retry_lineage():
    run_engineering("""
    Object.assign(first,{study_id:"s",case_no:2,accepted:false,reference:.06,abs_error:.01,
      rel_error:.166,rtol:1e-6,can_retry:true});
    Object.assign(second,{study_id:"s",case_no:1,accepted:true,status:"done",reference:.05,
      value:.05,abs_error:0,rel_error:0});
    studies.push({id:"s",status:"failed",project:"<case>",engine:"python",axes:{force:[1,2]},
      rtol:1e-6,retries:0,total:2,accepted:1,jobs:[first,second]});
    await refresh();
    const rows=eng("cases").children;
    assert.equal(rows.length,2);
    assert.equal(rows[0].children[3].textContent,"通过");
    assert.equal(rows[1].children[3].textContent,"未通过");
    assert(rows[1].textContent.includes("0.166"));
    assert(eng("study-info").textContent.includes("1 / 2"));
    await rows[1].children.at(-1).children[0].onclick();
    assert.equal(eng("retry").hidden,false);
    assert(eng("info").textContent.includes("0.166"));
    await Promise.all([eng("retry").onclick(),eng("retry").onclick()]);
    assert.equal(writes.length,1);
    assert.equal(writes[0].url,"/api/engineering/a%2Fb/retry");
    assert.equal(writes[0].headers["X-AgentHub"],"1");
    assert.deepEqual(writes[0].body,{});
    assert.equal(eng("cases").children.length,3);
    assert.equal(eng("cases").children[2].children[3].textContent,"未验证");
    assert(eng("retry").hidden);
    await showJob(first.id);
    assert(eng("retry").hidden);
    await eng("retry").onclick();
    assert.equal(writes.length,1);
    for (const status of ["failed","interrupted","timeout"]) {
      assert(canRetry({status,attempt:2,can_retry:true}));
      assert(!canRetry({status,attempt:3,can_retry:true}));
      assert(!canRetry({status,attempt:1,can_retry:false}));
    }
    for (const status of ["done","cancelled","running"])
      assert(!canRetry({status,attempt:1,can_retry:true}));
    """)
