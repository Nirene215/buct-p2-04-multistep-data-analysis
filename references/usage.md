# 运行接口与复核指南 · 3.0.0

支持能放入内存的观测主表和多张关联表，可用 SQL 选取数据、核对同源快照。命令均从包含 `SKILL.md` 的目录演示，解释器命令可换成本机 Python 路径。安装时把此目录内容一起放在 Skill 根路径，Harbor 自动安装至 `/skills/weekly-skill`。本地也可直接运行，不需要注册服务。

## 环境

核心由随包的 Python 源文件及标准库组成。使用 Python 3.9+ 且可导入 `sqlite3`。读取平面表、只读查询、清洗、描述统计、相关和报告不需外部包。以下依赖来自 PyPI，在允许安装的本地虚拟环境中按需选择。Harbor 先查看预装资源，不假定有网络或安装权限。

```sh
python3 -m pip install "numpy>=1.23" "matplotlib>=3.6"  # 作图，OLS 只用 NumPy
python3 -m pip install "scipy>=1.10"                   # 独立组检验
python3 -m pip install "openpyxl>=3.1"                # 只读 xlsx
```

本地验证版本为 Python 3.12.14、NumPy 2.3.5、Matplotlib 3.10.8、SciPy 1.16.3。每轮 `audit.json.environment` 记录实际版本。缺少可选组件时保留已完成的独立步骤。维护时先运行下面的例子，再用变更后的边界输入验证行号、缺失、分母和契约，更新脚本版本与对应参考文件。

## 自动初稿与任务清单

`python3 -B scripts/flow.py auto --input input --work work --output output` 将检查、初稿、计算、契约映射和预检串成一步。指定 `--plan work/plan.json` 采用修订方案，指定 `--review work/review.json` 追加复核与最终预检。未复核或任何必交项缺失时返回 1，所有可用文件照常保存。`work/latest.json` 记录本轮目录。先跑 `inspect` 则只检查输入并写初稿。

- `inventory.json` 记录实际路径、哈希、短预览、库表结构与可用软件。`suggestions.json` 列出候选、解析失败、需核对的选择以及报告重点。初稿优先考虑明确指定的输入、任务提及的表与常见数据文件名。多表、多个工作表或多个版本出现时逐项复查，未按文件名自动关联。
- 优先读取 `case.json` 的 `data_dictionary`、`fields`、`columns` 或独立 dictionary、codebook、字典等文件。JSON 可用字段名到规则的映射，CSV 字典可用 name、type、unit、role 列。文本字典取字段所在行作定位提示。数据类型抽查前 5000 条，编号和分组默认按类别。未知缺失码、单位、无表头列序和全数字类别须按原材料复核。多字段单位或口径不同时用逐列规则。
- 若任务要求检验或建模，先检查设计依据再填 `analysis`。脚本不会因发现多个组就擅自做独立样本检验。自动图型只给初稿，需核对题定坐标、分类顺序和误差含义。`decimals` 取 0 到 12，控制自动主要发现中的测量均值与报告描述统计表的小数位。机器可读统计值不预先舍入。
- `requirements.json` 按原文行号与语句建立 D 编号，标出文件、精度、语言、模板、页序、单位、图形和统计等线索。特殊内容手工核实。`review.checks` 可写 `{"D3":"原表第 2 列为秒，见 mapping.csv 与图 1 横轴"}`。填写后该项由复核者负责，必须引用实际证据。`confirmed` 表示已按原文逐项核实。自动文件检查和部分图型、方法检查之外的自然语言约束依赖复核者，未达成项要写入 `unresolved`。每轮清单入审计，单独 finish 加 `--work work` 可同步工作区清单。
- 工作目录已有 `plan.json` 或 `review.json` 时，初稿使用对应的 `.draft.json` 名称。每案使用独立的工作和输出目录。`extension --run 本轮目录` 创建 `extra/analysis.py` 模板，必须按实际设计实现 compute 后执行，再将计算结果用 `$json` 引入复核。模板本身不生成数值。

### 自动初稿的结构化依据

沿用原始 `case.json`。以下为可识别的可选元数据示例。原件未提供这些键时，核实字典后改工作区计划，不改原件。

