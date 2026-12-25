# v1.3 科研工作流

v2.0 默认使用[可视化画布](v2.0.md)，文件菜单可切换到旧版编辑器。打开「工程计算 → 科研工作流」，选择示例或添加自己的已登记工程。每个节点在独立目录运行，可在 JSON 编辑器调整依赖关系。提交前预览各层执行顺序。以下例子假定已登记 [四个示例](../examples/research/README.md)。

```python
hub_workflow_start(project="截面选择", nodes=[
    {"name":"geo","case_id":"section","params":{"width":40,"height":70,"length":1200}},
    {"name":"beam","case_id":"cantilever","params":{"length":1200},
     "bind":{"inertia":"geo.inertia"}},
    {"name":"freq","case_id":"modal","bind":{"inertia":"geo.inertia"},
     "files":{"section.csv":"geo.section.csv"}}
])
```

FreeCAD 计算截面二次矩，两条分支共享该数值。MATLAB 从工作目录的 section.csv 读取长度和面积，覆盖参数默认值。Kratos 示例从参数中读取长度，因此在第一条分支另填 length。两种程序的输出分别为一阶固有频率和端部挠度。本机实测此组数据得到 40.615390 Hz、26.376 kg 和 0.238963 mm。

- name 以英文字母开头，允许英文字母、数字、横线与下划线，最长 48 字符。一个工作流最多 16 个节点。资源上限、timeout_sec、threads、priority 与单个工程相同。
- depends_on 可选，仅用于指定顺序。bind 右侧指定上游的数值指标，不能重复提供目标参数。两侧声明单位时要求相同，不自动换算。files 右侧指定上游 artifacts 的相对路径，左侧须为本工程 inputs 中的文件名。输入复制后核对 SHA-256。两种绑定都会自动添加依赖。
- 通过 hub_workflows(workflow_id) 查看进度，使用节点 job_id 调用 hub_engineering 获取日志、数据来源和结果。失败节点的后继被阻断，其他分支仍可执行。取消整个流程用 hub_workflow_cancel(workflow_id)。重启后未完成作业标为中断。修正输入后重新提交整图，以保留同一批次内的依赖关系。
