"""Render compact Markdown from tracked values, and check estimates against the saved CSV."""
import csv
import json
import math
import statistics as st
from sources import read_json, save_csv


def ranks(values):
    """Average 1-based ranks, assigning ties by their first and last positions."""
    from bisect import bisect_left, bisect_right
    ordered = sorted(values)
    return [(bisect_left(ordered, v) + bisect_right(ordered, v) + 1)/2 for v in values]


def paired_check(table, item, trace):
    x, y = item["x"], item["y"]
    valid = [r for r in table if r[x] != "" and r[y] != ""]
    excluded = [int(r["_row"]) for r in table if r[x] == "" or r[y] == ""]
    matched = (trace["used"] == [int(r["_row"]) for r in valid] and trace["excluded"] == excluded
               and item["n"] == len(valid) and item["excluded"] == len(excluded))
    if item["status"] != "ok":
        return [item["id"], len(valid), len(excluded), None, "membership_only", matched]

    def normalized(field):
        values = [float(r[field]) for r in valid]
        if item["method"] == "spearman":
            values = ranks(values)
        center = math.fsum(values) / len(values)
        scale = math.hypot(*(v-center for v in values))
        return [(v-center)/scale for v in values]

    r = math.fsum(a*b for a, b in zip(normalized(x), normalized(y)))
    return [item["id"], len(valid), len(excluded), r, item["method"],
            matched and math.isclose(item["r"], r, rel_tol=1e-9, abs_tol=1e-12)]


def check_numbers(out, state):
    """Independently group the serialized table, then check source-row membership and moments."""
    with (out / "clean.csv").open(encoding="utf-8", newline="") as fp:
        table = list(csv.DictReader(fp))
    ids = [int(r["_row"]) for r in table]
    qa = state["quality"]
    if (len(table) != qa["rows_out"] or len(table) + qa["dropped"] != qa["rows_in"]
            or ids != sorted(set(ids)) or any(i < 1 or i > qa["rows_in"] for i in ids)):
        raise ValueError("clean.csv record count or source record order mismatch")
    with (out / "changes.csv").open(encoding="utf-8", newline="") as fp:
        dropped = [int(r["_row"]) for r in csv.DictReader(fp) if r["action"] == "drop"]
    if sorted(ids + dropped) != list(range(1, qa["rows_in"]+1)):
        raise ValueError("row retention and removal do not partition input")
    lineage = read_json(out / "lineage.json")
    rows, failures = [], []

    # Build a single index per grouping to avoid a complete rescan for every group.
    group_index = {}
    numeric = set()
    for item in state["summary"]:
        numeric.update(k for k,v in item["group"].items() if isinstance(v,(float,int)))
    for s in state["summary"]:
        fields=tuple(s["group"])
        if fields and fields not in group_index:
            index=group_index[fields]={}
            for record in table:
                key=tuple(None if record[k]=="" else float(record[k]) if k in numeric else record[k] for k in fields)
                index.setdefault(key,[]).append(record)
        members=group_index[fields].get(tuple(s["group"].values()),[]) if fields else table
        valid = [r for r in members if r[s["field"]] != ""]
        missing = [int(r["_row"]) for r in members if r[s["field"]] == ""]
        x = sorted(float(r[s["field"]]) for r in valid)
        n = len(x)
        mu = math.fsum(x)/n if n else None
        estimates = {"mean": mu, "median": st.median(x) if n else None,
                     "min": x[0] if n else None, "max": x[-1] if n else None,
                     "sd": math.sqrt(math.fsum((v-mu)**2 for v in x)/(n-1)) if n>1 else None}
        traced = lineage[s["id"]]
        equal = (n == s["n"] and len(members) == s["total"] and len(missing) == s["missing"]
                 and missing == traced["excluded"] and [int(r["_row"]) for r in valid] == traced["used"])
        for k, value in estimates.items():
            if value != s[k] and (value is None or s[k] is None or
                                  not math.isclose(value, s[k], rel_tol=1e-9, abs_tol=1e-12)):
                equal = False
        rows.append([s["id"], n, len(missing), *estimates.values(), equal])
        if not equal:
            failures.append(s["id"])
    save_csv(out / "checks.csv", ["id", "n", "missing", "mean", "median", "min", "max", "sd", "pass"], rows)
    pairs = [paired_check(table, item, lineage[item["id"]]) for item in state["statistics"]["correlations"]]
    if pairs:
        save_csv(out / "pair_checks.csv", ["id", "n", "excluded", "r", "method", "pass"], pairs)
        failures.extend(r[0] for r in pairs if not r[-1])
    if failures:
        raise ValueError(f"recalculation failed for {failures}")
    return {"summary_checked": len(rows), "pairs_checked":len(pairs), "rows_reconciled": qa["rows_in"]}


