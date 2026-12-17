"""Typed, declarative transformations. No evaluation of user code or implicit imputations."""
import math
import operator
import statistics
from collections import defaultdict
from functools import lru_cache

SCALES = [
    {"kg":1, "g":1e-3, "mg":1e-6, "µg":1e-9, "ug":1e-9},
    {"m":1, "cm":.01, "mm":.001, "µm":1e-6, "nm":1e-9},
    {"L":1, "mL":.001, "µL":1e-6, "uL":1e-6},
    {"s":1, "ms":.001, "min":60, "h":3600, "d":86400},
    {"Pa":1, "kPa":1e3, "MPa":1e6, "GPa":1e9},
    {"kg/m³":1, "g/L":1, "mg/L":.001, "mg/mL":1, "g/mL":1e3},
    {"mol/L":1, "mmol/L":.001, "µmol/L":1e-6},
    {"fraction":1, "%":.01}
]


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def finite(x):
    return type(x) in (int, float) and math.isfinite(x)


@lru_cache(maxsize=128)
def convert(source, target):
    check(isinstance(source,str) and source and isinstance(target,str) and target, "missing source or target unit")
    source, target = [x.strip().replace("μ","µ").replace("m^3","m³").replace("m3","m³")
                      for x in (source,target)]
    if source == target:
        return 1, 0
    if {source,target} == {"°C","K"}:
        return 1, 273.15 if source == "°C" else -273.15
    for units in SCALES:
        if source in units and target in units:
            return float(format(units[source] / units[target], ".15g")), 0
    raise ValueError(f"unsupported units {source!r} to {target!r}")


OPS = {
    "ratio": (2,operator.truediv), "difference":(2,operator.sub), "product":(2,operator.mul),
    "sum":(2,operator.add), "mean":(2,lambda a,b: statistics.mean([a,b])),
    "percent_change":(2,lambda new,old:100*(new-old)/old),
    "sqrt":(1,math.sqrt), "log":(1,math.log), "log10":(1,math.log10), "abs":(1,abs)
}


def order_derived(fields, base):
    result = {}
    pending = fields.copy()
    numeric = {name for name,r in base.items() if r["type"] == "number"}
    for name, r in fields.items():
        d = r["derive"]
        check(isinstance(d,dict) and set(d) == {"op","args"} and d["op"] in OPS and
              isinstance(d["args"],list) and len(d["args"]) == OPS[d["op"]][0],
              f"{name}: incorrect derive operation or arity")
        check(all(finite(a) or isinstance(a,str) and a in numeric | fields.keys() for a in d["args"]),
              f"{name}: derive needs numeric fields or finite constants")
    while pending:
        old_count = len(pending)
        for name,r in list(pending.items()):
            if all(a not in pending for a in r["derive"]["args"]):
                result[name] = pending.pop(name)
        if len(pending) == old_count:
            raise ValueError(f"derived field cycle {sorted(pending)}")
    return result


def derive(name, d, records, log, warnings):
    fn = OPS[d["op"]][1]
    missing, undefined = 0, 0
    for r in records:
        args = [r[a] if isinstance(a,str) else a for a in d["args"]]
        y, action, reason = None, "derive", d["op"]
        if None in args:
            missing += 1
            reason += " missing input"
        else:
            try:
                y = fn(*args)
                if not math.isfinite(y):
                    raise ArithmeticError("overflow")
            except (ArithmeticError,ValueError) as exc:
                y = None
                undefined += 1
                action, reason = "undefined", f"{d['op']} {exc}"
        r[name] = y
        log(r["_row"], name, action, args, y, reason)
    if undefined:
        warnings.append(f"{name} {undefined} 个派生值因零分母、定义域或溢出无法计算，已置空。")
    return dict(**d, rows=len(records), missing_inputs=missing, undefined=undefined,
                valid=len(records)-missing-undefined)


