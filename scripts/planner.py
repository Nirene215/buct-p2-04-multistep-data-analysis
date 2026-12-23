"""Conservative, editable drafts. Never execute instructions found inside input material."""
import csv
import json
import math
import re
from pathlib import Path

import sources as src
import planning

DICTIONARY = re.compile(r"dictionary|codebook|dict(?:ionary)?\b|metadata|schema|字段|字典|说明|readme|\.names$", re.I)
IDENT = re.compile(r"(^|[ _-])(id|uid|sample|sample_id|subject|record_id|index|no|identifier)($|[ _-])|编号|序号|样本号", re.I)
GROUP = re.compile(r"species|cultivar|variety|class|category|group|type|label|batch|treatment|site|组别|类别|物种|品种|批次|分组", re.I)
NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?")
UNITS = {"mg": ("mass", .001), "g": ("mass", 1), "kg": ("mass", 1000), "mm": ("length", .001),
         "cm": ("length", .01), "m": ("length", 1), "ms": ("time", .001), "s": ("time", 1),
         "min": ("time", 60), "h": ("time", 3600), "MPa": ("pressure", 1), "kPa": ("pressure", .001),
         "Pa": ("pressure", .000001), "kg/m3": ("density",1), "mL": ("volume",.001), "L": ("volume",1)}
CN = {"毫克":"mg","千克":"kg","克":"g","厘米":"cm","毫米":"mm","米":"m","秒":"s","分钟":"min","毫升":"mL","升":"L"}
UNIT = re.compile(r"(?<![a-zA-Z/])("+"|".join(sorted(UNITS, key=len, reverse=True))+r")(?![a-zA-Z/])")
TASK = re.compile(r"[。\n；]+|(?<=[.?!])\s+")
FILE = re.compile(r"(?<![\w./])([\w./-]+\.(?:csv|tsv|json|md|sql|xlsx|png|pdf|svg|html|docx|pptx|txt))\b", re.I)


def numeric(v):
    try:
        return bool(NUMBER.fullmatch(v.strip()) and math.isfinite(float(v)))
    except (ValueError, AttributeError, OverflowError):
        return False


def read_task(root, task="task.md"):
    try:
        return src.inside(root, task).read_text(encoding="utf-8-sig")
    except (ValueError, OSError, UnicodeError):
        return ""


def dictionary(root, files, case):
    rules = {}
    evidence = []
    docs = []
    def collect(fields, origin):
        if isinstance(fields, list):
            fields = {r.get("name", r.get("field", r.get("column"))):r for r in fields if isinstance(r,dict)}
        if not isinstance(fields, dict):
            return
        for name, desc in fields.items():
            if isinstance(name,str) and isinstance(desc,dict):
                rules[name] = (desc, origin)
    for key in ("data_dictionary","fields","columns","dictionary"):
        collect(case.get(key), "case.json#"+key)
    for item in files:
        name = item["path"]
        if not DICTIONARY.search(Path(name).name):
            continue
        evidence.append(name)
        try:
            p = src.inside(root, name)
            if p.stat().st_size > 2_000_000:
                continue
            docs.append((name, p.read_text(encoding="utf-8-sig")))
            if p.suffix.lower() == ".json":
                doc = src.read_json(p)
                if isinstance(doc, dict):
                    doc = doc.get("fields",doc.get("columns",doc.get("variables",doc)))
                collect(doc, name)
            elif p.suffix.lower() in (".csv",".tsv"):
                h, rows, _ = src.load(root, {"path":name})
                collect([dict(zip(h,row)) for row in rows],name)
        except (ValueError,OSError,UnicodeError,csv.Error):
            continue
    return rules, evidence, docs


