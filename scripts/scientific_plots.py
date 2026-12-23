"""Five opt-in plots. Source rows, method results, and intervals stay linked by ID."""
import csv
import json
import math
import statistics as st
import warnings
from collections import Counter, defaultdict
from itertools import combinations

import lite_svg


def _match(entries, predicate, description):
    found = [item for item in entries if predicate(item)]
    if len(found) != 1:
        raise ValueError(f"{description} 需要唯一的统计结果，实际匹配 {len(found)} 项")
    return found[0]


def _rows(records, fields, geom, columns, numeric=(), complete=True):
    if not records or len({r["_row"] for r in records}) != len(records):
        raise ValueError("作图数据为空或 _row 重复")
    if len(set(columns.values())) != len(columns):
        raise ValueError("同一字段不能重复充当不同角色")
    axes = {}
    for role, col in columns.items():
        meta = fields.get(col, {})
        axes[role] = (meta.get("label") or col) + (f" ({meta['unit']})" if meta.get("unit") else "")
    geom.update(source_columns=columns, axes=axes)
    rows = []
    for record in records:
        item = {role: record[col] for role, col in columns.items()}
        missing = [columns[role] for role, v in item.items() if v is None]
        for key in numeric:
            v = item[key]
            if v is not None and (type(v) not in (float, int) or not math.isfinite(v)):
                raise ValueError(f"记录 {record['_row']} 的 {columns[key]} 不是有限数值")
        item.update(_row=record["_row"], included=int(complete and not missing),
                    missing_fields=json.dumps(missing, ensure_ascii=False))
        rows.append(item)
    return rows


def _observations(records, fields, geom, summary, results):
    spec = geom["spec"]
    kind = spec["type"]
    roles = {"grouped_bar": ["y", "group"], "paired_slope": ["x", "y"],
             "scatter_fit": ["x", "y"]}[kind]
    optional = {"grouped_bar":"hue", "paired_slope":"subject"}.get(kind)
    if optional in spec:
        roles.append(optional)
    rows = _rows(records, fields, geom, {k: spec[k] for k in roles}, set(roles) & {"x","y"})
    valid = [r for r in rows if r["included"]]
    if not valid:
        raise ValueError("没有完整的可绘制观测")
    if kind == "grouped_bar":
        _bars(geom, valid, summary)
        keys = [k for k in ("group","hue") if k in spec]
        seen = {tuple(r[k] for k in keys) for r in rows if all(r[k] is not None for k in keys)}
        geom["empty_groups"] = sorted(seen - {b["levels"] for b in geom["groups"]})
        if geom["empty_groups"]:
            geom["notes"].append("部分组合无完整观测，未画零值柱，详见绘图统计 empty_groups")
    elif kind == "scatter_fit":
        _fit(geom, valid, results)
    else:
        units = [fields.get(spec[k], {}).get("unit") or "" for k in ("x", "y")]
        if units[0] != units[1]:
            raise ValueError("配对连线要求两个时点同量纲、同单位，请先按字典转换")
        if "subject" in spec:
            ids = [r["subject"] for r in rows if r["subject"] is not None]
            if len(set(ids)) != len(ids):
                raise ValueError("配对主体标识有重复，请先核实一行一对")
        else:
            geom["notes"].append("按同一行配对，未提供主体标识，需核实一行对应一个主体")
        if not units[0]:
            geom["notes"].append("配对图两列均未注明单位，请核实量纲")
        for r in valid:
            r["delta"] = r["y"]-r["x"]
        paired = [t for t in results.get("tests",[]) if t.get("design")=="paired"
                  and (t["group"], t["field"], t.get("subject"))==(spec["x"], spec["y"], spec.get("subject"))]
        if any(t["n"]!=len(valid) or not math.isclose(t["mean_difference"],st.mean(r["delta"] for r in valid),
                                                      abs_tol=1e-12) for t in paired):
            raise ValueError("统计配对与图中配对的数量或均值差不一致")
        geom.update(unit=units[0], mean_change=st.mean(r["delta"] for r in valid),
                    test_ids=[t["id"] for t in paired],
                    method="同一行的前后值各为一个端点，两列及指定主体标识均完整时才连线。变化为右减左")
    return rows