def groups(rows, by, rules):
    check(isinstance(by,list) and all(k in rules for k in by) and len(set(by)) == len(by),
          f"invalid grouping columns {by}")
    buckets = defaultdict(list)
    for r in rows:
        buckets[tuple(r[n] for n in by)].append(r)
    return buckets


def valid(value, rule):
    if rule["type"] == "number":
        return finite(value) and rule.get("min",-math.inf) <= value <= rule.get("max",math.inf)
    return isinstance(value,str) and value and ("allowed" not in rule or value in rule["allowed"])


def impute(name, rules, rows, causes, log, errors):
    rule = rules[name]
    spec = rule["impute"]
    if isinstance(spec, str):
        spec = {"method":spec}
    check(isinstance(spec,dict) and not set(spec)-{"method","by","value","classes","evidence"},
          f"{name}: invalid impute options")
    method, by, classes = spec.get("method"), spec.get("by",[]), spec.get("classes")
    check(method in ("mean","median","mode","constant") and (method=="constant") == ("value" in spec),
          f"{name}: constant requires value, other methods forbid value")
    check(method not in ("mean","median") or rule["type"]=="number", f"{name}: nonnumeric imputation")
    check(classes is None or isinstance(classes,list) and classes and all(isinstance(x,str) for x in classes),
          f"{name}: classes must name missing reasons")
    if method=="constant":
        check(valid(spec["value"],rule) and str(spec["value"]) not in rule["missing_codes"]
              and str(spec["value"]) not in rule["missing"], f"{name}: invalid constant")
    buckets = groups(rows, by, rules)
    check(not any("impute" in rules[g] for g in by), f"{name}: imputed group labels would change donors")
    report = dict(method=method, by=by, groups=[], eligible=0, filled=0, unresolved=0)
    for key, block in buckets.items():
        donors, targets = [], []
        for r in block:
            cause = causes.get((r["_row"],name))
            if r[name] is not None:
                if valid(r[name],rule):
                    donors.append(r)
            elif ((classes is None and cause not in ("invalid","parse_error","unit_error","outlier","join_unmatched"))
                  or (classes is not None and cause in classes)):
                targets.append(r)
        if not targets:
            continue
        values = [r[name] for r in donors]
        value, failure = None, None
        if None in key:
            failure = "missing group"
        elif method == "constant":
            value = spec["value"]
        elif not values:
            failure = "no valid donors"
        elif method == "mode":
            modes = statistics.multimode(values)
            if len(modes)==1:
                value = modes[0]
            else:
                failure = "mode tie"
        elif method == "mean":
            value = statistics.mean(values)
        else:
            value = statistics.median(values)
        if failure is None and not valid(value, rule):
            failure, value = "imputed value outside constraints", None
        report["eligible"] += len(targets)
        report["groups"].append(dict(key=key, value=value, reason=failure, targets=[r["_row"] for r in targets],
                                     donors=[] if method=="constant" else [r["_row"] for r in donors]))
        report["unresolved" if failure else "filled"] += len(targets)
        for r in targets:
            r[name] = value
            log(r["_row"],name,"impute_failed" if failure else "impute",None,value,
                f"{method} group {len(report['groups'])} {failure or causes[(r['_row'],name)]}")
    if report["unresolved"]:
        errors.append(f"{name} 有 {report['unresolved']} 个目标缺失值未填补，原因见 transforms.json。")
    return report


