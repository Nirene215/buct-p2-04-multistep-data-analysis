# 统计方案与复核

在 `plan.analysis` 填清洗后的标准列名。先核对一行代表的观测单位、重复测量关系、指标单位、组别编码和目标比较。字段里的编号、日期代码、批次代码通常不作连续变量。下方为示例片段，各选项均可省略，仅启用任务需要的项目。统计由 `scripts/stats.py` 组织，`inference.py` 计算区间与校正，`diagnostics.py` 提供诊断及可选补充分析。

```json
{
  "analysis": {
    "measures": ["mass", "time"],
    "group_by": ["batch"],
    "counts": ["batch"],
    "correlations": [["mass", "time"]],
    "method": "spearman",
    "regressions": [{"x": ["time"], "y": "mass"}]
  }
}
```

## 分母与来源

- `measures` 默认取所有声明为 `number` 的字段。只需频数时可置为 `[]`。每个指标单独排除缺失，保留未被清洗规则移除的重复记录和标记值。若要共用完整样本，应明确指定清洗的 `drop_missing` 并报告由此损失的记录。
- `group_by` 默认空数组，输出总体。指定多个字段时额外输出实际存在的联合分组。分组键缺失也单列为 `null`。指定的分组字段列表不会自动做各自的边际汇总。总体均值由全体有效行计算。避免用高基数字段或个体编号拆组。
- `summary.csv` 和 `statistics.json` 中 `summary` 的 S 项含总体或组别、字段、单位、总行数 `total`、有效数 `n`、缺失数 `missing`、均值、样本标准差 `sd`（分母 n−1）、`se`（sd/√n）、最小值、Q1、中位数、Q3、最大值与 IQR。分位数在从零计的下标 (n−1)p 处线性插值。n=1 时 sd、se 为空，n=0 时该项为 `no_data`。只有独立同分布抽样等前提适用时才将 se 解释为均值标准误。
- `counts` 按指定的每个字段分别生成 C 项频数，含缺失类别，`proportion` 分母为全部保留行。每个字段各类别频数和应等于保留行数。
- `statistics.json` 的 `results` 保存 C、R、M、T 项。按 `id` 在 `lineage.json` 查主表记录号列表 `used` 和 `excluded`，再凭 `_row` 查清洗值、原值与变更。连接数据还需按 `join_lineage.csv` 回查副表。S 项的排除仅在本组内计算，C 项记录类别成员，R、M、T 从全体保留行筛选。T 项的排除还包括未选定类别与分组缺失的记录。核对 `n` 等于使用行数，并从这些行复算任务主指标。清洗阶段的删行另查 `changes.csv`。

## 相关与线性模型

- `correlations` 接受数值字段对的列表，也可设为 `"all"` 展开 `measures` 的所有不重复组合。R 项按每对同时非空的记录计算。线性关系可选默认的 `pearson`，单调关系可选 `spearman`（并列用平均秩）。先查散点分布、异常点与潜在混杂。默认只报告 `r` 等描述信息。若需双侧推断，在 `analysis.correlation_assumptions` 写明独立观测及适用分布的依据。Pearson 的零相关检验按二元正态假设，至少 4 对才给 Fisher z 区间。Spearman 用渐近 p 值及整对重抽的自助区间。小样本、多并列值时应另核对置换检验是否适用。
- `regressions` 每项列出一个响应 `y` 与一个或多个预测变量 `x`。M 项用 NumPy 最小二乘拟合含截距的模型，只纳入该模型所需列均有效的记录。输出原量纲系数、截距、矩阵秩与条件数、残差自由度、样本内 R²、调整 R²、RMSE（分母 n）和 MAE。残差自由度为零时不报调整 R²。检查尺度、共线性、线性与残差模式。样本内拟合不能证明预测泛化或因果关系。需要外部验证、分层抽样、类别编码或稳健标准误时另存可复算的专项代码与数据划分。
- 在单个 `regressions` 对象中写明 `assumptions` 才启用系数推断，须有独立、零条件均值、同方差和正态误差等依据。查 `coefficient_table` 的 `term`、`estimate`、`se`、`t`、`p` 和 `ci`，首行 `term=null` 代表截距。近乎完全拟合或无残差自由度时保留可用点估计并标明推断受限。
- 一元模型可直接取 `slope` 和开启推断后的 `slope_ci`。在 `diagnostics` 查残差平方和、残差标准差、最大杠杆值、Cook 距离超过 4/n 的原始行和不可计算的行。筛查线只用于复核。Durbin–Watson 按输入顺序计算，只有顺序本身有意义时才据此讨论序列相关。开启推断后还检查残差 Shapiro–Wilk 和 Koenker 版 Breusch–Pagan（残差平方辅助回归 nR²）。样本很小或残差平方近似常量时不宜依赖这些检验。

