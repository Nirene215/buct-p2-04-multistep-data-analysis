# 按案例契约交付

先看输入的 `case.json`、`task.md` 和本轮输出的 `contract.json`。核对工作区 `inventory.json` 的字段提示，确认分母、单位、文件名与类型。分析结束时 `result.json` 已有可确定的值，缺项及原因见 `issues`、`exceptions` 和本轮 `audit.json`。在 `review.json` 仅补充缺项或修正推断。逐项复核后设 `confirmed: true`，再执行 [finish 和 verify](usage.md)。

## 常见形状

支持字段名列表、以 `name`、`field` 或 `key` 命名的描述符列表、直接键值对象，以及 `required`、`required_fields`、`fields`、`properties`。可混用顶层自定义字段、嵌套对象、数组和文件要求。以下为合成示例，终值来自本轮数据。

```json
{
  "required": ["case_id", "status", "metrics", "groups", "report", "custom"],
  "properties": {
    "status": {"enum": ["complete", "partial", "failed"]},
    "metrics": {
      "type": "object",
      "required": ["retained", "mean_g", "valid_n"],
      "properties": {"retained":"integer", "mean_g":"number", "valid_n":"integer"}
    },
    "groups": {
      "type":"array",
      "items":{"type":"object","properties":{"group":"string","mean":"number","n":"integer"}}
    },
    "report": {"type":"path", "required":true, "value":"docs/analysis.md"},
    "custom": {"type":"number"}
  },
  "required_files": ["result.json", "data/clean.csv", {"name":"figure", "path":"docs/plot.png"}]
}
```

字段描述符可用 `required: false` 标为可选。若给出必填清单，`properties` 中未列为必填的其他字段可省略。没有必填清单时默认尝试并要求填齐声明字段。`additionalProperties: false` 限制额外字段，原始 `case_id` 始终保留，冲突时记录未决。结构检查涵盖常见类型、枚举、常量、数值界限、字符数、数组长度、成员、`uniqueItems`、嵌套必填项和额外字段。遇到引用、组合模式等完整 JSON Schema 约束需另行核验。

## 数字和证据

| 示例字段 | 自动取值规则 |
|---|---|
| `rows_in`、`retained`、`dropped`、`duplicate_rows` | 清洗质量报告中的原始数、保留数、剔除数、整行重复数。|
| `mean`、`average`、`valid_n`、`sd`、`median` | 唯一可用总体指标的均值、有效数、样本标准差、中位数等。可用 `mean_g` 匹配唯一的克单位指标，或用 `mass_mean` 匹配标准列 `mass`。|
| `summary`、`groups` | 总体和分组汇总数组，或单列分组汇总数组。对象数组按要求提取成员。|
| `corr`、`n_pairs`、`sample_ids`、`used_rows` | 唯一一项相关的系数、完整对数及对应行。编号列从 `sample_id`、`sample` 或“样本编号”中唯一确定。若无相关而有唯一总体指标，编号和行号取该指标的有效行。|
| `tests`、`p_value`、`p_holm`、`p_bh`、`effect_size` | 检验数组、单一检验的原始与校正 p 值和效应量。检查检验族和效应量定义。|
| `corr_ci`、`corr_p_bh`、`slope`、`slope_ci`、`r2` | 唯一相关分析的区间、BH 校正 p 值，以及一元回归斜率、区间和拟合的 R²。仅从已有计算记录取值。|
| `fisher_or`、`rr`、`rd`、`or_ci`、`rr_ci`、`rd_ci`、`cramers_v` | Fisher 比值比、单项二分类分析的风险比、风险差、效应区间或列联强度。复核两组方向、事件定义与零格处理。|
| `report`、`figure`、`charts`、`cleaned_data`、`changes` | 报告、唯一图、图路径数组、清洗表和变更日志的输出相对路径。使用 `type: "path"` 可明确要求文件。|
| `chart_reasons`、`chart_paths`、`query_paths` | 图型选择说明、图文件路径数组和成功查询的结果表路径数组。图优先取 PNG，缺失时保留可用的 SVG。|
| `report_checks` | 指定对象类型时读取报告核对结果，`verified` 和 `finding_pointers` 用输出相对路径标明表格和审计记录。指定路径类型时返回核对文件的位置。|

