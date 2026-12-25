# 四个可注册的科研算例

每个子目录都是可独立登记的工程。先核对源码和本机执行器路径，再从仓库根目录运行。已有同名工程时注册会停止。为自定义副本更换目录名和 case.json 中的 id，避免混用原算例的解析基准。

```powershell
foreach ($caseId in 'thermal','cantilever','section','modal') {
    .\.venv\Scripts\python.exe -m agenthub.casebook register "examples/research/$caseId"
}
```

使用默认安装目录或设置 AGENTHUB_HOME 后再运行命令。Python 需 3.10 或更高版本。其余算例需要可导入 KratosMultiphysics 的 Python、可导入 FreeCAD 和 Part 的 Python、已许可的 MATLAB。各脚本从独立运行目录读取 input.json，写 result.json 和声明的产物。

| 工程 | 可复现的试验 | 预期结果 |
|---|---|---|
| thermal | Python 读取 warm.csv，取默认增益 1、偏移 0、时刻 10 s | 温度 40 °C，温变率 2 °C/s |
| cantilever | Kratos 求解悬臂梁，取 8 个单元 | 端部挠度约 0.292797 mm，端部转角约 0.000440917 rad |
| section | FreeCAD 构建长 1000 mm、宽 30 mm、高 60 mm 的长方体 | 面积 1800 mm²，截面二次矩 540000 mm⁴，体积 1800000 mm³ |
| modal | MATLAB 以默认几何和材料参数求悬臂梁一阶频率 | 频率约 50.131 Hz，质量 14.13 kg |

## 温度标定

两个 CSV 均为合成数据，时间为 0 至 5 秒。升温曲线为 20 + 2t，降温曲线为 30 − 0.5t。脚本先按 gain 和 offset 标定，再做最小二乘拟合。fit.csv 含采样时刻和拟合值，normal 是设计矩阵的正规矩阵。horizon 超出 5 秒时使用线性外推。选择 cool.csv、增益 2、偏移 −3 时，10 秒预测值为 47 °C。

## 悬臂梁收敛性

假定均质等截面、线弹性、小挠度、端部受集中力，忽略剪切变形。以转角为未知量，使用等长分段线性单元。固定端转角为零，Kratos Skyline LU 求解约化系统，沿梁积分转角得到 deflection.csv 中的挠度。载荷方向取正。

独立参考解为端部挠度 FL³/(3EI) 和端部转角 FL²/(2EI)。长度用 mm，力用 N，杨氏模量用 MPa，截面二次矩用 mm⁴。该离散方式在此载荷下的端部挠度相对误差为 1/(4n²)。将 elements 从 2 依次翻倍到 32，误差应约缩减为上次的四分之一。端部转角在节点处已精确，不宜用于估算收敛阶。

## 跨软件传递

将 section 的 inertia 指标传给 modal 同名参数，同时将 section.csv 传给 modal 同名文件端口。文件只有一行数字，依次为长度和面积，存在时优先于两个对应的输入参数。独立复核时使用与文件一致的长度和面积。

将长、宽、高改为 1200、40、70 mm 时，截面二次矩约为 1143333.333 mm⁴。下游应得到质量 26.376 kg 和频率约 40.61539 Hz。计算采用均匀欧拉梁理论，MATLAB 数值求出 cos(β) cosh(β) = −1 的最小正根。频率以 SI 单位代入 β²√(EI/(ρA))/(2πL²)。这些数值用于验证求解流程和单位换算，真实结构还需单独验证模型适用性。

## 本机复测

第一条命令无需工程软件。第二条显式启动四种本机执行器，在新建的临时目录核对多组网格和跨软件传递，保留运行结果和日志。将配置文件路径换为本机实际位置。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_research_examples.py
.\.venv\Scripts\python.exe tests/test_research_examples.py --engines D:\AgentHub\config\engines.json
```