def _bars(geom, rows, summary):
    spec = geom["spec"]
    keys = ["group"] + (["hue"] if "hue" in spec else [])
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r[k] for k in keys)].append(r)
    if len(groups) > 32:
        raise ValueError("超过 32 个分组组合，请按问题分面")
    try:
        from scipy.stats import t
    except ImportError:
        t = None
        geom["issues"].append("缺少 SciPy，保留样本均值与原始点，无法绘制 t 区间")
    bars = []
    for levels, members in sorted(groups.items()):
        match = {spec[k]: v for k,v in zip(keys, levels)}
        s = _match(summary, lambda s: s["field"] == spec["y"] and s["group"] == match,
                   f"分组 {match}，请核对 analysis.group_by")
        y = [r["y"] for r in members]
        n = len(y)
        if (s["n"] != n or not math.isclose(st.mean(y), s["mean"], abs_tol=1e-12)
                or (n>1 and not math.isclose(st.stdev(y), s["sd"], abs_tol=1e-12))):
            raise ValueError(f"{s['id']} 均值、标准差或 n 与作图记录不一致")
        ci = None
        if n<2:
            geom["issues"].append(f"{s['id']} 仅 1 条观测，均值区间不可估")
        elif s["sd"] == 0:
            geom["notes"].append(f"{s['id']} 样本标准差为零，区间退化为一个点")
            ci = [s["mean"], s["mean"]]
        elif t is not None:
            half = float(t.isf(.025, n-1))*s["sd"]/math.sqrt(n)
            ci = [s["mean"]-half, s["mean"]+half]
        for j, r in enumerate(members):
            # Offsets only separate points within a category. Measured y is never jittered.
            r.update(summary_id=s["id"], offset=0 if n==1 else .54*((j*.61803398875+.5)%1-.5))
        bars.append(dict(id=s["id"], levels=levels, n=n, mean=s["mean"], ci=ci))
    geom.update(groups=bars, confidence=.95,
                method="柱从零起，点为原观测，仅水平错开。误差线为独立观测均值的双侧 95% t 区间，需核实独立性与均值近似正态性，未作多重校正")


def _fit(geom, rows, results):
    spec = geom["spec"]
    m = _match(results.get("regressions", []),
               lambda r: r["x"] == [spec["x"]] and r["y"] == spec["y"], "一元 OLS 拟合")
    if m.get("intercept") is None or m["n"] != len(rows):
        raise ValueError(f"{m['id']} 没有可用拟合或 n 不一致")
    a, b = m["intercept"], m["coefficients"][spec["x"]]
    x = [r["x"] for r in rows]
    n, mx, my = len(x), st.mean(x), st.mean(r["y"] for r in rows)
    sxx = math.fsum((v-mx)**2 for v in x)
    slope = math.fsum((r["x"]-mx)*(r["y"]-my) for r in rows)/sxx
    if not math.isclose(slope,b,abs_tol=1e-10) or not math.isclose(a+b*mx,my,abs_tol=1e-10):
        raise ValueError(f"{m['id']} 拟合值与图源不一致")
    alpha = m.get("alpha", .05)
    scale = None
    if m.get("assumptions") and m.get("residual_sd") is not None and n>2:
        rss = math.fsum((r["y"]-(a+b*r["x"]))**2 for r in rows)
        if not math.isclose(math.sqrt(rss/(n-2)),m["residual_sd"],rel_tol=1e-8,abs_tol=1e-10):
            raise ValueError(f"{m['id']} 残差标准差与图源不一致")
        try:
            from scipy.stats import t
            scale = float(t.isf(alpha/2,n-2))*m["residual_sd"]
        except ImportError:
            pass
    if scale is None:
        geom["issues"].append(f"{m['id']} 无法绘制均值区间，请核对 assumptions、残差方差、自由度与 SciPy")
    for r in rows:
        r.update(model_id=m["id"], fitted=a+b*r["x"])
    curve = []
    lo, hi = min(x), max(x)
    for j in range(81):
        v = lo + (hi-lo)*j/80 if j<80 else hi
        mu = a+b*v
        delta = scale*math.sqrt(1/n+(v-mx)**2/sxx) if scale is not None else None
        curve.append(dict(x=v, mean=mu, ci=[mu-delta,mu+delta] if delta is not None else None))
    band = (f"阴影为条件均值的逐点 {100*(1-alpha):.4g}% t 置信区间，不表示个体预测区间"
            if scale is not None else "仅显示拟合线，未获可用区间")
    geom.update(id=m["id"], curve=curve, confidence=1-alpha, intercept=a, slope=b, r2=m["r2"],
                method=f"{m['id']} 为含截距一元 OLS，仅覆盖实测范围。{band}")