若同时做多种推断，优先使用契约规定的对象和编号。比如 `correlation` 作为数值取 r，作为对象可取 `r`、`n_pairs`、`ci`、`p_value`、`p_bh` 等字段。`regression` 可取单个模型对象，`fisher` 可取唯一 Fisher 检验对象。`tests`、`regressions`、`correlations` 的数组成员都可按 `items.properties` 选列。成员里的 p 值和区间只读该条记录。未限定归属的 `p_value`、`ci` 等沿用检验优先的顺序，若无组间检验才尝试相关分析。多项时可用 `T2_p_bh` 或 `review.values` 中的 `$from` 按实际编号绑定。

不确定的数值不从示例、`value` 或枚举猜测。多个总体指标同单位、多个图或多次检验时，核实编号后在复核文件中手动指定。下段可与上例搭配，前提是原题将 `custom` 定义为第一个总体指标的样本标准差，且已核实该行。

```json
{
  "confirmed": true,
  "values": {"custom": {"$from":"/summary/0/sd"}},
  "files": {"data/clean.csv":"clean.csv"},
  "unresolved": []
}
```

`values` 可使用嵌套对象、数组、`$from`、`$file`、`$json` 和 `$column`。见 [引用语法](usage.md)。保留前导零时选文本编号列，如 `{"$column":"sample","used_by":"S1"}`。显式填写的 `issues` 和 `exceptions` 可遵循原契约类型，真实未决事项仍进入审计和内部状态。用 `status_map` 做等义状态映射，不能将失败或未复核标成成功。

## 固定文件名与预检

`required_files` 接受相对路径列表、含名称与路径的对象列表、字段名到路径或路径数组的映射。`type: "path"` 的 `value` 可指定固定文件名。清单独立于结果字段。使用正斜线，文件必须在输出目录内。输入清单中的原始 `sources[].path` 相对于本轮 `snapshot/`，交付文件路径相对于输出根目录。

以下契约要求排序固定的两份图和两张表。图型需要已在方案中指定并实际成功绘制。路径数组支持 `{"type":"array","items":"path"}` 或简写 `"path[]"`。

```json
{
  "required": ["case_id", "status", "panels", "tables"],
  "properties": {
    "panels": "path[]",
    "tables": {"type":"array","items":"path","value":["data/clean.csv","data/summary.csv"]}
  },
  "required_files": {"panels":["plots/heatmap.svg","plots/scatter_fit.svg"]}
}
```

图名中的 `grouped_bar`、`paired_slope`、`heatmap`、`scatter_fit`、`forest` 对应具体图型。`forest_or` 和 `forest_rd` 还会核对实际绘图参数中的效应量。仍有多张同型图时，请在 `review.files` 逐一指定图源，或按目标顺序填写 `review.values.panels` 的 `$file` 数组。某项未匹配时保留其他已落盘的路径，缺项记为 `null` 并报告未决。测量字段允许空值时仍需区分真实无定义与尚未定位，后者不能直接标为完成。

脚本优先匹配本轮同名产物、已知字段和唯一对应的图，按需建立副本。手工映射用 `review.files`，左侧为输出根目录相对目标，右侧为本轮目录相对来源。专项产物放本轮 `extra/`，如 `{"files":{"tables/compare.csv":"extra/contrast.csv"}}`。不更改扩展名来代替格式转换。副本及校验和记在 `delivery.json`。复制报告时调整 Markdown 相对链接。复跑只更新有登记且内容未改的同案例副本，拒绝覆盖无关文件。

`verify` 复查实际文件、非空、路径范围、结果类型、非有限数和登记副本的 SHA-256。文本按 UTF-8 读取，检查 JSON、CSV/TSV、PNG 数据与校验、SVG 根元素、Office 压缩包及主 XML。PDF、JPEG 仅检查头尾标记，其他未知格式检查能否打开和非空。交付前仍须查看渲染效果、内容、单位和数据来源。未找到文件时核对 `review.files`，缺少数据或执行失败时查 `audit.json` 的步骤和 `requirements.json`。重算需使用新运行目录。
