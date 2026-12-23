"""Trace explicit task requirements, numbers and review evidence independently of the output schema."""
import csv
import math
import re
import sqlite3
from contextlib import closing

import planner
import planning
from sources import read_json, write_json


def findings(state):
    lines=[]
    q=state.get("quality")
    if q:
        lines.append(f"主表 {q['rows_in']} 条，保留 {q['rows_out']} 条，剔除 {q['dropped']} 条（quality.json）。")
    for s in [s for s in state["summary"] if not s["group"] and s["n"]][:5]:
        value=format(s["mean"], "."+str(state["decimals"])+"f" if "decimals" in state else ".6g")
        lines.append(f"{s['id']} · {s['field']} 的均值为 {value} {s['unit']}，"
                     f"有效 n={s['n']}，缺失 {s['missing']}。")
    for r in state["statistics"].get("correlations",[])[:5]:
        if r.get("r") is not None:
            lines.append(f"{r['id']} · {r['x']} 与 {r['y']} 的 {r['method']} 相关系数为 {r['r']:.6g}"
                         f"（完整观测对 {r['n']}，排除 {r['excluded']}）。")
    for r in state["statistics"].get("tests",[])[:6]:
        if r.get("p_holm") is not None:
            label=r.get("effect_name","effect")
            effect=format(r["effect"],".6g") if r.get("effect") is not None else "未能有限估计"
            design=(f"{r['field']} − {r['group']}，完整配对 n={r['n']}" if r["method"] in ("paired_t","wilcoxon")
                    else f"{r['field']} 按 {r['group']} 分组")
            lines.append(f"{r['id']} · {design}，{r['method']} 检验，"
                         f"{label}={effect}，p={r['p']:.6g}，Holm 校正后 p={r['p_holm']:.6g}。")
    for r in state["statistics"].get("regressions",[])[:3]:
        if r.get("r2") is not None:
            lines.append(f"{r['id']} · {r['y']} 的样本内线性拟合 R²={r['r2']:.6g}，n={r['n']}。")
    return lines


def check_sql(out, state):
    """Independent aggregation with SQLite over the exported numeric values."""
    with (out/"clean.csv").open(encoding="utf-8",newline="") as fp:
        rows = list(csv.DictReader(fp))
    tests=[]
    with closing(sqlite3.connect(":memory:")) as con:
        con.execute("CREATE TABLE obs(rid INTEGER PRIMARY KEY,v REAL)")
        for item in state["summary"]:
            if item["group"]:
                continue
            k=item["field"]
            con.execute("DELETE FROM obs")
            con.executemany("INSERT INTO obs VALUES (?,?)",((int(r["_row"]),float(r[k]) if r[k]!="" else None) for r in rows))
            sql="SELECT COUNT(v),COUNT(*)-COUNT(v),AVG(v),MIN(v),MAX(v) FROM obs"
            result=con.execute(sql).fetchone()
            expected=[item[i] for i in ("n","missing","mean","min","max")]
            equal=all(x==y or (x is not None and y is not None and math.isclose(x,y,rel_tol=1e-9,abs_tol=1e-12))
                      for x,y in zip(result,expected))
            tests.append({"id":item["id"],"field":k,"sql":sql,"actual":result,"pass":equal})
    lineage=read_json(out/"lineage.json")
    seen=set(int(r["_row"]) for r in rows)
    for kind,items in state["statistics"].items():
        for item in items:
            t=lineage[item["id"]]
            used=set(t["used"])
            excluded=set(t["excluded"])
            ok=(len(used)==len(t["used"])==item["n"] and not used & excluded and used<=seen)
            if kind!="counts":
                ok=ok and used|excluded==seen and len(excluded)==item["excluded"]
            tests.append({"id":item["id"],"check":"row membership and denominator","pass":ok})
    write_json(out/"sql_checks.json",tests)
    bad=[t["id"] for t in tests if not t["pass"]]
    if bad:
        raise ValueError("independent aggregate or membership mismatch "+str(bad))
    return len(tests)


def check_figures(out, state):
    """Read back the actual CSV and make sure it refers to these input rows and units."""
    checks=[]
    with (out/"clean.csv").open(encoding="utf-8",newline="") as f:
        table={int(r["_row"]):r for r in csv.DictReader(f)}
    for fig in state["figures"]:
        geom=read_json(out/fig["geometry"])
        with (out/fig["data"]).open(encoding="utf-8",newline="") as f:
            source=list(csv.DictReader(f))
        chosen=[r for r in source if r["included"]=="1"]
        spec=geom["spec"]
        same=[int(r["_row"]) for r in source]==list(table)
        for r in source:
            raw=table[int(r["_row"])]
            columns=geom.get("source_columns") or {k:spec[k] for k in ("x","y","group") if k in spec and k in r}
            if any(col not in r or field not in raw or raw[field]!=r[col] for col,field in columns.items()):
                same=False
        ok=same and len(chosen)==fig["n"] and len(source)-len(chosen)==fig["excluded"]
        checks.append({"data":fig["data"],"n":len(chosen),"same_records_and_values":same,"pass":ok})
    write_json(out/"figure_checks.json",checks)
    return [c["data"]+" 图源与分析表不一致" for c in checks if not c["pass"]]