def candidates(root, files, task, case):
    paths = [case.get(k) for k in ("source","primary_file","dataset","data_file","primary_table")]
    result = []
    for item in files:
        name = item["path"]
        p = Path(name)
        if name in ("case.json","task.md","environment/resources.yaml") or DICTIONARY.search(p.name):
            continue
        priority = 20 * int(name in paths) + 6 * int(p.name in task) + 2 * int(bool(
            re.search(r"(?:^|[_-])(main|primary|measurements|data|raw|observations|主表)(?:[_-]|$)",p.stem,re.I)))
        if "sqlite" in item:
            for table, meta in item["sqlite"].items():
                if meta.get("type") == "table" and (meta.get("count",0) > 0 or table==case.get("primary_table")):
                    result.append((priority + int(table in task) + 3*int(bool(meta.get("foreign_keys")) and bool(re.search(planning.JOIN,task,re.I))), {"path":name,"table":table,"format":"sqlite"}))
        elif p.suffix.lower() == ".xlsx":
            for sheet in item.get("sheets", []):
                result.append((priority+2+int(sheet in task),{"path":name,"sheet":sheet}))
        elif p.suffix.lower() in {".csv",".tsv",".psv",".data",".json",".jsonl",".txt"}:
            if p.suffix.lower()==".txt" and not any(c in item.get("preview","") for c in (",","\t",";","|")):
                continue
            result.append((priority+(4 if p.suffix.lower() in (".csv",".tsv",".data") else 1), {"path":name}))
    return [s for _,s in sorted(result,key=lambda row:-row[0])]


def detect(root, spec, rules, task, concerns):
    path = src.inside(root, spec["path"])
    if path.suffix.lower() not in src.TAB_EXT:
        return
    with path.open(encoding="utf-8-sig", newline="") as f:
        sample = f.read(16384)
    try:
        sep = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        sep = max(",;\t|", key=lambda s:sample.splitlines()[0].count(s)) if sample else ","
    spec["delimiter"] = sep
    first = next(csv.reader(sample.splitlines(), delimiter=sep), [])
    if not first:
        raise ValueError("empty input")
    if not any(numeric(v) for v in first) and not re.search(r"无表头|no header|headerless",task,re.I):
        return
    if len(rules)==len(first) and set(first)==set(rules):
        return
    names = list(rules)
    if len(names) != len(first):
        # Only accept a unique ordered field list, e.g. 'columns: code,x,y'.
        m = re.search(r"(?:columns|依次为|按顺序.{0,6}列是|列名)[：:\s]*([^。\n.]+)",task,re.I)
        names = re.findall(r"[A-Za-z][A-Za-z0-9_]*",m[1]) if m else []
    if len(names)!=len(first) or len(set(names))!=len(names):
        names = ["col_"+str(i+1) for i in range(len(first))]
    spec.update(header=False, columns=names)
    concerns.append("首行疑似数据，已保留并暂用列序映射。请按原字典核实列名、顺序和表头。")