## 独立组、列联表与配对比较

仅在任务确需推断且有依据时，向 `analysis` 添加 `tests` 和可选 `alpha`（默认 0.05）。以下为语法示例，执行时将 `assumptions` 换为经核实的设计、诊断和来源位置。无法确认对象间独立性时保留描述统计并说明限制。聚类、多时间点重复测量、删失或加权数据需要相应的专项方法。

```json
{
  "alpha": 0.05,
  "tests": [
    {"field":"mass","group":"batch","levels":["A","B"],"method":"welch","family":"primary","sensitivity":true,
     "assumptions":"示例中的实验记录第 2 节规定每个样品仅使用一次，随机分组。分组图未见强偏态或极端点。"},
    {"field":"pass","group":"batch","levels":["A","B"],"categories":["yes","no"],"method":"fisher","family":"primary",
     "assumptions":"示例中的实验记录第 2 节规定独立样品各测一次。合格与不合格互斥。"},
    {"field":"after","group":"before","subject":"sample_id","method":"paired_t","family":"secondary",
     "permutation":true,"assumptions":"示例记录每个样品一行，样品独立，前后测同量纲。零假设下配对差可交换符号。"}
  ]
}
```

独立组 T 项按实际类型匹配 `levels`。省略时按非空组别初现顺序纳入。连续指标要求每组至少两个有效值，仍需评估样本量与统计功效。列联表以 `group` 为行，`field` 为列，`categories` 可选定列及顺序，默认按有效行中首次出现的类别顺序。零边际或超过一万格时先核对设计。报告各组 n、效应方向和大小、统计量、可用自由度、p 值与局限。

配对 T 项只接受宽表，一行对应同一对象的前后两次测量。以 `field` 减 `group`，不设 `levels`。建议提供 `subject`，其在完整行中重复则拒算。排除缺测或指定编号为空的记录，n 为完整对数。至少两对。量纲和尺度必须一致，长表需先核对每个对象在每个时点的唯一性，再按编号转换并保留源行映射。

| 方法 | 使用条件和估计量 |
|---|---|
| `student`、`welch` | 两独立组均值比较，组内近似正态或均值抽样近似可靠。Student 采用合并方差，要求方差相近。Welch 允许异方差，采用 Welch–Satterthwaite 自由度。均为双侧 t 检验。报告 levels 第一组减第二组的均值差与 t 区间，另给以合并样本 SD 标准化的 Cohen d。异方差时优先解读原量纲差。 |
| `mannwhitney` | 两独立组双侧 Mann–Whitney U。无并列、小组 n≤8 且总 n≤1000 时用精确法，其余用并列与连续性校正的渐近法。报告第一组的 U 及秩二列相关 `2U/(n₁n₂)−1`，正值代表第一组较大值更常见。不同分布形状下不能直接解释为中位数差。 |
| `anova` | 单因素独立组，误差近似正态且方差相近。输出总体 F 检验和 η²（组间平方和除以总平方和）。 |
| `kruskal` | 独立组的秩分布比较。给出并列校正的 Kruskal–Wallis H、渐近 p 和 H/(N−1)。小组样本不足时谨慎解释，只有在分布形状可比时才讨论位置差异。 |
| `chi2` | 独立观测的互斥分类计数。保存 `observed`、`expected`、未作连续性校正的 Pearson χ²、自由度及 Cramér V。存在期望频数低于 5 的格子时复核近似。 |
| `fisher` | 固定边际，按表概率不超过观测表概率计算双侧 p。2×2 使用精确法。更大表用 Fisher–Freeman–Halton 的 Monte Carlo 近似，`statistic` 是单元格频数阶乘对数之和，另给 Cramér V 及其区间。 |
| `paired_t` | 以配对差为分析单位，给出双侧 t、平均变化及其 t 区间和均差除以差值样本标准差的 `cohen_dz`。差值无变异时 t 无定义。 |
| `wilcoxon` | 适用于差值分布近似对称的独立配对。剔除零差后，对绝对差取平均秩，统计量为正负秩和的较小值。非零差不超过 40 时按给定秩枚举符号分布，更多时按并列调整的正态近似。报告正负秩和之差除以两者之和的效应量，按完整对重抽估计区间。 |

查看 `method_reason`、`diagnostics` 及 `assumptions`。独立组内、配对差、推断性相关两列及模型残差，非恒定且 n 为 3 至 5000 时提供 Shapiro–Wilk 诊断。独立数值组另给可计算的中位数中心 Levene 诊断。列联表检查边际、零格及期望频数。独立性须回查设计。诊断 p 值不能证明前提成立，也不触发自动切换。

### 2×2 的方向与零格

