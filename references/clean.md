# 字段、关联与清洗 · v2

先核实观测单位、唯一键、字段、原量纲、缺失码和重复记录的来源。按实际字典填写规则。可在字段、连接、筛选与异常规则的 `evidence` 中记录相对路径及行号。示例中的阈值与填补策略仅用于说明语法。

## 最小配置与完整片段

只有单表时可省略 `joins`。主表列名与标准名相同时省略 `source`。例如 `"fields":{"mass":{"type":"number","unit":"g"}}` 保留所有记录，只对 mass 定型与汇总。下面的示例假设主表含 `sample_id, mass, mass_unit, volume`，查找表含 `id, lot`。

```json
{
  "source":{"path":"readings.csv"},
  "joins":[{"source":{"path":"batches.csv"},"how":"left",
            "on":{"sample_id":"id"},"select":{"lot":"batch"}}],
  "fields":{
    "sample":{"source":"sample_id","type":"text","role":"id"},
    "batch":{"type":"text","allowed":["A","B"]},
    "mass":{"type":"number","unit_field":"mass_unit","convert":"auto","unit":"g",
            "min":0,"missing_codes":{"NA":"not_sampled","?":"lost"},
            "impute":{"method":"median","by":["batch"],"classes":["lost"]}},
    "volume":{"type":"number","source_unit":"mL","scale":0.001,"unit":"L"},
    "rate":{"type":"number","unit":"g/L","derive":{"op":"ratio","args":["mass","volume"]}}
  },
  "clean":{
    "trim":true,"key":["sample"],"duplicates":"drop_exact","invalid":"null",
    "outliers":[{"field":"mass","method":"bounds","max":100,"action":"flag"}],
    "filters":[{"field":"rate","op":"ge","value":0}]
  }
}
```

## 连接

- 每个 `joins` 元素的 `source` 按 [读取参数](usage.md) 读取并冻结快照。依次执行。使用映射前的原始字段名，后一次可以引用前一次新增列。`on` 由左表列映射到右表列，支持多列联合键。同名可写字符串或数组。`select` 由右表列映射到新增列名，同名可写数组，默认加入全部非键列。新增列不可覆盖已有字段。
- 默认 `how="left"`，右侧无匹配时保留左行并置空新增列。设 `"inner"` 时剔除无匹配的左行。设 `required=true` 时任何左行无匹配都会留下错误并保留可用结果。只支持不扩展主表行数的 `validate="many_to_one"`（默认）或 `"one_to_one"`。需要一对多明细时改以明细为主表，或先写有序 SQL 并保留来源键。
- 直接匹配原字符串，保留前导零。可单独设置 `trim:true`，或用 `numeric:["左表列"]` 改为十进制数值比较。空串、NULL 与本连接 `missing` 数组中的字符串不参与匹配。连接配置独立于后续 `clean`。右表非缺失键重复默认报错。仅有依据时设置连接内的 `duplicates="identical"`（整行相同取首条）、`"first"` 或 `"last"`。SQL 必须明确排序依据后才按首尾择一。
- `joins.json` 记录每个 J 编号的右表来源、定位、列映射、匹配率、重复组、未使用右行和未匹配左行。`join_lineage.csv` 按主表 `_row` 列出所取 J1、J2 等右表数据记录号（从 1 开始），空表示未匹配或前一步已排除。`excluded_by` 标明首次排除步骤。`joined.csv` 保留全部主表原序号和附加值，含待排除行，分析以 `clean.csv` 为准。

## 字段与量纲

`fields` 的键为后续使用的标准列名，`source` 按原表头精确匹配，源列与目标名各自唯一。未声明的列保留原名，默认 `text`。原列名为 `_row` 时须映射成其他标准名。编号和数字编码的类别选 `text` 保留前导零，`allowed` 为区分大小写的有效字符串数组。可附 `label`、`role`、`description`、`evidence`。

测量值选 `number`，接受十进制或科学计数法。千分位、百分号、单位后缀、非有限值等无法直接解析的单元格置空并记录。转换为 `x × scale + offset` 后转浮点数，默认乘 1 加 0。可选 `min`、`max` 是目标单位下含端点的约束。明确不同的 `source_unit` 与 `unit` 后，提供 `scale` 或 `offset`，也可改用 `convert:"auto"`。混合单位用 `unit_field` 指向原单位列，配合 `convert:"auto"` 和目标 `unit`。自动换算与手写系数互斥。不可识别的混合单位值置空，原值和原因留在变更表并报告错误。

内置同类单位有 kg/g/mg/µg，m/cm/mm/µm/nm，L/mL/µL，s/ms/min/h/d，Pa/kPa/MPa/GPa，kg/m³、g/L、mg/L、mg/mL、g/mL，mol/L、mmol/L、µmol/L，fraction 与 %，°C 与 K。注意大小写。其他换算必须核对量纲并明确指定系数或保存专项代码。

## 执行顺序与分母