```json
{
  "primary_file":"runs.sqlite",
  "primary_table":"runs",
  "required_columns":["mass","time","arm"],
  "column_map":{"reading":"mass"},
  "fields":{
    "mass":{"type":"number","unit":"mg","missing":["ND"]},
    "arm":{"role":"group","aliases":["batch_name"]},
    "time":{"type":"number","unit":"s"}
  },
  "design":{
    "group":"arm","levels":["A","B"],"predictor":"time","response":"mass",
    "family":"primary","sensitivity":true,"permutation":true,
    "assumptions":"合成演示中每行来自独立样品，随机分组。各组近似正态，误差独立且同方差。"
  }
}
```

- 主表可以用 `source.path`、`source.table` 或 `source.sheet` 指定。`column_map` 将原表头映射到标准字段。字典还可按标准字段写 `source` 或 `aliases`，没有唯一映射、指定字段缺失或首选表不可读时保留例外。`inventory.json` 含声明的 SQLite 外键。文本明确要求关联时，默认按已声明的外键做多对一左连接，遇到歧义先核实。也支持 `relationships` 数组，每项如 `{"path":"batches.csv","on":{"code":"key"},"select":{"batch_name":"arm"},"how":"left"}`。运行阶段重新检查每个键的实际匹配数。多个对照来源或其他合并方式请明确写入计划。
- 任务明确要求且有设计依据才起草推断。`assumptions` 的依据须覆盖每项方法，相关与回归可分填 `correlation_assumptions`、`regression_assumptions`。二分类另给 `outcome` 及 `categories`，第一个类别是事件，`levels` 的第二组是参照。配对宽表给 `before`、`after`、可选的唯一 `subject`。自动计划只选一个主要组间或配对检验，一次只选一种主要相关方法。涉及多指标、多组对比或多套前提时，核实后补入实际计划并为各比较指定族。
- `checks` 可以用 `{"D1":{"status":"reviewed","evidence":"按字典核查了 mapping.csv 的原始单位及换算"}}`。`pending` 列表、待核状态或空泛说明会保留例外，即使 `confirmed` 已为 true。证据不能代替实际计算。修正后从 `pending` 移出相关条目，重新 `finish`。输入、分母或方法改变须先重跑 `run`。
- `findings` 的数值从结果字段引用，如 `{{/statistics/tests/0/risk_ratio}}`，可直接写 S1、T1 这类定位号。手写数值、未解析指针或引用运行时间等无关元数据会阻止通过。`report_checks.json` 中的 `numeric_sources` 指向结果表，`finding_values` 为手工结论的回填值，`recalculated` 另按有效原始行复算一元斜率、R²、均值差、列联表及可用的二分类效应。复算包含特定指标，其余结果须按报告要求独立验证。`verify` 还对照归档审计重建报告文本。
- 每图的 `chart_reasons.json` 列出编号与适用理由。按图下注释和图源检查有效行数、分母、单位以及置信区间的含义。报告显示值经过舍入，计算时始终用原始精度。

## 最小示例（自建合成数据，非正式案例）

[输入目录](../example/input/) 有任务和字典 `task.md`、契约 `case.json` 与记录 `mass.csv`。其中样品 02 的同一记录导出两遍，03 缺失质量。按明确规则去掉第二份导出，将毫克换成克，按批次汇总。`example/plan.json` 定义操作，`example/review.json` 只保存位置引用与解释模板。下面使用全新的 demo-output 目录。重复运行时将 run-001 换成命令实际打印的目录。

```sh
python3 -B scripts/flow.py inspect --input example/input --work demo-work
python3 -B scripts/flow.py run --input example/input --work demo-work --output demo-output --plan example/plan.json
python3 -B scripts/flow.py finish --run demo-output/run-001 --review example/review.json
python3 -B scripts/flow.py verify --run demo-output/run-001
```

**示例输出节选**（仅演示上述合成输入）。首次 run 有意保留 partial，finish 复核后 `demo-output/result.json` 中应有以下内容。

```json
{
  "case_id":"demo-mass",
  "status":"complete",
  "retained":6,
  "mean_g":2.0,
  "figure":"run-001/figures/01_mean.png",
  "evidence":{"rows":[1,2,5,6,7],"changes":"run-001/changes.csv"}
}
```

独立验算用 5 个有效质量值 1、1.5、2、2.5、3 g 除以相应分母求均值。两批均值应分别为 1.25 与 2.5 g。样本标准差分别约为 0.353553 和 0.5 g。检查图中有效数为 2 和 3。

## 接入新案例