在 `chi2` 或 `fisher` 中显式写明 `levels` 和 `categories`，以第一列为事件，比第一组和第二组。核对 `event`、`reference_group`、`observed`、`risks`。若表为 [[a,b],[c,d]]，则两组比例为 a/(a+b) 与 c/(c+d)。以下字段各附 `_ci` 和 `_ci_method`。病例对照抽样不能直接由样本比例估计总体风险，使用前应确认设计。

- `risk_difference` 为第一组减第二组，用 Newcombe 方法合并两组 Wilson 区间。
- `risk_ratio` 为第一组除以第二组，用 Katz 对数区间。有一组无事件时，改取各自 1−α/2 的 Wilson 区间，交叉端点相除形成 Bonferroni 近似区间。
- `odds_ratio` 为 ad/(bc)，给出固定边际的条件精确等尾区间。零格不加伪计数。比值或上界为正无穷时对应值为 null，另见 `_unbounded`、`_ci_upper_unbounded` 布尔标志。不要用 0 替代无穷。

### 敏感性和小样本补充

在 `analysis` 或单个 `tests` 对象设置 `sensitivity`、`permutation`，布尔值，默认关闭，单项设置优先。全局选项也用于已提供推断依据的相关分析。仅在备选方法前提适用时开启。补充 p 值用于评估稳健性，不进入主检验族，不据此改选主结果。

- `sensitivity=true` 在完全相同的观测集上对照 Welch、Student 与 Mann–Whitney，或对照 ANOVA 与 Kruskal–Wallis、配对 t 与 Wilcoxon、Pearson 与 Spearman、χ² 与 Fisher。对照前注明不同方法检验的参数和零假设。
- `permutation=true` 需要交换性依据。独立组随机置换组标签，两组按绝对均值差，多组按组间平方和，秩检验先对合并样本取秩。配对差随机换符号，相关分析打乱两列的配对关系。两组总 n≤1000 且分配数≤10000、非零带符号秩或配对差数≤13、相关 n≤7 时穷举，其余用种子 42 重复 499 至 4999 次。按极端次数与总次数之比计算，模拟时分子分母各加 1。异方差下均值相同不足以保证组标签可交换。
- 列联表按固定边际模拟 Pearson χ² 的尾概率。多分类 Fisher 主检验也在固定边际下抽样，但按表概率排序。两种模拟均为 9999 次，种子 42，`mc_se` 为模拟标准误。报告时标注近似及误差。

## 区间与多重比较

按 `effect_name` 与 `effect` 识别主效应量，`ci_for` 标明区间目标，`ci_method` 标明计算方法。所有区间均为单项的 1−α 区间。ANOVA、Kruskal–Wallis、Mann–Whitney 和 χ² 的效应量用固定各组样本量的组内重抽百分位区间。Kruskal–Wallis 的 H/(N−1) 可按合并平均秩的组间平方和占比复算。Spearman 的区间按配对记录重抽。随机种子 42，`bootstrap` 记录抽样单位、次数及有效次数。默认 2000 次，大表降低重复数，秩及方差分析的总抽样输入超过 5 万个数时跳过区间。有效次数不足 90% 时不报告区间。稀疏表、小样本或边界效应的区间可能偏窄或退化。

`tests` 默认同属一个检验族。为每次预定的组对指定 `levels`，用 `family` 显式区分预先约定的不同检验族。全部推断性相关系数另成一族，可用 `correlation_family` 命名。每个模型的系数含截距各自成族。这几类结果即使同名也不会跨表合并。按 `family_size` 核对比较数，未算出的比较仍计入预定族大小。

保留原始 `p` 和两种校正。Holm 的 `p_holm` 与 `reject_holm` 用于控制家族错误率。Benjamini–Hochberg 的 `p_bh` 与 `reject_bh` 适用于独立或满足相应正依赖条件的错误发现率控制。应按预定目标解读。总体显著不能定位具体组对，未拒绝也不证明等效。

## 失败处理

未知字段、类型冲突和配置错误需要先改方案。单项依赖缺失为 `unavailable`，推断依据缺失为 `unverified`，常量相关、秩亏模型或样本不足等为 `undefined`，保留估计但推断未完成为 `partial`，其他运行错误为 `failed`。按 `reason`、`errors` 与 `warnings` 复查。无法计算的值不能以 0 替代。

标准库可完成描述、频数、相关系数、一元 OLS 点估计、自由度为 1 或 2 的卡方 p 值，以及总样本数不超过 5000 的 2×2 Fisher 精确检验和区间。更大的 Fisher 表调用 SciPy 的 `contingency.odds_ratio`。多元 OLS、其他推断与区间按需使用 NumPy 或 SciPy。缺库时先查看可用结果的范围，再决定是否补库重跑。
