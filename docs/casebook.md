# 登记与运行本地工程

工程目录中的 `case.json` 定义计算入口和数据接口。每次运行会复制登记时的工程文件并建立新的工作目录。队列按工程 id 选择入口，继续沿用原有的线程配额、超时、取消机制和独立日志。

## 第一次运行

先在源码根目录登记 [Python 温度拟合示例](../examples/research/thermal/case.json)。PowerShell 中的 `$store` 请指向实际服务的数据根目录，通常是健康信息中 `data/hub.db` 所在目录的上级目录。

```powershell
$store = 'D:\AgentHub'
.\.venv\Scripts\python.exe -m agenthub.casebook register .\examples\research\thermal --home $store
.\.venv\Scripts\python.exe -m agenthub.casebook list --home $store
```

选择控制台中的该工程，或用 MCP 调用

```python
hub_engineering_submit(project="温度实验", case_id="thermal",
                       params={"series": "warm.csv", "gain": 1.1, "horizon": 12})
```

返回作业 id 后，用 `hub_engineering(job_id=...)` 核对运行状态、环境版本、结果与日志。省略 `case_id` 时仍可用 `engine` 运行旧拉杆算例。

## 编写自己的工程

例如，创建一个目录，将以下两个文件分别保存为 `case.json` 和 `solve.py`，再用同一条 register 命令登记这个目录。

```json
{
  "id": "disk_v1",
  "label": "圆形截面",
  "engine": "python",
  "entry": "solve.py",
  "parameters": {
    "radius": {"type": "number", "label": "半径", "default": 20, "min": 0.1, "max": 1000, "unit": "mm"}
  },
  "metrics": {
    "area": {"label": "面积", "unit": "mm²"},
    "inertia": {"label": "直径轴截面二次矩", "unit": "mm⁴"}
  }
}
```

```python
import json
import math
import platform
from pathlib import Path

r = json.loads(Path("input.json").read_text(encoding="utf-8"))["radius"]
result = {
    "version": platform.python_version(),
    "metrics": {"area": math.pi * r**2, "inertia": math.pi * r**4 / 4}
}
Path("result.json").write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
```

半径为 20 mm 时，面积约 1256.637 mm²，截面二次矩约 125663.706 mm⁴。此例只需 Python 标准库。

### 定义和文件约定

| 字段 | 说明 |
|---|---|
| id、label | 唯一编号、显示名。编号以小写字母开头，允许小写字母、数字、横线和下划线，最长 48 位，避开 Windows 设备名。 |
| engine、entry | python、kratos、freecad 使用 .py 入口，可导入工程根目录和入口目录里的模块。matlab 使用工程根目录下的 .m 脚本，文件名为字母开头的 MATLAB 标识符。按 [执行器设置](v0.8.md) 配置解释器。 |
| parameters | 参数定义对象，可为空。每个参数都要有 type 和 default。number、integer 可加 min 和 max，boolean 使用 true 或 false，choice 用 choices 列出可选字符串。 |
| files | 可选。将参数名映射到工程内的文件列表，例如 `{"series":["warm.csv","cool.csv"]}`。默认选择第一项。选中的相对路径写入 input.json。 |
| inputs | 可选。工作流可传入的数据文件相对路径列表。入口脚本需处理未提供文件的情况。 |
| metrics | 必填，至少一个指标。求解器在 result.json 写出同名、完整的有限数值，并提供表示环境版本的 version 字符串。 |
| artifacts | 可选。需归档的数据文件相对路径列表。所有声明的产物都须由入口脚本或其调用的程序生成。 |

参数、文件选项名和指标名以英文字母开头，允许字母、数字和下划线，最长 64 位。参数和文件选项不能重名。求解器从工作目录中的 `input.json` 读取补齐默认值后的输入对象。可在 `result.json` 中增加 `curves` 和 `matrices`，分别为命名的二维数值点对列表和矩形数表。大结果宜写成产物文件。

工作流输入和归档产物只支持数据文件扩展名，例如 csv、json、mat、hdf5、vtk、step 和 mdpa。完整名单见 [DATA_TYPES](../agenthub/casebook.py)。文件路径使用正斜线，且不得覆盖源码、登记文件或其他端口。工程根目录下保留 `.agenthub.sha256`、`input.json`、`manifest.json`、`result.json`、`solver.log` 和 `assessment.json`。

## 信任与版本

只登记检查过代码和依赖的本地目录。工程程序以服务账号权限运行，也可以访问该账号有权限的其他文件和网络。入口程序不得把输入当成命令或代码，必须同步等待自己的子任务结束。请勿把密钥、虚拟环境和无关数据放进工程。工程代码和输入会进入作业目录及本地备份。

登记时最多接收 512 个目录和文件、总计 64 MiB。单份 case.json 最多 64 KiB。目录不接受链接、重解析点、设备文件和多重硬链接。登记库位于服务根目录下的 `config/cases/<id>`。请保护该目录的写权限。运行前核对文件名和内容的 SHA-256 摘要，同时比对提交时的摘要。摘要可发现意外变化，无法认证代码作者。外部 Python 包和本机软件版本由运行环境管理。

重复登记会拒绝覆盖。修改后的程序使用新 id，例如 `disk_v2`。保留旧目录可追溯已排队的任务。登记本身不会启动求解器，未配置的执行器会显示不可用。

MATLAB 工程需移除与入口同名的 P-code、MEX 等其他程序。启动之后，AgentHub 用 MATLAB 的 `which` 核对入口解析到的绝对路径。若与本次作业目录内的入口不符，则中止计算。
