# v1.7 自定义工程导入向导

打开 [工程导入向导](http://127.0.0.1:8765/importer)，选择或拖入一个 UTF-8 的 Python 或 MATLAB 文件，最大 1 MiB。也可以点「Python」或「MATLAB」载入下方示例。浏览器只在当前标签页静态识别源码，切换语言或刷新会丢失尚未下载的改动。向导不会上传、执行或登记程序。

## 先试一个矩形

Python 示例文件 rectangle.py

```python
def rectangle(width: float = 4, height: float = 7):
    area = width * height
    perimeter = 2 * (width + height)
    return area, perimeter
```

MATLAB 示例文件 rectangle_stats.m

```matlab
function [area, perimeter] = rectangle_stats(width, height)
arguments
    width (1,1) double = 4
    height (1,1) double = 7
end
area = width * height;
perimeter = 2 * (width + height);
end
```

1. 查看左侧源码，核对右侧输入、默认值、数值或整数类型、输出名称及顺序。可将 width、height、perimeter 的单位填写为 mm，area 填写为 mm²。单位只作说明与工作流匹配，系统不会自动换算。
2. 展开「预览工程包文件」。第一个文件 case.json 定义节点接口，第二个文件 ah_entry.py 或 ah_entry.m 将 input.json 转为函数调用，再将数值写入 result.json。第三个文件是原源码。Python 文件在包内统一命名为 ah_source.py，MATLAB 文件按主函数命名。
3. 下载 ZIP，解压到**新建、空白**的本机目录。确认 case.json 直接位于该目录下。逐一审查源文件及包装器，检查顶层语句、依赖、单位与运行环境。实际求解时，代码将以服务账户的权限运行。
4. 在 AgentHub 仓库根目录执行下列命令。按实际解压位置修改路径。命令使用默认服务目录，若部署时设置了 AGENTHUB_HOME，请使用相同设置或指定 `--home`。
5. 刷新工程计算页或工作流节点库。用原始参数运行一次，结果应为面积 28、周长 22。若改为高度 9，面积应为 36、周长应为 26。

```powershell
.\.venv\Scripts\python.exe -m agenthub.casebook register .\rectangle_py
.\.venv\Scripts\python.exe -m agenthub.casebook register .\rectangle_stats_m
```

只需登记想用的工程。已登记的快照受摘要校验保护，修改后请换用新编号。

## 可识别的函数

- 输入按位置传入，字段名以英文字母开头，后续使用英文字母、数字和下划线，最长 63 个字符。输入和输出各最多 64 个字段。默认值需为有限数值，整数须在 ±(2⁵³−1) 范围内。无默认值时请手动填写。
- Python 使用第一个顶层 `def`，函数签名写在一行。支持 `int`、`float` 和未标注的数值参数。取首个单行 `return` 推断输出，支持单个数值和数值元组。表达式会产生通用名称，可手动改名。
- MATLAB 使用第一个函数声明，支持单个或多个具名返回值及 `arguments` 块中的简单数值默认值。运行示例需要支持该语法的 MATLAB 版本。
- 向导只做常见函数签名的静态识别，不验证任意语言语法或程序的物理正确性。多行签名、嵌套函数、可变参数、对象、矩阵返回、多文件项目及脚本式入口应先整理为简单函数，或按[工程登记说明](casebook.md)手动适配。请仔细核对模型调用的函数与返回值顺序，登记前补齐依赖。