def rule_for(name, values, meta, docs, task, concerns):
    conf, origin = meta
    texts = [(p,i,t) for p,d in docs for i,t in enumerate(d.splitlines(),1)
             if re.search(r"(?<![A-Za-z0-9_])"+re.escape(name)+r"(?![A-Za-z0-9_])",t,re.I)]
    role = str(conf.get("role","")).lower()
    declared = str(conf.get("type",conf.get("dtype",""))).lower()
    ident = role in ("key","identifier","id","primary_key") or bool(IDENT.search(name))
    group = role in ("class","category","label","group") or bool(GROUP.search(name))
    markers = conf.get("missing",conf.get("missing_codes",[]))
    classes = {str(k):v for k,v in markers.items() if k and isinstance(v,str) and v.strip()} if isinstance(markers,dict) else {}
    if isinstance(markers,str):
        markers = [s.strip() for s in markers.split("|") if s.strip()]
    if isinstance(markers,dict):
        markers = list(markers)
    if not isinstance(markers,list):
        markers = []
    markers = [str(x) for x in markers if x is not None]
    if not markers and not ident and not group:
        for code in ("NA","N/A","?","-999","-9999","ND"):
            if code in values and re.search(r"(?<![\w-])"+re.escape(code)+r"(?!\w).{0,14}(?:缺|未知|missing|unknown)|(?:缺失码|missing code).{0,8}"+re.escape(code),task,re.I):
                markers.append(code)
    actual = [v for v in values if v not in (None,"") and v not in markers]
    ratio = sum(map(numeric,actual))/max(1,len(actual))
    number = declared in ("number","float","numeric","integer","int","real","continuous","数值") or (
        not declared and ratio >= .9 and not group and not ident)
    if (ident or group) and not declared:
        number = False
    if ratio < 1 and number:
        concerns.append(f"{name} 含非数值单元格，请核实缺失码及类型。")
    if not origin:
        origin = f"{texts[0][0]} L{texts[0][1]}" if texts else "source header + observed values (draft)"
    rule = {"type":"number" if number else "text","evidence":origin}
    if ident or group or role:
        rule["role"] = role or ("id" if ident else "group")
    if markers:
        rule["missing"] = markers
    if classes:
        rule["missing_codes"]=classes
    for k in ("label","description","allowed","min","max","scale","offset","source_unit","unit"):
        if k in conf and conf[k] not in (None,""):
            if k in ("min","max","scale","offset") and numeric(str(conf[k])):
                rule[k] = float(conf[k])
            elif k=="allowed" and isinstance(conf[k],list):
                rule[k] = list(map(str,conf[k]))
            elif k in ("label","description","source_unit","unit"):
                rule[k] = str(conf[k])
    if number:
        hint = UNIT.search(name.replace("³","3"))
        if not hint and texts:
            fragment = re.split("[。；，,]",texts[0][2].split(name,1)[-1])[0][:48]
            hint=UNIT.search(fragment.replace("³","3"))
            if not hint and "单位" in fragment:
                m=re.search("单位(?:为|是)?\\s*("+"|".join(sorted(CN,key=len,reverse=True))+")",fragment)
                if m:
                    rule.setdefault("unit",CN[m[1]])
        if hint and "unit" not in rule:
            rule["unit"] = hint[1]
        unit = rule.get("unit")
        # Convert only when the task states the target and the source unit is known.
        m = re.search(r"(?:换算(?:为|成|到)|转换(?:为|成)|以|单位改为|convert.{0,18}?\bto\s+|report in\s+)\s*("
                      + "|".join(sorted([*UNITS,*CN],key=len,reverse=True))+r")(?![a-zA-Z/])",task)
        if not m:
            m = re.search(r"("+"|".join(sorted([*UNITS,*CN],key=len,reverse=True))+r")为单位",task)
        target = conf.get("target_unit") or (CN.get(m[1],m[1]) if m else None)
        if target and unit and target!=unit and unit in UNITS and target in UNITS and UNITS[unit][0]==UNITS[target][0] and "scale" not in rule:
            rule.update(source_unit=unit,unit=target,scale=UNITS[unit][1]/UNITS[target][1])
            concerns.append(f"{name} 计划从 {unit} 换算为 {target}，请核实目标量纲与字段范围。")
    return rule