1. **定型与缺失分类。** 默认 `trim=false`。开启后先去掉两端空白。NULL、空串、`missing` 字符串数组中的值分别归为 `null`、`blank`、`marker`。`missing_codes` 按字符串映射更具体原因，优先于数组。两项均可在字段级覆盖全局同名配置。默认不会把 0 当缺失。解析失败与越界单列计数。越界或类别无效时 `invalid="flag"`（默认）保留并标记，`"null"` 置空，`"drop"` 稍后整行剔除，后者也包括数值解析和单位转换失败。
2. **先剔除 inner 无匹配行，再去重，随后执行无效行剔除。** `duplicate_rows` 计完整原始行的额外副本。默认 `duplicates="keep"`。`"drop_exact"` 只留每种完全相同记录的第一条。指定 `key` 标准列名数组时，按转换后的组合键检查，缺键行不参加键去重。`key_repeats` 为重复键组数，`key_conflicts` 为其中原行有差异的组数。`"key_first"` 或 `"key_last"` 按原始顺序保留首或尾行。`"drop_conflicts"` 剔除整组异值冲突，同键完全相同则保留首行。优先级有影响，例如首行无效时不自动回选第二行。
3. **原字段异常规则。** `clean.outliers` 按数组顺序对当前保留行执行，可加 `by:["batch"]` 分组。每项有 `field`、`method` 和 `action`。默认 `flag` 标记保留，`drop` 剔除行，`null` 置空，`clip` 收至边界。仅在规则有明确依据时改变观测。

   |method|正常范围（含端点）|最低有效 n|
   |---|---|---|
   |bounds|给出 min 或 max 或两者|1|
   |iqr|Q1−k×IQR 至 Q3+k×IQR，默认 k=1.5|4|
   |zscore|均值 ± k×样本标准差，默认 k=3|2|
   |mad|中位数 ± k×1.4826×绝对偏差中位数，默认 k=3.5|3|

   分位数在升序下标 `(n−1)p` 处线性插值。IQR 为零时界外值仍标记。组标签缺失、样本不足、尺度为零的 zscore 或 mad 等无法执行的指定规则会记录错误。
4. **显式填补。** 字段 `impute.method` 选 mean、median、mode 或 constant，常量须写 `value`。可按 `by` 列分组，`classes` 指定允许填补的缺失原因。默认只填原缺失，不填 `parse_error`、`unit_error`、`invalid`、`join_unmatched` 或 `outlier`。不填主键。均值和中位数仅用于数值列，供值仅取当时保留的非空且符合字段约束的观测，单纯 flag 的统计异常仍参与。缺分组值、无有效供值或众数并列时保留空值并报告未完成。填补可能低估变异，推断时说明影响并按需复跑未填补分析。
5. **派生。** 在 `fields` 中新建 `type:"number"` 的字段，写 `derive:{op,args}`。参数为数值列名或数字常量，按依赖计算，禁止循环。二元算子有 ratio、difference、sum、product、mean、percent_change。最后一项按 `100 × (新值−旧值) / 旧值`。一元算子有 sqrt、log（自然对数）、log10、abs。缺失输入传播为空。零分母、定义域错误或溢出另记 undefined，不写入非有限数。明确核对派生单位。随后执行针对派生字段的异常规则，禁止在计算后修改已被其他派生式引用的值。
6. **剔除与筛选。** 按 `drop_missing` 列表中任一字段为空剔除，默认空列表。再按 `clean.filters` 各条件依次保留匹配行。支持 eq、ne、gt、ge、lt、le、in、not_in、between（含端点），`value` 与字段同型，后三者用数组。默认剔除空值，`missing:"keep"` 可保留。is_missing 和 not_missing 无需 value。若研究队列筛选应先于异常或填补，须先在输入查询中筛选并保存筛选前记录和排除依据。
7. **最终复核。** `clean.iqr` 默认 1.5，仅对最终各数值列做全表筛查，标记不改变值，n 小于 4 或围栏溢出返回未判定。设为 `null` 关闭。此项与第 3 步显式处理分开统计。

## 逐项回查

- 从统计编号查 `lineage.json` 中的原始行号，再回查 `clean.csv`、`changes.csv`、`raw.csv` 和连接血缘。变更表保留动作、前后 JSON 值和原因。派生行的前值是按参数顺序排列的输入。单位系数查 `mapping.csv` 和逐行 number 日志。`transforms.json` 汇总填补目标与供值行、各组阈值、派生有效数和筛选前后分母。
- `quality.json` 的 `missing`、`missing_classes`、`missing_rate` 统计原缺失，`invalid` 另计解析或约束问题。派生列缺失指输入缺失，未定义值归 invalid，分母为派生时的保留行数，见 `missing_denominator`。每个 `stages` 成员给出处理前后分母、剔除数、保留率、各字段缺失数与率和数值分布，空分母返回 null。原量纲分布查 `source_distribution`，混合单位按 `by_source_unit` 分开。最终值查 `missing_after`、`missing_rate_after`、`outliers`。
- 核对 `rows_in = rows_out + dropped`。只按 `action=drop` 统计删除，每行只计入首次排除原因。核对最终每个数值列的 `n + missing_after = rows_out`。不要把重复、缺失、异常的标记数累加当作删行数。
