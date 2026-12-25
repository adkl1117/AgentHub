# 整图收敛迭代与参数扫描

在科研工作流画布中先连好节点，再选择整图实验。两种模式都复用[普通工作流](workflows.md)的数值和文件连接。图内部保持无环，外层逐组运行整张图。每组都重新执行上游，同一组内的独立分支可以并发。

例如将 FreeCAD 矩形截面节点命名为 `geo`，Kratos 悬臂梁节点命名为 `beam`，把 `geo.inertia` 接到 `beam.inertia`。两节点的梁长保持一致。以下调用可用 MCP 复现。

```python
nodes = [
    {"name":"geo","case_id":"section","params":{"width":40,"height":70}},
    {"name":"beam","case_id":"cantilever","bind":{"inertia":"geo.inertia"}}
]
run = hub_series_start(project="网格收敛", nodes=nodes, metric="beam.tip",
                       mode="loop", axes={"beam.elements":[2,4,8,16]},
                       reference="analytic", rtol=0.01, atol=0)
hub_series(series_id=run["id"])
```

## 按误差提前停止

上例选择端部挠度为目标。使用本机原始示例和默认材料时，前两组预计相对误差为 6.25% 和 1.5625%。8 个单元时约为 0.390625%，满足 1% 容限，16 个单元这组不会派发。收敛阶应接近 2。

- 迭代使用一条由 2–32 个正数构成的严格单调序列。递增按网格数加密解释，递减按步长减小解释。序列长度就是最大求解轮数。应选择能实际影响目标节点离散精度的轴。
- 验收条件为 `abs(value-reference) <= atol + rtol*abs(reference)`。参考值为零时仅使用绝对误差，`rel_error` 为空。相邻误差之一为零时不计算收敛阶。
- 每组完成后，用本组目标节点解析绑定之后的参数独立复算。参考值可用数字、`"analytic"` 或 `{"formula":"force*length**3/(3*young*inertia)"}`。内置基准仅适用于原始示例。公式只接受目标节点自己的数值参数和[受限的数学运算](v1.5.md)。输入预检会用未解析绑定的默认值检查公式。程序依赖外部数据时应另行验证基准适用性。
- 任一节点计算失败会停止迭代。若所有轮次都未达标，也标为失败。已完成组的数值、误差和工作流编号保留。

## 多轴组合

```python
run = hub_series_start(project="截面与载荷", nodes=nodes, metric="beam.tip",
                       mode="grid", axes={"geo.width":[30,40],"beam.force":[100,200]})
hub_series(series_id=run["id"])
```

两轴笛卡尔积共 4 组，每组都重新运行 FreeCAD 和 Kratos。在其余参数相同的条件下，加倍集中力应使位移加倍。每批最多 32 组，可同时有 4 批在运行。工程调度器继续控制线程、超时和项目预算。

扫描值只能写入尚未绑定的数值参数。例中 `beam.inertia` 由上游提供，应修改 `geo.width` 或 `geo.height`。MATLAB 示例连接 `section.csv` 后，长度和面积由 CSV 决定，这两个参数不能再作为该节点的扫描轴。计算参考值时会读取实际传入文件，并复核摘要。

普通计算失败不阻止扫描余下组合。有参考值时，任一组失败或未达标会使整批失败。省略参考值时只统计工作流完成情况，`accepted`、误差和阶数为空。若已登记的程序发生变化，后续组停止派发。

## 追溯与取消

| 操作 | MCP | HTTP |
|---|---|---|
| 提交 | `hub_series_start(...)` | `POST /api/series` |
| 最近 100 批 | `hub_series()` | `GET /api/series` |
| 查看详情 | `hub_series(series_id=...)` | `GET /api/series/{id}` |
| 取消 | `hub_series_cancel(series_id=...)` | `POST /api/series/{id}/cancel` |

HTTP 写请求须来自本机并设置 `X-AgentHub: 1`。每行的 `params` 仅列扫描轴，按 `workflow_id` 使用 `hub_workflows` 可检查实际节点和作业。按 `job_id` 使用 `hub_engineering` 可查看日志与传入文件来源。迭代提前达标时，`completed` 会小于 `total`。等待资源时先检查项目预算和线程上限。

取消会停止后续派发并请求终止当前工作流，进程退出以实际作业状态为准。服务重启时未结束的实验标记为中断，不会自动重算。确认残留进程和预算后重新提交即可建立新批次。