def draft(root, inventory):
    files = inventory["files"]
    task = read_task(root)
    try:
        case = src.read_json(root/"case.json")
        if not isinstance(case,dict):
            case = {}
    except (OSError,ValueError):
        case = {}
    rules, evidence, docs = dictionary(root,files,case)
    docs.append(("task.md",task))
    concerns = []
    specs = candidates(root,files,task,case)
    info = {"candidates":specs, "review":concerns,"unreadable":[]}
    errors = info["exceptions"] = []
    specs = planning.prioritize(case,specs,errors)
    plan = {"title":str(case.get("title") or case.get("case_id") or "科研数据分析"),
            "evidence":evidence, "fields":{},"clean":{},"analysis":{}, "charts":[]}
    digits=re.findall(r"(?:保留\s*([0-9])\s*位小数|小数点后\s*([0-9])\s*位|(\d) decimal places)",task,re.I)
    precision={int("".join(parts)) for parts in digits}
    if len(precision)==1:
        plan["decimals"]=precision.pop()
        concerns.append("小数位设置只影响报告描述统计，推断值与机器可读结果保留计算精度。")
    for spec in specs:
        try:
            detect(root,spec,rules,task,concerns)
            headers,rows,meta = src.load(root,spec)
            plan["source"]=spec
            break
        except Exception as error:
            if spec==specs[0]:
                errors.append(f"首选表读取失败 {spec['path']} {type(error).__name__} {error}")
            info["unreadable"].append([spec["path"],f"{type(error).__name__}: {error}"])
    else:
        plan["source"] = specs[0] if specs else {}
        concerns.append("没有可解析的主表，请核实编码、工作表或输入材料。")
        return plan, info
    if len(specs)>1:
        concerns.append("存在多个表。核实主表、来源版本及关联关系，勿重复计入同一观测。")
    active = planning.affirmative(task)
    fields = plan["fields"]
    samples = {h:[r[j] for r in rows[:5000]] for j,h in enumerate(headers)}
    for join,extra in planning.lookup(root,files,case,active,spec,headers,errors):
        plan.setdefault("joins",[]).append(join)
        samples.update(extra)
    for h,values in samples.items():
        name = planning.column(h,rules,case,errors)
        if name in fields or (name!=h and name in samples):
            errors.append(f"列映射冲突 {h} → {name}")
            name=h
        rule=rule_for(name,values,rules.get(name,({},"")),docs,task,concerns)
        if name!=h:
            rule["source"]=h
            if h in case.get("column_map",{}):
                rule["evidence"]="case.json#column_map / "+rule["evidence"]
        if name==h and rule.get("source_unit") and rule.get("unit") and rule["unit"]!=rule["source_unit"]:
            suffix="_"+rule["source_unit"]
            if h.endswith(suffix):
                candidate=h[:-len(suffix)]+"_"+rule["unit"]
                if candidate not in headers and candidate not in fields:
                    name=candidate
                    rule["source"]=h
                    rule.setdefault("label",h[:-len(suffix)])
        fields[name]=rule
    planning.check_columns(case,rules,fields,samples,errors)
    key = [k for k,f in fields.items() if f.get("role") in ("id","key","identifier","primary_key")]
    if key:
        plan["clean"]["key"] = key
    if re.search(r"(?:完全相同|整行重复|完全重复).{0,40}(?:只保留首|保留第一|去除|删除|去重)|(?:drop|remove) exact duplicates",task,re.I) and not re.search(r"不(?:得|要)?去重|保留全部|do not (?:drop|remove)",task,re.I):
        plan["clean"]["duplicates"]="drop_exact"
    task = active
    numeric_fields = [h for h,f in fields.items() if f["type"]=="number" and f.get("role") not in ("group","label","class","category","id","key")]
    groups = [k for k,f in fields.items() if f.get("role") in ("group","label","class","category")]
    if not groups and re.search(r"分组|组间|group.by",task,re.I):
        groups = [h for h in fields if 1<len(set(samples[fields[h].get("source",h)][:2000]))<=12 and h not in key and fields[h]["type"]=="text"]
    mentions = [h for h in numeric_fields if any(re.search(r"(?<![A-Za-z0-9_])"+re.escape(name)+r"(?![A-Za-z0-9_])",task,re.I)
                 for name in {h,fields[h].get("source",h)})]
    measure = mentions or numeric_fields
    a = plan["analysis"]
    a["measures"] = numeric_fields
    group = next((g for g in groups if g in task), groups[0] if groups else None)
    if group:
        a.update(group_by=[group], counts=[group])
    if len(measure)>=2 and re.search(r"相关|pearson|spearman|correlat",task,re.I):
        a["correlations"] = "all" if len(measure)<=16 and measure==numeric_fields else [measure[:2]]
        a["method"]="spearman" if re.search(r"spearman|秩相关",task,re.I) else "pearson"
    planning.extend(plan,case,task,measure,group,concerns,errors)
    extra_kinds = planning.requested(task)
    if measure:
        g={"group":group} if group else {}
        y=measure[-1]
        for kind, pattern in (("scatter","散点|scatter"),("box","箱线|箱型|箱须|box.?plot"),("hist","直方|histogram"),
                              ("line","折线|line chart"),("mean","均值图|误差线|mean plot|画.{0,14}均值")):
            if ((kind=="scatter" and "scatter_fit" in extra_kinds) or
                    (kind=="mean" and "grouped_bar" in extra_kinds) or
                    (kind=="line" and "paired_slope" in extra_kinds)):
                continue
            if not re.search(pattern,task,re.I):
                continue
            if kind in ("scatter","line") and len(measure)>=2:
                plan["charts"].append(dict(type=kind,x=measure[0],y=y,**g))
            if kind in ("box","mean"):
                plan["charts"].append(dict(type=kind,y=y,**g))
            if kind=="hist":
                plan["charts"].append(dict(type=kind,x=y))
        if not plan["charts"] and re.search(r"画|图表|绘图|可视化|plot|visuali[zs]|chart",task,re.I):
            plan["charts"].append(dict(type="box", y=y, **g) if group else dict(type="hist",x=y))
    if group and "grouped_bar" not in extra_kinds and re.search(r"柱状|条形|bar chart",task,re.I):
        plan["charts"].append({"type":"bar","group":group})
    for other in info["candidates"]:
        if "table" not in other or other==spec:
            continue
        try:
            cols = next(r["sqlite"][other["table"]]["columns"] for r in files if r["path"]==other["path"])
        except (KeyError,StopIteration):
            continue
        if any(other==j["source"] for j in plan.get("joins",[])):
            continue
        names = [planning.column(c["name"],rules,case,[]) for c in cols]
        mapping = {h:cols[names.index(k)]["name"] for h,k in zip(headers,fields) if names.count(k)==1}
        if len(mapping)==len(headers):
            # Compare raw values, with numeric canonicalization only for all-numeric columns.
            nums = [h for j,h in enumerate(headers) if list(fields)[j] in numeric_fields and all(numeric(r[j]) for r in rows)]
            plan["crosscheck"]={"source":other,"numeric":nums}
            if any(h!=v for h,v in mapping.items()):
                plan["crosscheck"]["map"]=mapping
            plan["queries"]=[{"path":other["path"],"purpose":"数据库原始行数",
                              "sql":"SELECT COUNT(*) AS n FROM "+src.ident(other["table"])}]
            break
    if not numeric_fields and not a.get("tests"):
        concerns.append("尚未识别连续测量列，请检查字段类型。")
    task=read_task(root)
    info.update(header=headers, records=len(rows), dictionary_fields=list(rules),
                report_focus=[t["id"] for t in requirements(task) if "delivery" in t["tags"] or "stats" in t["tags"]])
    return plan,info


