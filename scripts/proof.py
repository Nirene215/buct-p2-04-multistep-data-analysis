"""Read back the result tables used for the report. No additional statistical dependencies."""
import csv
import json
import math
import re
import statistics
from sources import read_json, write_json


def validate_prose(lines):
    for line in lines:
        for pointer in re.findall(r"\{\{(/[^{}]*)\}\}",line):
            if pointer.split("/")[1] not in ("summary","statistics","quality","source","joins","queries","figures","crosscheck"):
                raise ValueError("主要发现须引用本轮结果表字段 "+pointer)
        stripped = re.sub(r"\{\{(/[^{}]*)\}\}", "", line)
        if "{{" in stripped or "}}" in stripped:
            raise ValueError("无效报告占位符，请用 {{/summary/0/mean}} 等标量路径")
        stripped = re.sub(r"(?<![A-Za-z0-9_])[SCRMTQJFD]\d+(?![A-Za-z0-9_])", "", stripped)
        if re.search(r"(?<![A-Za-z_])\d",stripped):
            raise ValueError("报告中的测量数值请使用结果标量路径回填，编号可直接引用")


def rows(path):
    with path.open(encoding="utf8",newline="") as f:
        return list(csv.DictReader(f))


def models(out,state):
    data = state["statistics"]
    if not (data.get("regressions") or data.get("tests")):
        return []
    table = {int(row["_row"]):row for row in rows(out/"clean.csv")}
    lineage = read_json(out/"lineage.json")
    checks=[]
    for item in data["regressions"]+data["tests"]:
        if item.get("status") not in ("ok","partial"):
            continue
        rid = item["id"]
        used = [table[i] for i in lineage[rid]["used"]]
        def compare(name,value):
            expected=item[name]
            ok = value==expected or (type(value) in (float,int) and type(expected) in (float,int)
                                     and math.isclose(value,expected,rel_tol=1e-8,abs_tol=1e-10))
            checks.append(dict(id=rid,key=name,computed=value,reported=expected,passed=ok))
        if rid.startswith("M"):
            if len(item["x"])==1:
                x = [float(row[item["x"][0]]) for row in used]
                y = [float(row[item["y"]]) for row in used]
                u,v = statistics.mean(x),statistics.mean(y)
                sxy = math.fsum((a-u)*(b-v) for a,b in zip(x,y))
                sxx = math.fsum((a-u)**2 for a in x)
                syy = math.fsum((b-v)**2 for b in y)
                compare("slope",sxy/sxx)
                compare("r2",(sxy/sxx)*(sxy/syy))
            continue
        group,field=item["group"],item["field"]
        def matches(value,level):
            return float(value)==level if type(level) in (int,float) else value==level
        if "observed" in item:
            cells = [[sum(matches(row[group],g) and matches(row[field],c) for row in used)
                      for c in item["categories"]] for g in item["levels"]]
            compare("observed",cells)
            if "risk_difference" in item:
                (a,b),(c,d)=cells
                p,q=a/(a+b),c/(c+d)
                compare("risk_difference",p-q)
                compare("risk_ratio",p/q if q else None)
                compare("odds_ratio",a*d/(b*c) if b*c else None)
        elif "mean_difference" in item:
            if item["method"] in ("paired_t","wilcoxon"):
                diff=statistics.mean(float(row[field])-float(row[group]) for row in used)
            else:
                m1,m2=[statistics.mean(float(row[field]) for row in used if matches(row[group],g))
                       for g in item["levels"]]
                diff=m1-m2
            compare("mean_difference",diff)
    return checks


def audit(out,state,review):
    verified=[]
    numbers={}
    def trace(label,x):
        if isinstance(x,dict):
            for k,v in x.items():
                trace(label+"/"+str(k).replace("~","~0").replace("/","~1"),v)
        elif isinstance(x,list):
            for i,v in enumerate(x):
                trace(label+"/"+str(i),v)
        elif type(x) in (int,float):
            numbers[label]=x
    def match(label,actual,expected):
        # JSON arrays on disk also represent tuples in the in-memory result.
        if actual!=json.loads(json.dumps(expected,allow_nan=False)):
            raise ValueError("结果表与报告数据不一致 "+label)
        verified.append(label)
        trace(label,actual)
    if state.get("source"):
        match("raw.csv#rows",len(rows(out/"raw.csv")),state["source"]["rows"])
    for key in ("quality","queries","requirements","chart_reasons"):
        if state.get(key):
            actual=read_json(out/(key+".json"))
            if key=="quality":
                actual={k:actual[k] for k in state[key]}
            match(key+".json#",actual,state[key])
    if state.get("joins"):
        joins=read_json(out/"joins.json")
        brief=[{k:j[k] for k in state["joins"][0]} for j in joins]
        match("joins.json#",brief,state["joins"])
    if state.get("crosscheck"):
        cross=read_json(out/"crosscheck.json")
        cross["difference_count"]=len(cross.pop("differences"))
        match("crosscheck.json#",cross,state["crosscheck"])
    if state.get("statistics"):
        stats=read_json(out/"statistics.json")
        match("statistics.json#/results",stats["results"],state["statistics"])
        match("statistics.json#/summary",stats["summary"],state["summary"])
        flat=rows(out/"summary.csv")
        if len(flat)!=len(state["summary"]):
            raise ValueError("summary.csv 行数不符")
        for row,item in zip(flat,state["summary"]):
            for k,v in item.items():
                if k=="group":
                    if json.loads(row[k])==v:
                        continue
                elif row[k]==("" if v is None else str(v)):
                    continue
                raise ValueError(f"summary.csv {item['id']} {k} 不符")
        verified.append("summary.csv")
    if state.get("figures"):
        checks=read_json(out/"figure_checks.json")
        if len(checks)!=len(state["figures"]) or not all(c["pass"] for c in checks):
            raise ValueError("图源数据复核失败")
        for i,(c,f) in enumerate(zip(checks,state["figures"])):
            match(f"figure_checks.json#/{i}/n",c["n"],f["n"])
            match(f"audit.json#/figures/{i}/excluded",state["quality"]["rows_out"]-c["n"],f["excluded"])
    computed=models(out,state)
    bindings = [m for line in review.get("findings",[]) for m in re.findall(r"\{\{(/[^{}]*)\}\}",line)]
    from contract import pointer
    bound={p:pointer(state,p) for p in bindings}
    ok=all(c["passed"] for c in computed)
    write_json(out/"report_checks.json",dict(passed=ok,verified=verified,numeric_sources=numbers,
               finding_pointers=bindings,finding_values=bound,recalculated=computed))
    if not ok:
        raise ValueError("模型复算不一致 "+str([c["id"] for c in computed if not c["passed"]]))