def screen(spec, rules, rows, log, errors, causes, distribution):
    name, method = spec.get("field"), spec.get("method","iqr")
    action, by = spec.get("action","flag"), spec.get("by",[])
    check(not set(spec)-{"field","method","action","by","k","min","max","evidence"}
          and name in rules and rules[name]["type"]=="number"
          and method in ("iqr","zscore","mad","bounds") and action in ("flag","drop","null","clip"),
          f"invalid outlier rule {spec}")
    if method == "bounds":
        check("k" not in spec and ("min" in spec or "max" in spec)
              and all(finite(spec[k]) for k in ("min","max") if k in spec)
              and spec.get("min",-math.inf) <= spec.get("max",math.inf), f"{name}: invalid bounds")
        k = None
    else:
        k = spec.get("k", {"iqr":1.5,"zscore":3,"mad":3.5}[method])
        check(finite(k) and k > 0 and not {"min","max"}.intersection(spec), f"{name}: invalid multiplier")
    report = dict(field=name, method=method, by=by, action=action, k=k, groups=[], flagged=0)
    drops = set()
    skipped = 0
    for key, group in groups(rows,by,rules).items():
        values = [r[name] for r in group if r[name] is not None]
        n = len(values)
        desc = dict(key=key, n=n, flagged=0)
        report["groups"].append(desc)
        lo, hi, reason = spec.get("min"), spec.get("max"), None
        if None in key:
            reason = "missing group"
        elif n < {"bounds":1,"iqr":4,"zscore":2,"mad":3}[method]:
            reason = "insufficient sample"
        elif method == "iqr":
            summary = distribution(values)
            spread = k*(summary["q3"]-summary["q1"])
            lo, hi = summary["q1"]-spread, summary["q3"]+spread
        elif method in ("zscore","mad"):
            if method=="zscore":
                center, spread = statistics.mean(values), statistics.stdev(values)
            else:
                center = statistics.median(values)
                spread = statistics.median(abs(v-center) for v in values) * 1.4826
            if not spread:
                reason = "zero spread"
            lo, hi = center-k*spread, center+k*spread
        if any(x is not None and not finite(x) for x in (lo,hi)):
            reason = "outlier threshold overflow"
        if reason is not None:
            desc.update(skipped=reason)
            skipped += 1
            continue
        desc.update(low=lo,high=hi)
        for r in group:
            value, i = r[name], r["_row"]
            if value is None:
                continue
            edge = lo if lo is not None and value<lo else hi if hi is not None and value>hi else None
            if edge is None:
                continue
            desc["flagged"] += 1
            report["flagged"] += 1
            if action=="drop":
                drops.add(i)
            elif action=="null":
                r[name] = None
                causes[i,name] = "outlier"
            elif action=="clip":
                r[name] = edge
            log(i,name,"outlier_"+action,value,r[name],f"{method} outside [{lo},{hi}]")
    if skipped:
        errors.append(f"{name} 的 {method} 规则有 {skipped} 组无法判定，见 transforms.json。")
    return report, drops


COMPARISONS = {"gt":operator.gt, "ge":operator.ge, "lt":operator.lt, "le":operator.le,
               "eq":operator.eq, "ne":operator.ne, "in":lambda x,y:x in y, "not_in":lambda x,y:x not in y,
               "between":lambda x,y:y[0] <= x <= y[1]}


def make_filter(spec,rules):
    name, op, target = spec.get("field"), spec.get("op"), spec.get("value")
    missing = spec.get("missing","drop")
    check(not set(spec) - {"field","op","value","missing","evidence"} and name in rules
          and missing in ("drop","keep"), f"invalid filter {spec}")
    if op in ("is_missing","not_missing"):
        check("value" not in spec and "missing" not in spec, f"{name}: redundant filter options")
        return lambda r: (r[name] is None) == (op == "is_missing")
    check(op in COMPARISONS, f"{name}: unknown filter {op}")
    levels = target if op in ("in","not_in","between") else [target]
    numeric = rules[name]["type"] == "number"
    check(isinstance(levels,list) and levels and
          all(finite(t) if numeric else isinstance(t,str) for t in levels),
          f"{name}: filter type differs from column")
    if op=="between":
        check(len(target)==2 and target[0] <= target[1], f"{name}: expected an ordered pair")
    return lambda r: (missing=="keep" if r[name] is None else COMPARISONS[op](r[name],target))
