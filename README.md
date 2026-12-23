# Trace Science v4（v2 复刻版）

本版保留 v2 的 `auto` 路径和全部计算，仅更新说明与版本记录。本地验证见项目目录下的 `verify/`。

可调用的科研分析 Skill。对照任务和数据字典执行表格导入、SQLite 查询、清洗、统计、制图与报告生成。报告中的统计编号可以回查原始观测、关联表行和处理理由。

## 快速试用

在本目录执行以下命令。使用 Python 3.9+，依赖来自 PyPI。核心表格、SQLite 和描述统计只需标准库。完整示例包含作图，需 NumPy 和 Matplotlib。推断与工作簿读取分别使用 SciPy 和 openpyxl。

```sh
python -m pip install -r requirements.txt
python -B scripts/flow.py auto --input example/input --work demo-work --output demo-output --plan example/plan.json --review example/review.json
```

这是可直接运行的合成示例。查看 `demo-output/result.json` 以及最新运行目录里的报告、SVG、PNG、清洗表和行号索引。7 条输入按字典排除 1 条重复导出，保留 6 条记录，其中 5 条可计算质量，平均值 2 g。只用本例验证接口，处理实际案例时应根据原材料建立新方案并重新复核。

## v2 的变化

- `auto` 从实际输入生成可修改的计划、逐项任务清单及复核文件，完成计算并运行预检。没有复核结论时保留部分结果和待核查事项。
- 支持多表键关联、混合单位、缺失原因分类、分组插补、派生指标与筛选。每步记录分母与对应行号。
- 支持七种独立组或列联表检验、线性回归、相关与六种图型。可用时报告效应量、区间与 Holm 校正。重新读取导出的表格，独立核查统计值、配对行和图源。
- 能解析嵌套字段、对象数组、文件描述符和指定路径。缺少材料或依赖时保留能计算的部分，明确交付缺口。

## 对新案例运行

按 [SKILL.md](SKILL.md) 从原始任务开始。在平台默认目录可直接运行 `python3 -B scripts/flow.py auto`。本地使用 `--input`、`--work`、`--output` 三个独立路径。首次结果为 partial 时，根据工作区清单修订，使用 `run` 重算或只用 `finish` 补全映射，再用 `verify` 校验。每一轮保留实际方案、代码、源文件快照和哈希。

[完整命令与输入格式](references/usage.md) · [清洗](references/clean.md) · [统计](references/stats.md) · [图表](references/charts.md) · [契约](references/contract.md)

## 边界与复现

默认以一行对应一个主表观测，数据须能放入可用内存。一对多连接、配对设计或其他专门模型须明确观测层级并保留专项代码。任务清单靠文本规则辅助定位，仍需核对语言、图意、设计和解释。程序校验不能证明独立性或判断因果。

本版在 Python 3.12 上本地实测，并按 3.9 语法检查。没有运行平台隐藏案例。仓库地址沿用已有版本，本地 v2 的发布状态不由此文件保证。
