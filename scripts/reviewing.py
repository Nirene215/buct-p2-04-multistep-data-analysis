"""Trace explicit task requirements, numbers and review evidence independently of the output schema."""
import csv
import math
import re
import sqlite3
from contextlib import closing

import planner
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
            lines.append(f"{r['id']} · {r['field']} 按 {r['group']} 分组，{r['method']} 检验，"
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
            for role in ("x","y","group"):
                if role in spec and role in r and raw[spec[role]]!=r[role]:
                    same=False
        ok=same and len(chosen)==fig["n"] and len(source)-len(chosen)==fig["excluded"]
        checks.append({"data":fig["data"],"n":len(chosen),"same_records_and_values":same,"pass":ok})
    write_json(out/"figure_checks.json",checks)
    return [c["data"]+" 图源与分析表不一致" for c in checks if not c["pass"]]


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
    known={item["id"] for item in items}
    unresolved.extend("未知任务编号 "+k for k in checks.keys()-known)
    charts={f["type"] for f in state["figures"]}
    methods={r["method"] for r in state["statistics"].get("tests",[]) if r.get("status")=="ok"}
    actions={"scatter":"散点图|scatter plot","box":"箱线图|boxplot","hist":"直方图|histogram",
             "line":"折线图|line chart","bar":"柱状图|bar chart"}
    for it in items:
        text=it["text"]
        evidence=[]
        blocked=[]
        override=checks.get(it["id"])
        if override is not None and (not isinstance(override,str) or not override.strip()):
            blocked.append("缺少具体复核说明")
        if "clean" in it["tags"] and state["quality"]:
            evidence+=["quality.json","changes.csv"]
        if "stats" in it["tags"] and (out/"statistics.json").exists():
            evidence+=["statistics.json","lineage.json"]
        if "chart" in it["tags"]:
            evidence.extend(f["data"] for f in state["figures"])
        if "unit" in it["tags"] and (out/"mapping.csv").exists():
            evidence+=["mapping.csv"]
        if not override and not re.search(r"不(?:得|要|作|用|做)|无需|禁止|do not|not required|可选",text,re.I):
            for k,p in actions.items():
                if re.search(p,text,re.I) and k not in charts:
                    blocked.append("未定位图型 "+k)
            if re.search(r"均值柱|均值条|mean bar",text,re.I):
                blocked.append("内置频数图不可替代均值柱图，请补充绘图与核对依据")
            for k,p in (("anova","ANOVA"),("kruskal","Kruskal.Wallis"),("mannwhitney","Mann.Whitney"),
                        ("chi2","卡方检验|chi.squared? test"),("fisher","Fisher.exact|Fisher.{0,4}精确"),
                        ("student","Student.{0,3}t[ -]?(?:test|检验)"),("welch","Welch.{0,3}t[ -]?(?:test|检验)")):
                if re.search(p,text,re.I) and k not in methods:
                    blocked.append("未定位指定方法 "+k)
            if re.search("合并两表|关联两表|多表关联|left join|inner join",text,re.I) and not state.get("joins") and not re.search(
                    r"\bJOIN\b",state.get("source",{}).get("sql",""),re.I):
                blocked.append("未定位关联证据")
            for k,p in (("correlations","pearson|spearman|相关系数"),("regressions","线性回归|linear regression"),
                        ("tests","t[ -]?检验|ANOVA|Kruskal.Wallis|卡方检验|fisher.exact|Mann.Whitney")):
                if re.search(p,text,re.I) and not state["statistics"].get(k):
                    blocked.append("未定位计算 "+k)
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
    state["exceptions"]=unresolved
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