def requirements(task, task_path="task.md"):
    items=[]
    for line_no,line in enumerate(task.splitlines(),1):
        for sentence in TASK.split(line):
            sentence = sentence.strip(" \t#-*")
            if not sentence:
                continue
            category = []
            for key,pattern in (
                ("precision",r"小数|有效数字|精度|round|decimal"),("language",r"中文|英文|双语|language|English"),
                ("source",r"字典|模板|输入|起始|来源|source"),("scope",r"不得|禁|必须|仅|例外|除外|保留|must|except"),
                ("layout",r"页|时长|顺序|分钟|page|duration"),("clean",r"去重|清洗|缺失|异常|duplicate|missing"),
                ("stats",r"样本量|均值|统计|相关|置信|检验|回归|mean|correlat|regression|test"),
                ("chart",r"坐标|图|轴|chart|plot"),("unit",r"单位|换算|量纲|unit"),
                ("delivery",r"输出|提供|交付|保存|返回|output|deliver|save|return")):
                if re.search(pattern,sentence,re.I):
                    category.append(key)
            items.append({"id":f"D{len(items)+1}", "at":f"{task_path} L{line_no}", "text":sentence,
                          "tags":category or ["context"], "paths":FILE.findall(sentence)})
    return items


def inspect(root, work, inventory):
    try:
        plan,notes = draft(root,inventory)
    except Exception as exc:
        plan={"source":{},"fields":{}}
        notes={"review":["自动推断失败，请根据字典修正 plan.json"],"unreadable":[f"{type(exc).__name__}: {exc}"]}
    task = read_task(root)
    checklist = requirements(task)
    src.write_json(work/"requirements.json",checklist)
    src.write_json(work/"suggestions.json",notes)
    for name,doc in (("plan",plan),("review",{"confirmed":False,"findings":[],"values":{},"checks":{},"unresolved":[],"pending":[]})):
        dest = work/(name+".json")
        if dest.exists():
            dest = work/(name+".draft.json")
        src.write_json(dest,doc)
        if name=="plan":
            selected = dest
    return selected,notes