REASONS={
    "box":"比较组内分布、中位数与离群点，避免只看均值。",
    "bar":"展示类别计数，柱高对应清洗后的记录数。",
    "hist":"展示连续变量分布、偏态与可能的多峰。",
    "line":"沿横轴查看观测的变化，连线只指示顺序。",
    "scatter":"查看两个变量的观测对、趋势及偏离。",
    "mean":"比较均值与误差线，按图注区分误差定义。",
    "grouped_bar":"比较分组均值及区间，叠加个体观测以显示组内离散程度。",
    "heatmap":"比较多个变量两两关联的方向与强度，每格采用该对的有效样本。",
    "paired_slope":"用连线保留同一观测单位前后变化的方向与幅度。",
    "scatter_fit":"用原始点检查线性趋势和偏离，拟合带对应均值响应。",
    "forest":"使二分类效应及其区间可与无效应参考线直接比较。"
}


def reasons(figures):
    return [dict(id=f"F{i}",type=f["type"],reason=REASONS[f["type"]],geometry=f["geometry"])
            for i,f in enumerate(figures,1)]


PENDING = re.compile(r"待核|待审|待确认|未复核|未确认|未解决|暂缺|\b(?:pending|unresolved|todo|tbd|open|unverified)\b",re.I)


def review_note(value):
    if isinstance(value,dict):
        if value.get("status") not in ("reviewed","verified","resolved","confirmed","done","pass","ok"):
            return "", "待核对或未认可的复核状态"
        value=value.get("evidence",value.get("note"))
    if not isinstance(value,str) or not value.strip() or value.strip().lower() in ("ok","yes","true","pass","-","通过"):
        return "", "缺少具体复核说明"
    return (value,"仍有待核事项") if PENDING.search(value) else (value,"")