def _matrix(records, fields, geom, results):
    cols = geom["spec"]["fields"]
    if not isinstance(cols, list) or not 2 <= len(cols) <= 24:
        raise ValueError("热图需要 2 至 24 个数值字段，更多字段请分面")
    keys = {f"F{i+1}": col for i, col in enumerate(cols)}
    rows = _rows(records, fields, geom, keys, keys, False)
    for r in rows:
        r.update(included=int(any(r[k] is not None for k in keys)), cell_ids=[])
    cells = []
    methods = set()
    for u,v in [(k,k) for k in keys] + list(combinations(keys,2)):
        used = [r for r in rows if r[u] is not None and r[v] is not None]
        valid = all(len({r[k] for r in used})>1 for k in (u,v))
        if u==v:
            effect, sid = (1 if valid else None), u
        else:
            item = _match(results.get("correlations", []),
                          lambda c: {c["x"],c["y"]}=={keys[u],keys[v]}, f"相关分析 {u}/{v}")
            methods.add(item["method"])
            effect, sid = item.get("r"), item["id"]
            if item["n"]!=len(used) or (effect is not None and (not valid or not -1<=effect<=1)):
                raise ValueError(f"{sid} 样本或系数与作图范围不符")
        if effect is None:
            geom["issues"].append(f"{sid} 无可用系数，标为 NA")
        cells.append(dict(row=u,col=v,id=sid,n=len(used),r=effect))
        for r in used:
            r["cell_ids"].append(sid)
    for r in rows:
        r["cell_ids"] = ",".join(r["cell_ids"])
    if len(methods)!=1 or not any(r["included"] for r in rows):
        raise ValueError("相关热图无可用值或混合了不同相关方法")
    method = next(iter(methods))
    geom.update(cells=cells, coefficient=method,
                method=f"{method} 相关系数无量纲，每格按两列完整记录计算，注明有效对数。常量或不足两对时标为 NA。总 n 含对角线涉及的记录")
    return rows


