"""Data-only hints for the editable draft. Never accept SQL or executable code from case metadata."""
import itertools
import re
from pathlib import Path
import sources as src

EXTRA = {
    "grouped_bar": r"分组柱|分组条形|均值柱|均值条|grouped[ _-]?bar|mean bar",
    "paired_slope": r"配对(?:斜率|坡度|连线|折线)|paired[ _-]?(?:slope|line)|slope ?graph",
    "scatter_fit": r"散点.{0,14}(?:回归线|拟合)|回归拟合图|scatter[ _+/-]*(?:with )?(?:fit|regression)|regression plot",
    "heatmap": r"相关.{0,6}热[力]?图|heat[ _-]?map",
    "forest": r"森林图|forest[ _-]?plot",
}
JOIN = r"合并两表|关联两表|多表关联|关联查询|联结|连接两表|\b(?:left |inner )?join\b"
NEG = r"不(?:得|要|作|用|做)|无需|禁止|do not|not required|可选"


def affirmative(task):
    return "。".join(part for part in re.split(r"[。\n；;，,]|(?<=[.?!])\s+",task)
                    if not re.search(NEG+r"|不要求|不需要|不进行|不计算|不绘制|不画|禁止|\b(?:optional|omit|skip)\b",part,re.I))


def basis_ok(value):
    return isinstance(value,str) and bool(value.strip()) and not re.search(
        r"pending|unknown|unverified|not verified|待确认|未确认|待核|未知|待定|未核实|^(?:n/?a|tbd|todo|true|false|ok|yes|-)$",value.strip(),re.I)


def requested(text):
    return {k for k,p in EXTRA.items() if re.search(p,text,re.I)}


def prioritize(case, specs, errors):
    source = case.get("source")
    hint = source if isinstance(source,dict) else {}
    path = case.get("primary_file") or case.get("data_file") or hint.get("path")
    if isinstance(source,str) and Path(source).suffix.lower() in (src.TAB_EXT | src.DB_EXT | {".xlsx",".json",".jsonl"}):
        path = path or source
    table = hint.get("table") or case.get("primary_table")
    if table and any(s["path"]==table for s in specs):
        path,table = table,None
    sheet = hint.get("sheet") or case.get("primary_sheet")
    if not path and not table and not sheet:
        return specs
    matches = [s for s in specs if (not path or s["path"]==path) and (not table or s.get("table")==table)
               and (not sheet or s.get("sheet")==sheet)]
    if not matches:
        errors.append(f"指定主表不存在或不可读 {path or ''} {table or ''}")
    return matches


def column(raw, rules, case, errors):
    """column_map runs from actual header to canonical field. Do not merge ambiguous aliases."""
    names = set()
    for name,(meta,_) in rules.items():
        aliases = meta.get("aliases",[])
        if isinstance(aliases,str):
            aliases = [aliases]
        if raw in (name,meta.get("source")) or (isinstance(aliases,list) and raw in aliases):
            names.add(name)
    explicit = case.get("column_map",{}).get(raw)
    if explicit:
        if not isinstance(explicit,str):
            errors.append(f"列映射类型错误 {raw}")
            return raw
        names.add(explicit)
    if len(names)>1:
        errors.append(f"列映射不唯一 {raw} → {sorted(names)}")
        return raw
    return next(iter(names),raw)


def check_columns(case, rules, fields, headers, errors):
    expected = set(case.get("required_columns",[]))
    expected.update(k for k,(conf,_) in rules.items() if conf.get("required") is True)
    expected.update(case.get("column_map",{}).values())
    design = case.get("design",{})
    if isinstance(design,dict):
        expected.update(design[k] for k in ("group","predictor","response","outcome","subject","before","after","hue")
                        if isinstance(design.get(k),str))
    for k in sorted(expected - set(fields) - set(headers)):
        errors.append(f"缺少指定列 {k}")


def lookup(root, files, case, task, spec, headers, errors):
    """Plan left lookups only from declared keys. Recheck cardinality during execution."""
    links = case.get("relationships",[])
    if not isinstance(links,list):
        errors.append("relationships 需要对象数组")
        return []
    if not links and "table" in spec and re.search(JOIN,task,re.I) and not re.search(r"禁止关联|不要关联|do not join",task,re.I):
        db = next(i["sqlite"] for i in files if i["path"]==spec["path"])
        fk = db[spec["table"]]["foreign_keys"]
        ids = sorted({r["id"] for r in fk})
        for i in ids:
            rel = sorted((r for r in fk if r["id"]==i),key=lambda r:r["seq"])
            target = rel[0]["table"]
            if len(ids)>1 and target not in task:
                continue
            pk = sorted((c["pk"],c["name"]) for c in db[target]["columns"] if c["pk"])
            on = {r["source"]: r["target"] or pk[r["seq"]][1] for r in rel}
            links.append({"table":target,"on":on,"how":"inner" if re.search(r"inner join|内连接",task,re.I) else "left"})
        if len({l["table"] for l in links})!=len(links):
            errors.append("同一目标表存在多条外键，请明确选择关联键")
            return []
    joined = []
    taken = set(headers)
    for link in links:
        try:
            right = {"path":link.get("path",spec["path"])}
            if link.get("table"):
                right.update(format="sqlite",table=link["table"])
            if link.get("sheet"):
                right["sheet"]=link["sheet"]
            cols,data,_ = src.load(root,right)
            on = link["on"]
            if isinstance(on,str):
                on = {on:on}
            if not isinstance(on,dict) or not on or set(on)-taken or set(on.values())-set(cols):
                raise ValueError(f"关联键不存在 {on}")
            select = link.get("select",{k:k for k in cols if k not in on.values()})
            if isinstance(select,list):
                select = {k:k for k in select}
            if not isinstance(select,dict) or set(select)-set(cols) or taken.intersection(select.values()):
                raise ValueError("请用 select 指定唯一的右表列名")
            taken.update(select.values())
            rule = dict(source=right,on=on,select=select,how=link.get("how","left"),
                        required=link.get("required",False), validate="many_to_one",
                        evidence="case.json relationships" if case.get("relationships") else "SQLite foreign key")
            values = {name:[r[cols.index(k)] for r in data[:5000]] for k,name in select.items()}
            joined.append((rule,values))
        except Exception as exc:
            errors.append(f"关联表不可用 {type(exc).__name__} {exc}")
    return joined