def evaluate(state, out, review, required=()):
    """Do not treat semantic instructions as met based only on a keyword."""
    plan=read_json(out/"plan.json") if (out/"plan.json").is_file() else {}
    task_name=plan.get("task","task.md")
    task=planner.read_task(out/"snapshot",task_name)
    items=planner.requirements(task,task_name)
    unresolved=[] if task.strip() else ["缺少可读任务说明或任务为空。"]
    confirmed=review.get("confirmed") is True
    checks=review.get("checks",{})
    if not isinstance(checks,dict):
        raise ValueError("review.checks needs {requirement_id: evidence}")
    pending=review.get("pending",[])
    if isinstance(pending,dict):
        pending=[f"{k} {v}" for k,v in pending.items() if v is not False and v is not None]
    elif not isinstance(pending,list):
        pending=[pending] if pending not in (False,None,"") else []
    unresolved.extend("待核事项 "+str(p) for p in pending)
    unresolved.extend("未解决 "+str(p) for p in review.get("unresolved",[]))
    known={item["id"] for item in items}
    unresolved.extend("未知任务编号 "+k for k in checks.keys()-known)
    charts={f["type"] for f in state["figures"]}
    outputs=[r for name in ("tests","correlations","regressions") for r in state["statistics"].get(name,[]) if r.get("status")=="ok"]
    methods={r["method"] for r in outputs}
    methods.update(extra["method"] for r in outputs for extra in r.get("sensitivity",[]) if extra.get("p") is not None)
    estimates=outputs+[b for r in outputs for b in r.get("coefficient_table",[])]
    actions={"scatter":"散点图|scatter plot","box":"箱线图|boxplot","hist":"直方图|histogram",
             "line":"折线图|line chart","bar":"柱状图|bar chart"}
    for it in items:
        text=planning.affirmative(it["text"])
        evidence=[]
        blocked=[]
        override=checks.get(it["id"])
        if it["id"] in checks:
            override,issue=review_note(override)
            if issue:
                blocked.append(issue)
        if any(it["id"]==str(p).split(" ")[0] or (isinstance(p,dict) and p.get("id")==it["id"]) for p in pending):
            blocked.append("仍列于 review.pending")
        if "clean" in it["tags"] and state["quality"]:
            evidence+=["quality.json","changes.csv"]
        if "stats" in it["tags"] and (out/"statistics.json").exists():
            evidence+=["statistics.json","lineage.json"]
        if "chart" in it["tags"]:
            evidence.extend(f["data"] for f in state["figures"])
        if "unit" in it["tags"] and (out/"mapping.csv").exists():
            evidence+=["mapping.csv"]
        if text.strip("。 "):
            special=planning.requested(text)
            for k in sorted(special-charts):
                blocked.append("未定位图型 "+k)
            for k,p in actions.items():
                if {"scatter":"scatter_fit","line":"paired_slope","bar":"grouped_bar"}.get(k) in special:
                    continue
                if re.search(p,text,re.I) and k not in charts:
                    blocked.append("未定位图型 "+k)
            for k,p in (("pearson","pearson(?!.*卡方|.*chi.square)"),("spearman","spearman|秩相关"),("paired_t",r"配对\s*t|paired[ _-]?t\b"),("wilcoxon","Wilcoxon|符号秩"),("anova","ANOVA"),("kruskal","Kruskal.Wallis"),("mannwhitney","Mann.Whitney"),
                        ("chi2","卡方检验|chi.squared? test"),("fisher","Fisher.exact|Fisher.{0,4}精确"),
                        ("student","Student.{0,3}t[ -]?(?:test|检验)"),("welch","Welch.{0,3}t[ -]?(?:test|检验)")):
                if re.search(p,text,re.I) and k not in methods:
                    blocked.append("未定位指定方法 "+k)
            for key,pattern in (("p_bh",r"\bBH\b|BH校正|Benjamini.Hochberg"),("p_holm","Holm"),
                                ("permutation","置换检验|permutation test"),("sensitivity","敏感性分析|sensitivity analysis")):
                if re.search(pattern,text,re.I) and not any(r.get(key) is not None for r in estimates):
                    blocked.append("缺少分析结果 "+key)
            if re.search("相关.{0,8}(?:置信区间|区间估计|CI)",text,re.I) and not any(
                    r.get("ci") for r in state["statistics"].get("correlations",[])):
                blocked.append("缺少相关系数区间")
            if re.search("回归.{0,8}(?:置信区间|系数区间|CI)",text,re.I) and not any(
                    r.get("coefficient_table") for r in state["statistics"].get("regressions",[])):
                blocked.append("缺少回归系数区间")
            if re.search("交叉核对|核对数据库行数|核对数据库副本|cross.check.{0,20}(?:sqlite|mirror)",text,re.I) and not (
                    state.get("crosscheck") or any(r["status"]=="ok" for r in state.get("queries",[]))):
                blocked.append("未定位数据库对照或查询")
            if re.search(planning.JOIN,text,re.I) and not state.get("joins") and not re.search(
                    r"\bJOIN\b",state.get("source",{}).get("sql",""),re.I):
                blocked.append("未定位关联证据")
            for k,p in (("correlations","spearman|相关系数"),("regressions","线性回归|linear regression"),
                        ("tests","t[ -]?检验|ANOVA|Kruskal.Wallis|卡方检验|fisher.exact|Mann.Whitney")):
                if re.search(p,text,re.I) and not state["statistics"].get(k):
                    blocked.append("未定位计算 "+k)
            if re.search(r"风险差|风险比|优势比|odds ratio|risk ratio|risk difference",text,re.I) and not any(
                    "risk_difference" in r for r in state["statistics"].get("tests",[])):
                blocked.append("未定位有明确事件方向的二分类结果")
            if "delivery" in it["tags"]:
                for path in it["paths"]:
                    if (path=="result.json" or any(s["path"]==path for s in state["sources"]) or
                            path in required or path in review.get("files",{})):
                        continue
                    if not any((r/path).resolve().is_relative_to(r.resolve()) and (r/path).is_file()
                               and (r/path).stat().st_size>0 for r in (out,out.parent)):
                        blocked.append(f"任务指定文件未定位 {path}")
        if not confirmed:
            blocked.append("待核对原任务")
        it.update(status="open" if blocked else "reviewed", evidence=evidence, note=override or "", issues=blocked)
        if blocked:
            unresolved.append(it["id"]+" "+" / ".join(blocked))
    write_json(out/"requirements.json",items)
    state["requirements"]=items
    state["exceptions"]=list(dict.fromkeys(unresolved + state.get("errors",[])))
    return items


TEMPLATE = '''"""Case-specific extension. Replace the compute function with the actual requested calculation."""
import csv
import json
from pathlib import Path

def compute(records):
    raise NotImplementedError("Implement the requested method and evidence mapping first.")

if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    with (here.parent / "clean.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    result = compute(rows)
    if not {"value", "used", "method", "uncertainty"}.issubset(result):
        raise ValueError("missing calculation metadata")
    if not set(result["used"]) <= {int(r["_row"]) for r in rows}:
        raise ValueError("unknown record")
    (here / "analysis.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
'''