def _forest(records, fields, geom, results):
    spec = geom["spec"]
    measure = {"or":"odds_ratio","rd":"risk_difference"}.get(spec["effect"])
    if not measure:
        raise ValueError("forest.effect 应为 or 或 rd")
    entries = results.get("tests", [])
    ids = spec.get("tests", [t["id"] for t in entries if measure in t])
    if not isinstance(ids,list) or not 1<=len(ids)<=40 or len(set(ids))!=len(ids):
        raise ValueError("森林图需要 1 至 40 个不同的二分类检验编号")
    tests = [_match(entries, lambda t: t["id"]==sid, sid) for sid in ids]
    cols = list(dict.fromkeys(t[k] for t in tests for k in ("group","field")))
    keys = {col:f"F{i+1}" for i,col in enumerate(cols)}
    rows = _rows(records,fields,geom,{v:k for k,v in keys.items()},complete=False)
    for r in rows:
        r["test_ids"] = []
    estimates = []
    for t in tests:
        sid = t["id"]
        if measure not in t or not t.get(measure+"_ci"):
            raise ValueError(f"{sid} 缺少二分类效应量或区间")
        g, f = keys[t["group"]], keys[t["field"]]
        levels, cats = t["levels"], t["categories"]
        counts = Counter()
        for r in rows:
            if r[g] in levels and r[f] in cats:
                r["test_ids"].append(sid)
                counts[r[g],r[f]]+=1
        table = [[counts[a,b] for b in cats] for a in levels]
        if table!=t["observed"] or sum(counts.values())!=t["n"]:
            raise ValueError(f"{sid} 列联表与作图记录不一致")
        (a,b),(c,d) = table
        point = ((a*d/(b*c) if b*c else None) if measure=="odds_ratio" else a/(a+b)-c/(c+d))
        estimate = t[measure]
        ci = t[measure+"_ci"]
        if point!=estimate and (point is None or estimate is None or not math.isclose(point,estimate,abs_tol=1e-12)):
            raise ValueError(f"{sid} 估计值与列联表不一致")
        if (ci[0] is None or (ci[1] is None and not t.get(measure+"_ci_upper_unbounded"))
                or (estimate is None and not t.get(measure+"_unbounded"))):
            raise ValueError(f"{sid} 未知区间端点不可充当无穷界")
        label = f"{sid} {t['group']}: {levels[0]} vs {levels[1]}, {t['field']}={cats[0]}"
        estimates.append(dict(id=sid,label=label,n=t["n"],estimate=estimate,ci=ci,
                              confidence=1-t["alpha"],ci_method=t[measure+"_ci_method"],observed=table))
    for r in rows:
        r.update(included=int(bool(r["test_ids"])), test_ids=",".join(r["test_ids"]))
    method = ("OR 用对数轴，虚线为 1，箭头指向零或正无穷" if spec["effect"]=="or"
              else "RD 用比例差线性轴，虚线为 0")
    geom.update(estimates=estimates, effect=measure,
                method=method+"。每行按左组相对右组，以标签中的类别为事件。区间方法逐项见绘图统计，总 n 为各行检验样本并集")
    return rows


def draw(records, summary, fields, spec, out, index, results, display):
    from plot_layout import build
    kind = spec["type"]
    options = {"grouped_bar":{"group","y","hue"}, "paired_slope":{"x","y","subject"},
               "heatmap":{"fields"}, "scatter_fit":{"x","y"}, "forest":{"tests","effect"}}
    unused = set(spec) - options[kind] - {"title","type"}
    if unused:
        raise ValueError(f"{kind} 不支持选项 {sorted(unused)}")
    g = {"spec":spec,"issues":[],"notes":[]}
    if kind=="heatmap":
        rows = _matrix(records,fields,g,results)
    elif kind=="forest":
        rows = _forest(records,fields,g,results)
    else:
        rows = _observations(records,fields,g,summary,results)
    n = sum(r["included"] for r in rows)
    labels = [*g["axes"].values(), spec.get("title",""), g.get("unit","")]
    labels += [str(v) for b in g.get("groups",[]) for v in b["levels"]]
    labels += [e["label"] for e in g.get("estimates",[])]
    relative = f"figures/{index:02d}_{kind}"
    paths = {k:relative+ext for k,ext in (("png",".png"),("svg",".svg"),("data",".csv"),("geometry",".json"))}
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("error", message="Glyph .* missing from .*")
            family,render,key = display(labels)
            canvas = build(g,rows,render)
            canvas.save(paths,out,family)
            g.update(backend="matplotlib",font=family,label_key=key)
    except (ImportError,RuntimeError,OSError,UserWarning) as exc:
        paths.pop("png")
        lite_svg.portable(out/paths["svg"],g,rows,labels)
        g["fallback"] = f"Matplotlib 渲染不可用，{type(exc).__name__}。保留 SVG，未交付 PNG"
    with (out/paths["data"]).open("w",encoding="utf-8",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        writer.writeheader()
        writer.writerows(rows)
    (out/paths["geometry"]).write_text(json.dumps(g,ensure_ascii=False,allow_nan=False,indent=2),encoding="utf-8")
    caption = "，".join(f"{k}={v}" for k,v in g["axes"].items())+"。"+g["method"]+"。"
    caption += f"清洗后 {len(rows)} 行，纳入 {n} 行，排除 {len(rows)-n} 行。"
    if g["label_key"]:
        caption += "图中文字对应关系为 "+"，".join(f"{k}={v}" for k,v in g["label_key"].items())+"。"
    return dict(**paths,type=kind,n=n,excluded=len(rows)-n,caption=caption),bool(g["label_key"]),g