所有路径相对 `--input` 根目录，使用正斜杠。工作区和输出区均应位于输入区之外。`--input`、`--work`、`--output` 默认对应 `/input`、`/app/work`、`/app/output`。输入根目录须有 `case.json`，其中含原始 `case_id` 和 `output_contract`。任务默认 `task.md`。若材料分散，可将有权读取的本案文件按相对路径复制至工作区的独立子目录作为输入根，保留原路径、来源哈希和复制脚本，核实与原件相同。用 `--work` 指向该子目录之外。

`plan.json` 支持的键如下。未使用的可选功能直接省略。

|键|含义|
|---|---|
|`title`、`task`、`evidence`|报告标题、任务文件相对路径、其他证据文件路径数组。把实际字典、来源说明等放入 evidence。|
|`source`|主表对象，含 `path` 及下表的读取参数。导入前先保存实际源文件快照。|
|`queries`、`crosscheck`|可选的独立查询数组、同源对照对象。见下例。|
|`joins`、`fields`、`clean`|关联、派生、字段映射与处理顺序见 [clean.md](clean.md)。|
|`analysis`、`charts`、`decimals`|见 [stats.md](stats.md) 与 [charts.md](charts.md)。缺省分析只汇总显式数值列。未设置 charts 不会凭空选图。|
|`limitations`|已知限制的字符串数组，给出依据及影响范围。|

|输入|source 参数与定位|
|---|---|
|CSV、TSV、PSV、DATA、TXT|按扩展名读取，TSV 与 PSV 分别默认制表符与竖线，其余默认逗号。UTF-8 可带 BOM。用 `encoding`、单字符 `delimiter` 覆盖。`skip` 为跳过的开头逻辑记录数，`header` 默认 true，无表头设 false 并提供与实际宽度相同的 `columns` 数组。空记录、重名列和宽度错误需先定位，不能静默跳行。|
|JSON、JSONL|对象数组或每行一个对象，字段相同，单元格为标量。嵌套数组用 `keys` 路径数组，元素可为键名或数组下标。|
|XLSX|指定 `sheet` 及与 CSV 相同的 `skip`、`header`、`columns` 选项。读取底层值，遇公式和错误单元格停止。需特别核对日期、显示格式和数字编号。|
|SQLite|指定 `table` 或一条只读 `sql`，可带 `params`。非标准后缀显式设 `format` 为 sqlite。查询有多列同名时用别名。用已核实的唯一键稳定排序并保留它。仅适合完整离线数据库快照，不能使用正在写入或依赖未合并日志的数据库。|

`raw.csv` 的 `_row` 从数据部分 1 开始计数。原始文件位置见 `audit.json.source` 的 `locator`、`offset`、工作表或 SQL。CSV 按逻辑记录计，带换行的字段会跨物理行。原表恰有 `_row` 时，在映射中改为不同标准名，`raw.csv` 给源列使用的别名记录在 `raw_csv_alias`。CSV 中数据库空字符串和 NULL 外观可能相同，回查快照与变更 JSON。

### 查询和同源对照（语法示例）

```json
{
  "source":{"path":"measurements.csv"},
  "queries":[
    {"path":"backup.db","purpose":"复核有效读数及批次均值",
     "sql":"SELECT lot, COUNT(*) AS n_all, COUNT(reading) AS valid_n, AVG(reading) AS avg_value FROM readings WHERE trial = ? GROUP BY lot ORDER BY lot",
     "params":[1]}
  ],
  "crosscheck":{
    "source":{"path":"backup.db","sql":"SELECT lot, reading FROM readings WHERE trial = ? ORDER BY lot, reading","params":[1]},
    "map":{"batch":"lot","value":"reading"},
    "numeric":["value"]
  }
}
```

先查实际 SQLite 字段、`typeof` 和缺失码。混合类型时不能直接对文本列求均值。比率必须核对分母，必要时用浮点转换和 `NULLIF`，单列分母为零的记录。查询仅使用只读连接，单条语句，约 20 秒进度上限。`queries/Q1.sql` 保留语句，`queries.json` 存路径、参数、状态与错误，`queries/Q1.csv` 及 `Q1.json` 存结果。查询成功且空集与执行失败分开说明。聚合需可定位到底层记录，补充同一筛选条件的行键查询及原始记录映射。

`crosscheck` 比较**清洗前**的行多重集合。`map` 左侧是主表原字段，右侧是对照表原字段，默认同名全列。`numeric` 指定按十进制数值相等比较的主表原字段，其他列逐字符串比较，NULL 保持单独类别。`crosscheck.json` 按差异元组保留双方位置和次数差。列投影相等不代表省略字段或样本身份一致。换算、舍入容差或编码异名须按材料另行对齐并保留代码。

