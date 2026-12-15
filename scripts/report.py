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

    def same_group(text, level):
        if level is None:
            return text == ""
        if isinstance(level, (int, float)):
            return text != "" and float(text) == level
        return text == level

    for s in state["summary"]:
        members = [r for r in table if all(same_group(r[k], v) for k, v in s["group"].items())]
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


def render(state, out):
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
    if s.get("quality"):
        q = s["quality"]
        lines += ["## 记录取舍", "",
                  f"原始 {q['rows_in']} 行，剔除 {q['dropped']} 行，保留 {q['rows_out']} 行。"
                  f"整行相同的额外记录 {q['duplicate_rows']} 行，同键异值 {q['key_conflicts']} 组。"
                  f"数值解析失败 {q['malformed']} 格。重复计数与剔除计数可能重叠。",
                  "", "缺失按单元格计。无效包括解析失败与取值违规。IQR 标记只作复核，横线表示未计算或不适用。"]
        table(lines, ["字段", "原缺失", "无效", "最终缺失", "IQR 标记"],
              [[k, v, q["invalid"][k], q["missing_after"][k], q["outliers"].get(k)] for k,v in q["missing"].items()])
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
        lines += ["## 描述统计", "", "按指标排除缺失，SD 为样本标准差。显示至多六位有效数字，复算请用未预先舍入的[统计结果](statistics.json)。"]
        table(lines, ["编号","组别","指标","单位","有效 n","缺失","均值","SD","中位数","最小","最大"],
              [[r["id"], r["group"] or "总体", r["field"], r["unit"], r["n"], r["missing"], r["mean"],
                r["sd"], r["median"], r["min"], r["max"]] for r in s["summary"][:48]])
        if len(s["summary"]) > 48:
            lines += ["仅展示前 48 项，完整数据见 [summary.csv](summary.csv)。", ""]
    panels = [
        ("counts","类别频数", "id field level n total proportion"),
        ("correlations","完整数据对的相关性", "id method x y n excluded r reason"),
        ("regressions","样本内线性拟合", "id y x n intercept coefficients r2 rmse reason"),
        ("tests","独立组比较", "id method group levels field n statistic p p_holm mean_difference ci eta2 reason")]
    for key, title, names in panels:
        data = s["statistics"].get(key, [])
        if data:
            lines += ["### " + title + ("（前 32 项）" if len(data) > 32 else "")]
            table(lines, names.split(), [[item.get(k) for k in names.split()] for item in data[:32]])
    if (out / "statistics.json").is_file():
        lines += ["详细方法与可用诊断见 [statistics.json](statistics.json)。按编号查 [lineage.json](lineage.json) 的原始行号，"
                  "再以 `_row` 回查 [raw.csv](raw.csv)。分组内的排除数限于本组。", ""]
    for fig in s["figures"]:
        lines += [f"![{cell(fig.get('type', 'figure'))}]({fig['png']})", "",
                  f"{cell(fig['caption'])} [图源数据]({fig['data']}) · [绘图统计]({fig['geometry']}) · [SVG]({fig['svg']})", ""]
    lines += ["## 局限与未决事项", ""]
    issues = list(dict.fromkeys(s["errors"] + s["uncertainty"] + s.get("issues", [])))
    lines += ["- " + cell(msg) for msg in issues] or ["本次检查未报告额外问题。"]
    lines += ["", "## 复核", "", "各步耗时、状态、版本与来源见 [运行记录](audit.json)。"
              "根据 [运行方案](plan.json) 使用本次保存的 scripts/ 与 snapshot/ 重跑。"]
    if (out / "checks.csv").exists():
        lines += ["[汇总复算](checks.csv)逐项核对样本数、缺失、均值、标准差、中位数、极值和行号。"]
    if (out / "pair_checks.csv").exists():
        lines += ["[相关复算](pair_checks.csv)核对配对行与可计算的相关系数。"]
    (out / "report.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
