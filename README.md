# Trace Science 3.0.0

可调用的科研分析 Skill。对照任务和数据字典执行表格导入、SQLite 查询、清洗、统计、制图与报告生成。报告中的统计编号可以回查原始观测、关联表行和处理理由。

## 快速试用

在本目录执行以下命令。使用 Python 3.9+，依赖来自 PyPI。核心表格、SQLite 和描述统计只需标准库。完整示例包含作图，需 NumPy 和 Matplotlib。推断与工作簿读取分别使用 SciPy 和 openpyxl。

```sh
python -m pip install -r requirements.txt
python -B scripts/flow.py auto --input example/input --work demo-work --output demo-output --plan example/plan.json --review example/review.json
```

这是可直接运行的合成示例。查看 `demo-output/result.json` 以及最新运行目录里的报告、SVG、PNG、清洗表和行号索引。7 条输入按字典排除 1 条重复导出，保留 6 条记录，其中 5 条可计算质量，平均值 2 g。只用本例验证接口，处理实际案例时应根据原材料建立新方案并重新复核。

## v3 的变化

- `auto` 从实际输入生成可修改的计划、逐项任务清单及复核文件，完成计算并运行预检。没有复核结论时保留部分结果和待核查事项。
- 支持多表键关联、混合单位、缺失原因分类、分组插补、派生指标与筛选。每步记录分母与对应行号。
- 统计支持相关区间、一元及多元线性拟合、配对与独立组比较、列联表和二分类风险效应。记录诊断、方法依据、比较族和 Holm、BH 校正，有设计依据时可增加置换与敏感性分析。
- 保留六种原图，增加均值区间叠点柱图、配对坡度图、相关热图、散点拟合带和森林图。`chart_reasons.json` 记录图型选择。
- 重新读取导出表，核对描述统计、相关、有效行和图源。`report_checks.json` 可查数值来源，并另算一元斜率、R²、均值差与二分类效应。
- 能解析嵌套字段、对象数组、文件描述符和指定路径。缺少材料或依赖时保留能计算的部分，明确交付缺口。

## 对新案例运行

按 [SKILL.md](SKILL.md) 从原始任务开始。在平台默认目录可直接运行 `python3 -B scripts/flow.py auto`。本地使用 `--input`、`--work`、`--output` 三个独立路径。首次结果为 partial 时，根据工作区清单修订，使用 `run` 重算或只用 `finish` 补全映射，再用 `verify` 校验。每一轮保留实际方案、代码、源文件快照和哈希。

[完整命令与输入格式](references/usage.md) · [清洗](references/clean.md) · [统计](references/stats.md) · [图表](references/charts.md) · [契约](references/contract.md)

## 边界与复现

默认以一行对应一个主表观测，数据须能放入可用内存。配对比较采用同一行的前后测量。一对多连接、重复时点和其他专门模型须明确观测层级并保留专项代码。任务清单靠文本规则辅助定位，仍需核对语言、图意、设计和解释。程序校验不能证明独立性或判断因果。

本版在 Python 3.12 上本地实测，并按 3.9 语法检查。没有运行平台隐藏案例。`GITHUB_URL.txt` 沿用项目原地址。v3 为本地版本，未同步远端。