## 复核与返回值

`run` 将本轮文件放入输出区的新 `run-NNN/`，在根部持续更新 `result.json`。前者包含 `snapshot/`、`scripts/`、`plan.json`、`contract.json`、实际表格及图、`audit.json`、`report.md`。`initial.json` 为复核前的固定记录。逐步状态保留输入、规则、结果、耗时、警告和错误。`checks.csv` 用重新读取的清洗表复算描述统计和归属行，数值比较相对容差 1e-9、绝对容差 1e-12。主问题涉及的其他估计量仍须独立验证。

`sql_checks.json` 保留总体有效数、缺失、均值、极值的 SQLite 独立计算和行归属核对。`figure_checks.json` 核对图源的原始行号、记录取值与实际纳入数。自动推断、文件映射及更复杂契约见 [契约说明](contract.md)。

`finish` 读取工作区的复核 JSON，重生成报告和根结果。复核对象支持以下键。除前文的 `checks`，可用 `files` 映射指定文件路径，见契约说明。

- `confirmed` 为布尔值。未确认或有未决要求时保留部分完成状态。`findings`、`uncertainty`、`unresolved` 各为字符串数组，依次说明主发现、解释边界、阻断完整交付的事项。正文可用 `{{/summary/0/mean}}` 等标量位置，默认显示六位有效数字。先按 `field`、`group` 和 `id` 核对位置，数据变更后重新核对。
- `values` 是原契约字段到实际结果的映射，支持嵌套对象和数组。`{"$from":"/quality/rows_out"}` 保持运行记录中的数值类型。`{"$file":"figures/01_mean.svg"}` 检查本轮文件存在，返回相对于输出区的路径。`{"$json":"queries/Q1.json","pointer":"/rows/0/1"}` 从本轮文件取值。JSON Pointer 数组下标从 0 开始，键中的斜线转为 `~1`，波浪号转为 `~0`。只能取已存在、有证据的内容。
- `{"$column":"sample","used_by":"R1"}` 按指定统计编号的实际使用行提取清洗表中的一列，返回文本数组，保留顺序、前导零和重复观测，空值为 null。适用于返回样本编号。做相关时查 `pair_checks.csv`，其中记录配对行号核查是否通过、独立复算的系数与排除数。仅能验证行号时标为 membership_only。
- `case_id` 固定沿用原值。内部状态 `complete`、`partial`、`failed` 仅在契约要求不同命名时用 `status_map` 做等义映射。不要用映射隐藏问题。默认另有 `sources`、`main_results`、`change_records`、`uncertainty`、`artifacts`、`audit`、`issues`。契约禁止额外属性时，证据另存同轮审计文件。必要时可在 values 中按要求指定这些字段的形状。
- `manifest.json` 保存本轮文件及根结果的 SHA-256。`finish` 允许新增专项文件，检测到已登记文件变化会拒绝更新。修改算法或输入应重跑。`verify` 校验最近一轮的清单、case_id、字段覆盖、PNG 签名和附属文件，不代替实际打开渲染检查。根结果对应最新一次运行，不跨轮次混用。

### 例外处理

字段识别支持名字列表、含 name/field/key 的清单、直接键值对象以及 required、required_fields、fields、properties。结构校验覆盖常见类型、枚举、嵌套必需项与数组元素，未实现完整 JSON Schema。原契约若使用特殊封装或约束，Agent 应直接按原件编写适配脚本，核对所有字段、类型、来源和状态。可把本运行代码复制到工作区，仅适配 `contract.py` 的字段提取和结构检查，从此副本重跑，保留适配代码与理由。不要改变真实契约或用空壳字段宣称成功。

命令返回 0 表示对应检查通过，run 的 0 只表示计算未报错。1 表示有失败或复核尚未完成，2 表示命令或文件校验出错。缺输入先查目录和权限，乱码回查字典与真实编码，缺字段核实表头和查询别名，零分母或统计前提不明则标明无法估计及范围。若输出目录不可写，先在可写工作区留存证据，明确尚未交付。失败或时间不足时保留已生成文件及真实状态。

复跑时在全新输出目录，用保存的 `scripts/flow.py`、`--input 本轮目录/snapshot`、`--plan 本轮目录/plan.json` 和独立的 `--work` 执行 run。若有专项代码，按其记录的命令重建新增文件，再用本轮 `review.json` 执行 finish、verify。比较计算值、样本号和口径，时间与目录名自然会改变。