def cell(x):
    if x is None:
        return "—"
    if isinstance(x, float):
        return format(x, ".6g")
    if isinstance(x, (list, dict)):
        x = json.dumps(x, ensure_ascii=False)
    return str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", r"\|").replace("\n", " ")


def table(lines, headings, rows):
    lines.extend(["", "| " + " | ".join(headings) + " |", "|" + "---|"*len(headings)])
    for row in rows:
        lines.append("| " + " | ".join(map(cell, row)) + " |")
    lines.append("")


def content(state, out):
    s = state
    lines = [f"# {cell(s.get('title') or s['case_id'] or '数据分析')}", "",
             f"案例 {cell(s['case_id'])} · {s['run_dir']} · **{s['status']}** · v{s['version']}", ""]
    if s.get("findings"):
        lines += ["## 主要发现", ""] + [f"- {x}" for x in s["findings"]] + [""]
    if s.get("source"):
        source = s["source"]
        lines += [f"分析表取自 `{cell(source['path'])}`，共 {source['rows']} 条原始记录。"]
        if (out / "mapping.csv").exists():
            lines += ["字段解释、单位、证据位置与变换见 [字段表](mapping.csv) 和 [方案](plan.json)。"]
        lines += [""]
    if s.get("joins"):
        lines += ["## 关联覆盖情况", "", "按 [逐行关联记录](join_lineage.csv) 回查右表序号与排除步骤。"]
        keys = ("id","how","before","matched","match_rate","dropped","rows")
        table(lines, ["关联","方式","关联前","匹配","匹配率","剔除","关联后"],
              [[item[k] for k in keys] for item in s["joins"]])
    if s.get("quality"):
        q = s["quality"]
        lines += ["## 记录取舍", "",
                  f"原始 {q['rows_in']} 行，剔除 {q['dropped']} 行，保留 {q['rows_out']} 行。"
                  f"整行相同的额外记录 {q['duplicate_rows']} 行，同键异值 {q['key_conflicts']} 组。"
                  f"数值解析失败 {q['malformed']} 格。重复计数与剔除计数可能重叠。",
                  "", "缺失按单元格计。无效包括解析失败与取值违规。IQR 标记只作复核，横线表示未计算或不适用。"]
        table(lines, ["字段", "初始缺失", "初始分母", "无效", "填补", "最终缺失", "最终缺失率", "IQR 标记"],
              [[k, v, q["missing_denominator"][k],q["invalid"][k],q["imputed"].get(k,0),
                q["missing_after"][k], q["missing_rate_after"][k], q["outliers"].get(k)] for k,v in q["missing"].items()])
        lines += ["初始分母按字段形成时点计算，最终缺失率的分母为保留行数。"
                  "默认 IQR 标记单独列示，指定规则及插补来源见 [变换记录](transforms.json)。"]
        table(lines,["阶段","处理前","剔除","保留","阶段保留率"],
              [[s[k] for k in ("stage","before","dropped","rows","retention_rate")] for s in q["attrition"]])
        lines += ["[逐项变更](changes.csv) · [各阶段分布与阈值](quality.json) · [分析表](clean.csv)", ""]
    if s.get("crosscheck"):
        c = s["crosscheck"]
        lines += ["## 数据源对照", "",
                  f"主表 {c['primary_n']} 行，对照表 {c['other_n']} 行，含重复次数配对 {c['matched']} 行。"
                  f"仅比较[指定列](crosscheck.json)，有 {c['difference_count']} 种取值的出现次数不同。", ""]
    if s["queries"]:
        lines += ["## 数据库查询"]
        table(lines, ["编号", "问题", "状态", "结果行", "定位或错误"],
              [[r["id"],r.get("purpose"),r["status"],r.get("rows"),r.get("file",r.get("error"))] for r in s["queries"]])
    if s["summary"]:
        def display(n):
            return format(n,"."+str(s["decimals"])+"f") if "decimals" in s and n is not None else n
        precision = f"表内测量值显示 {s['decimals']} 位小数" if "decimals" in s else "显示至多六位有效数字"
        lines += ["## 描述统计", "", "按指标排除缺失，SD 为样本标准差。"+precision+"，复算请用未预先舍入的[统计结果](statistics.json)。"]
        table(lines, ["编号","组别","指标","单位","有效 n","缺失","均值","SD","中位数","最小","最大"],
              [[r["id"], r["group"] or "总体", r["field"], r["unit"], r["n"], r["missing"], display(r["mean"]),
                *[display(r[k]) for k in ("sd","median","min","max")]] for r in s["summary"][:48]])
        if len(s["summary"]) > 48:
            lines += ["仅展示前 48 项，完整数据见 [summary.csv](summary.csv)。", ""]
    panels = [
        ("counts","类别频数", "id field level n total proportion"),
        ("correlations","完整数据对的相关性", "id method x y n excluded r ci p p_holm reason"),
        ("regressions","样本内线性拟合", "id y x n intercept coefficients r2 rmse reason"),
        ("tests","组间及配对比较", "id method group levels field n statistic df p p_holm effect_name effect ci_for ci reason")]
    for key, title, names in panels:
        data = s["statistics"].get(key, [])
        if data:
            lines += ["### " + title + ("（前 32 项）" if len(data) > 32 else "")]
            table(lines, names.split(), [[item.get(k) for k in names.split()] for item in data[:32]])
    methods = [r for k in ("correlations","regressions","tests") for r in s["statistics"].get(k,[])]
    if methods:
        lines += ["### 设计、诊断与推断", "", "区间置信水平由 alpha 决定。Holm 控制族错误率，BH 控制发现中的错误比例期望。"
                  "诊断只用于识别风险，观察性关联不说明因果。"]
        table(lines,["编号","选择依据","设计前提","比较族","alpha","Holm p","BH p"],
              [[r.get(k) for k in ("id","method_reason","assumptions","family","alpha","p_holm","p_bh")] for r in methods[:96]])
        for item in methods[:96]:
            detail={k:item[k] for k in ("diagnostics","coefficient_table","sensitivity","permutation","simulation") if item.get(k)}
            if detail:
                lines += [f"<details><summary>{cell(item['id'])} 诊断、系数与补充分析</summary>", "",
                          "```json",json.dumps(detail,indent=2,ensure_ascii=False).replace("<","\\u003c").replace("`","\\u0060"),"```","","</details>",""]
        binary=[r for r in methods if "risk_difference" in r]
        if binary:
            lines += ["### 二分类效应", "", "按 levels 的首组相对次组，事件取 categories 首项。"
                      "空值及无界端点结合零格标志和区间方法解读，详见统计结果。"]
            keys="id levels event observed risk_difference risk_difference_ci risk_ratio risk_ratio_ci odds_ratio odds_ratio_ci zero_cell".split()
            table(lines,keys,[[r.get(k) for k in keys] for r in binary[:32]])
        if any("cramers_v" in r for r in methods):
            table(lines,["编号","Cramér’s V","低期望频数格数","模拟信息"],[
                [r.get(k) for k in ("id","cramers_v","expected_below_5","simulation")] for r in methods if "cramers_v" in r][:32])
    if (out / "statistics.json").is_file():
        lines += ["详细方法与可用诊断见 [statistics.json](statistics.json)。按编号查 [lineage.json](lineage.json) 的原始行号，"
                  "再以 `_row` 回查 [raw.csv](raw.csv)。分组内的排除数限于本组。", ""]
    if s["figures"]:
        lines += ["## 图形与选择依据", ""]
    for i,fig in enumerate(s["figures"]):
        if i<len(s.get("chart_reasons",[])):
            reason=s["chart_reasons"][i]
            lines += [f"**{reason['id']}** · {reason['reason']}", ""]
        lines += [f"![{cell(fig.get('type', 'figure'))}]({fig.get('png') or fig['svg']})", "",
                  f"{cell(fig['caption'])} [图源数据]({fig['data']}) · [绘图统计]({fig['geometry']}) · [SVG]({fig['svg']})", ""]
    lines += ["## 局限与未决事项", ""]
    issues = list(dict.fromkeys(s["errors"] + s["uncertainty"] + s.get("issues", [])))
    lines += ["- " + cell(msg) for msg in issues] or ["本次检查未报告额外问题。"]
    lines += ["", "## 复核", "", "各步耗时、状态、版本与来源见 [运行记录](audit.json)。"]
    if (out/"plan.json").exists():
        lines += ["根据 [运行方案](plan.json) 使用本次保存的 scripts/ 与 snapshot/ 重跑。"]
    if (out/"requirements.json").exists():
        items=s.get("requirements",[])
        lines += [f"[任务清单](requirements.json) 共 {len(items)} 项，"
                  f"{sum(it['status']=='reviewed' for it in items)} 项已经复核。"]
    if (out/"sql_checks.json").exists():
        lines += ["[SQLite 对照及行号核对](sql_checks.json)从导出的数据重新计算总体统计。"]
    if (out/"figure_checks.json").exists():
        lines += ["[图源复核](figure_checks.json)记录图形纳入数和数据行一致性。"]
    if (out / "checks.csv").exists():
        lines += ["[汇总复算](checks.csv)逐项核对样本数、缺失、均值、标准差、中位数、极值和行号。"]
    if (out / "pair_checks.csv").exists():
        lines += ["[相关复算](pair_checks.csv)核对配对行与可计算的相关系数。"]
    if (out/"report_checks.json").exists():
        lines += ["[报告数值来源与模型复算](report_checks.json)列出结果表路径、原始精度及可独立复算的模型指标。"]
    return "\n".join(lines)+"\n"


def render(state,out):
    (out/"report.md").write_text(content(state,out),encoding="utf-8")