def extend(plan,case,task,measure,group,concerns,errors):
    """Select only requested methods. An explicit design statement is needed for inference."""
    a = plan["analysis"]
    fields = plan["fields"]
    d = case.get("design",{})
    if not isinstance(d,dict):
        d = {}
    has = lambda pattern: bool(re.search(pattern,task,re.I))
    kinds = requested(task)
    group = d.get("group",group)
    if group not in fields:
        group = None
    if group:
        a.update(group_by=[group],counts=[group])
    basis = d.get("assumptions","")
    if not basis_ok(basis):
        basis = ""
    x = d.get("predictor",measure[0] if len(measure)>1 else None)
    y = d.get("response",measure[-1] if measure else None)
    numbers = a["measures"]
    if y not in numbers:
        y = None
    if x not in numbers:
        x = None
    before,after = d.get("before",x),d.get("after",y)
    def graph(kind,**args):
        plan["charts"].append(dict(type=kind,**args))
    if "heatmap" in kinds and 2<=len(measure)<=16:
        a.update(correlations=[list(p) for p in itertools.combinations(measure,2)],
                 method="spearman" if has("spearman|秩相关") else "pearson")
        graph("heatmap",fields=measure)
    if a.get("correlations"):
        evidence=d.get("correlation_assumptions",basis)
        if basis_ok(evidence):
            a["correlation_assumptions"]=evidence
        elif evidence:
            errors.append("相关推断依据待核实")
    fit = "scatter_fit" in kinds or has(r"线性回归|一元回归|\b(?:linear regression|OLS)\b")
    if fit and x and y and x!=y:
        reg = {"x":[x],"y":y}
        evidence=d.get("regression_assumptions",basis)
        if basis_ok(evidence):
            reg["assumptions"]=evidence
        elif evidence:
            errors.append("回归推断依据待核实")
        a["regressions"]=[reg]
        if "scatter_fit" in kinds:
            graph("scatter_fit",x=x,y=y)
    if "grouped_bar" in kinds and group and y:
        hue = d.get("hue")
        aux = {}
        if hue in fields and hue!=group:
            a["group_by"].append(hue)
            aux["hue"]=hue
        graph("grouped_bar",group=group,y=y,**aux)
    subject = {"subject":d["subject"]} if d.get("subject") in fields else {}
    if "paired_slope" in kinds and before in numbers and after in numbers:
        graph("paired_slope",x=before,y=after,**subject)
    if "forest" in kinds:
        want_rd = has(r"风险差森林|\bRD\b|risk difference")
        if not want_rd or re.search(r"\bOR\b|优势比|odds ratio",task):
            graph("forest",effect="or")
        if want_rd:
            graph("forest",effect="rd")
    methods = [
        ("paired_t",r"配对\s*t|paired[ _-]?t\b"),("wilcoxon",r"wilcoxon|符号秩"),
        ("fisher",r"fisher[ ’'s.-]*(?:exact|精确)|费[舍雪]尔精确"),
        ("chi2",r"卡方|chi[ -]?square|\bchi2\b"),("mannwhitney",r"mann[ -]?whitney|秩和检验"),
        ("anova","anova|单因素方差分析"),("kruskal",r"kruskal"),("student",r"student.{0,4}t\b|等方差\s*t"),
        ("welch",r"welch")]
    method = next((name for name,pattern in methods if has(pattern)),None)
    if not method and has(r"独立.{0,5}t\s*检验|independent.{0,10}t[ -]?test"):
        method="welch"
    if not method and ("forest" in kinds or has(r"风险比|优势比|风险差|\bodds ratio\b")):
        method="fisher"
    for k in ("sensitivity","permutation"):
        if d.get(k) is True:
            a[k]=True
    if not method:
        return
    if not basis:
        concerns.append("推断缺少设计依据，请核实独立性、样本单位、模型和比较方向后填写 plan。")
        errors.append("未指定有效的 design.assumptions，未自动执行 "+method)
        return
    test = dict(method=method,assumptions=basis)
    if d.get("family"):
        test["family"]=d["family"]
    if method in ("paired_t","wilcoxon"):
        if before not in numbers or after not in numbers:
            errors.append("配对变量不足，请指定 before/after")
            return
        test.update(group=before,field=after,**subject)
    else:
        categorical = method in ("fisher","chi2")
        outcome = d.get("outcome") if categorical else y
        if categorical and not outcome:
            targets = [k for k,f in fields.items() if k!=group and f.get("role") in ("outcome","binary","event")]
            if len(targets)==1:
                outcome=targets[0]
        if not group or outcome not in fields or outcome==group:
            errors.append("待指定可用的组别与结局列 "+method)
            return
        test.update(group=group,field=outcome)
        for key,name in (("levels",group),("categories",outcome)):
            if key=="categories" and not categorical:
                continue
            if d.get(key):
                cast = float if fields[name]["type"]=="number" else str
                test[key]=[cast(v) for v in d[key]]
        if categorical:
            if "categories" not in test or "levels" not in test:
                errors.append("分类比较需要明确 design.levels 与 design.categories 的顺序和事件方向")
                return
            a["counts"].append(outcome)
    a["tests"]=[test]
