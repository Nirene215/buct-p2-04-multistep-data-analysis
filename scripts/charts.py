"""Traceable figures from clean records and the *same* group summaries as the report."""
import csv
import inspect
import json
import math
import statistics
import textwrap
import warnings
from bisect import bisect_right
from collections import defaultdict
from numbers import Real


_KEYS = {"scatter": ("x", "y"), "hist": ("x",), "box": ("y",), "mean": ("y",),
         "line": ("x","y"), "bar": ()}
_COLORS = ["#176BA0", "#CC5B20", "#00836C", "#8A59A2", "#A72A4C", "#80752A"]


def _select(records, spec):
    kind = spec["type"]
    if kind not in _KEYS:
        raise ValueError(f"未知图型 {kind}")
    if kind == "bar" and not spec.get("group"):
        raise ValueError("频数条形图需指定 group 分类列")
    roles = _KEYS[kind]
    options = {"type", "title", *roles}
    if kind != "hist":
        options.add("group")
    if kind == "hist":
        options.add("bins")
    if kind == "mean":
        options.add("error")
    if set(spec) - options:
        raise ValueError(f"不支持的绘图选项 {sorted(set(spec) - options)}")
    if spec.get("group") is not None:
        roles += ("group",)
    if not records:
        raise ValueError("没有清洗后记录")
    if len({r["_row"] for r in records}) != len(records):
        raise ValueError("_row 重复，不能唯一定位绘图观测")
    rows, groups = [], {}
    for record in records:
        item = {"_row": record["_row"], **{r: record[spec[r]] for r in roles}}
        missing = [spec[r] for r in roles if item[r] is None]
        item["included"] = int(not missing)
        item["missing_fields"] = json.dumps(missing, ensure_ascii=False)
        rows.append(item)
        if not missing:
            for role in _KEYS[kind]:
                v = item[role]
                if isinstance(v, bool) or not isinstance(v, Real) or not math.isfinite(v):
                    raise ValueError(f"{spec[role]} 在原记录 {item['_row']} 不是有限数值，请检查字段类型")
            groups.setdefault(item.get("group"), []).append(item)
    if not groups:
        raise ValueError("所选字段无完整观测")
    if len(groups) > (12 if kind in ("scatter","line") else 40):
        raise ValueError("类别过多，按研究问题分面或使用其他图型，不自动截取")
    return rows, dict(sorted(groups.items()))


def _display(strings):
    """Prefer an installed font covering the labels. Preserve unrenderable text in a key."""
    from matplotlib import font_manager as fm
    chars = {ord(c) for s in strings for c in str(s) if not c.isspace()}
    families = ["DejaVu Sans", "Noto Sans CJK SC", "Source Han Sans SC", "Microsoft YaHei",
                "SimHei", "PingFang SC", "WenQuanYi Zen Hei", "Arial Unicode MS"]
    available = {f.name for f in fm.fontManager.ttflist}
    best = None
    for family in families:
        if family not in available:
            continue
        face = fm.get_font(fm.findfont(family))
        covered = {c for c in chars if face.get_char_index(c)}
        if best is None or len(covered) > len(best[1]):
            best = family, covered
        if chars == covered:
            break
    family, covered = best
    key = {}

    def render(value, limit=36):
        s = str(value)
        if s.strip() and len(s) <= limit and all(ord(c) in covered or c == " " for c in s):
            return s
        if s not in key.values():
            alias = f"[L{len(key)+1}]"
            while alias in strings or alias in key:
                alias = f"[{alias}]"
            key[alias] = s
        return next(k for k, v in key.items() if v == s)
    return family, render, key


def _mean(values, group, spec, summary):
    match = {spec["group"]: group} if group is not None else {}
    found = [s for s in summary if s["field"] == spec["y"] and s["group"] == match]
    if len(found) != 1:
        raise ValueError(f"找不到唯一统计行 {spec['y']} {match}，请检查分组配置")
    s = found[0]
    n = len(values)
    check = {"n": n, "mean": statistics.mean(values),
             "sd": statistics.stdev(values) if n > 1 else None}
    for k, v in check.items():
        if s[k] != v and (k == "n" or v is None or s[k] is None or
                          not math.isclose(s[k], v, rel_tol=1e-10, abs_tol=1e-12)):
            raise ValueError(f"统计行 {s['id']} 的 {k} 与作图记录不一致")
    err = spec.get("error", "sd")
    if err not in ("sd", "se"):
        raise ValueError("error 只支持 sd、se")
    half = s["sd"] if err == "sd" or n < 2 else s["sd"] / math.sqrt(n)
    return {"id": s["id"], "mean": s["mean"], "error": err, "half_width": half}


def _prepare(groups, summary, spec, geometry):
    """Compute the plotted quantities once for both the Agg and dependency-free SVG renderers."""
    kind = spec["type"]
    if kind == "hist":
        records = groups[None]
        bins = spec.get("bins", 1 + math.ceil(math.log2(len(records))))
        if type(bins) is not int or not 1 <= bins <= 1000:
            raise ValueError("bins 必须为 1 到 1000 的整数")
        xs = [v["x"] for v in records]
        lo, hi = min(xs), max(xs)
        if lo == hi:
            lo, hi = lo-.5, hi+.5
        edges = [lo + (hi-lo)*(i/bins) for i in range(bins)]+[hi]
        if not all(math.isfinite(e) for e in edges) or any(a>=b for a,b in zip(edges,edges[1:])):
            raise ValueError("分箱边界不可区分，请重新选择量纲或箱数")
        counts = [0]*bins
        for item in records:
            idx = min(bins-1,bisect_right(edges,item["x"])-1)
            item["bin"] = idx
            counts[idx] += 1
        geometry.update(edges=edges,counts=counts)
        return
    geometry["groups"] = []
    for group, records in groups.items():
        info = {"group": group, "n": len(records)}
        geometry["groups"].append(info)
        if kind=="bar":
            for item in records:
                item["count"] = len(records)
            continue
        y = [v["y"] for v in records]
        if kind=="mean":
            info.update(_mean(y, group, spec, summary))
            for item in records:
                item["summary_id"] = info["id"]
        elif kind=="line":
            buckets = defaultdict(list)
            for item in records:
                buckets[item["x"]].append(item)
            info["points"] = []
            for x, items in sorted(buckets.items()):
                mean = statistics.mean(v["y"] for v in items)
                info["points"].append(dict(x=x,mean=mean,n=len(items)))
                for item in items:
                    item.update(point_mean=mean,point_n=len(items))
        elif kind=="box":
            ordered = sorted(y)
            def quantile(p):
                index = (len(y)-1)*p
                weight = index-math.floor(index)
                return (1-weight)*ordered[math.floor(index)] + weight*ordered[math.ceil(index)]
            q1, median, q3 = map(quantile,[.25,.5,.75])
            reach = 1.5*(q3-q1)
            inside = [v for v in y if q1-reach <= v <= q3+reach]
            info.update(q1=q1,med=median,q3=q3,whislo=min(q1,min(inside)),whishi=max(q3,max(inside)),
                        fliers=[v for v in y if v < q1-reach or v > q3+reach])


def _plot(ax, groups, spec, labels, render, geometry):
    kind = spec["type"]
    group_title = labels.get("group", "")
    axes = {role: labels[role] for role in _KEYS[kind]}
    if kind == "hist":
        counts,edges = geometry["counts"],geometry["edges"]
        ax.bar(edges[:-1], counts, [b-a for a,b in zip(edges,edges[1:])], align="edge", color="#167D81",
               edgecolor="white", linewidth=0.8)
        ax.set(xlabel=axes["x"], ylabel="Count", ylim=(0, None))
        ax.locator_params(axis="y", integer=True)
        return f"Histogram of {axes['x']}", f"{len(counts)} bins", "等宽分箱，左闭右开，末箱含右端点。纵轴为频数"

    ticks = []
    for i, (group, records) in enumerate(groups.items()):
        g = render(group, 22) if group is not None else "All"
        ticks.append(f"{g}   (n={len(records)})")
        info = geometry["groups"][i]
        if kind=="bar":
            ax.barh(i,info["n"],height=.6,color="#167D81")
            continue
        y = [item["y"] for item in records]
        if kind == "scatter":
            ax.scatter([item["x"] for item in records], y, s=34, alpha=.69,
                       facecolor=_COLORS[i % len(_COLORS)], edgecolor="white", linewidth=.4,
                       marker="o^sDPv<>Xhp8"[i], label=ticks[-1])
        elif kind == "line":
            ax.plot([p["x"] for p in info["points"]],[p["mean"] for p in info["points"]],
                    color=_COLORS[i%len(_COLORS)], lw=1.7, marker="o^sDPv<>Xhp8"[i],
                    ms=5, markeredgecolor="white", markeredgewidth=.35,label=ticks[-1])
        elif kind == "mean":
            ax.errorbar(info["mean"], i, xerr=info["half_width"], fmt="o",
                        ms=8, capsize=4, lw=2, color="#176BA0")
        else:
            box = {k: info[k] for k in ("q1","med","q3","whislo","whishi","fliers")}
            orient = ({"orientation": "horizontal"} if "orientation" in inspect.signature(ax.bxp).parameters
                      else {"vert": False})
            ax.bxp([box], positions=[i], widths=.48, manage_ticks=False, **orient, patch_artist=True,
                   boxprops=dict(facecolor="#AFDDD7", edgecolor="#17766F"),
                   medianprops=dict(color="#124855", linewidth=2),
                   flierprops=dict(marker="o", markeredgecolor="#AE4A20", markersize=5))
    if kind in ("line","scatter"):
        ax.set(**{k + "label": v for k, v in axes.items()})
        if "group" in labels:
            ax.legend(title=group_title, loc="center left", bbox_to_anchor=(1.01, .5),
                      frameon=False, borderaxespad=0, fontsize=9)
        if kind=="line":
            return (f"Mean of {axes['y']} by {axes['x']}", "Mean at each observed x",
                    "每组按横坐标升序连接实际观测点，同一横坐标取均值。连线只指示顺序，不代表中间值已测得")
        return f"{axes['y']} vs {axes['x']}", "Individual observations", "每点代表一条记录，重叠点可能互相遮挡"

    ax.set_yticks(range(len(groups)), ticks)
    if kind=="bar":
        ax.set(xlabel="Count",ylabel=group_title,ylim=(len(groups)-.4,-.6),xlim=(0,None))
        ax.locator_params(axis="x",integer=True)
        return f"Counts by {group_title}", "Observed counts", "各条为该类非缺失记录数，计数轴从零起"
    ax.set(xlabel=axes["y"], ylabel=group_title, ylim=(len(groups)-.4, -.6))
    if kind == "box":
        return (f"Distribution of {axes['y']}", "Median, IQR and 1.5 IQR whiskers",
                "箱体为线性插值 Q1 至 Q3，中线为中位数，须延至 1.5 IQR 界内观测端点，界外点保留")
    err = spec.get("error", "sd")
    symbol = "sample SD" if err == "sd" else "SE"
    note = "样本标准差" if err == "sd" else "标准误（样本标准差除以样本数平方根）"
    single = "  |  n=1: point only" if any(len(g) == 1 for g in groups.values()) else ""
    return f"Mean of {axes['y']}", f"Mean +/- 1 {symbol}{single}", f"点为均值，误差线为正负一倍{note}，单条记录无误差线"


def _agg(out,paths,spec,labels,parts,groups,geometry,n,excluded):
    import matplotlib as mpl
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    kind = spec["type"]
    family, render, key = _display([*labels.values(), *map(str,groups), spec.get("title","")])
    shown = {r: render(label) + (f" ({render(unit)})" if unit else "") for r, (label, unit) in parts.items()}
    geometry.update(label_key=key,font=family,backend="matplotlib")
    style = {"font.family": family, "font.size": 10, "text.parse_math": False, "svg.fonttype": "none",
             "svg.hashsalt": "science", "axes.spines.top": False, "axes.spines.right": False,
             "axes.edgecolor": "#9FB1BE", "axes.labelpad": 10, "axes.unicode_minus": False,
             "axes.labelcolor": "#182F42", "xtick.color": "#314B5B", "ytick.color": "#314B5B"}
    horizontal = kind in ("box", "mean","bar")
    height = max(4.7, 1.6 + (.58 if horizontal else .27)*len(groups))
    with mpl.rc_context(style), warnings.catch_warnings():
        warnings.filterwarnings("error", message="Glyph .* missing from .*")
        fig = Figure(figsize=(7.2, height))
        FigureCanvasAgg(fig)
        ax = fig.subplots()
        ax.set_axisbelow(True)
        ax.grid(axis="x" if horizontal else "y", color="#DFE7EB", lw=.8)
        default, note, method = _plot(ax, groups, spec, shown, render, geometry)
        title = render(spec["title"], 70) if spec.get("title") else default
        if title in key:
            title = f"{default} {title}"
        ax.set_title(textwrap.fill(title, 35 if not title.isascii() else 48), loc="left",
                     fontsize=15, color="#142F43", pad=14)
        ax.text(0, -.23 if not horizontal else -.92 / (height*.77),
                f"n = {n}    |    {excluded} excluded    |    {note}",
                color="#3E5C6D", fontsize=9, transform=ax.transAxes)
        fig.savefig(out / paths["png"], dpi=220, bbox_inches="tight", pad_inches=.24)
        fig.savefig(out / paths["svg"], metadata={"Date": None}, bbox_inches="tight", pad_inches=.24)
    return method


def _one(records, summary, fields, spec, out, index):
    rows, groups = _select(records, spec)
    kind = spec["type"]
    parts = {}
    for role in ("x", "y", "group"):
        if spec.get(role) is not None:
            col = spec[role]
            meta = fields.get(col, {})
            parts[role] = (meta.get("label") or col, str(meta.get("unit") or ""))
    labels = {r: label + (f" ({unit})" if unit else "") for r, (label, unit) in parts.items()}
    empty = sorted({r["group"] for r in rows if r.get("group") is not None} - set(groups))
    geometry = {"spec": spec, "axes": labels, "empty_groups": empty}
    _prepare(groups,summary,spec,geometry)
    n = sum(map(len, groups.values()))
    excluded = len(rows)-n
    relative = f"figures/{index:02d}_{kind}"
    paths = {k: relative + ext for k, ext in (("png", ".png"), ("svg", ".svg"),
                                               ("data", ".csv"), ("geometry", ".json"))}
    try:
        method = _agg(out,paths,spec,labels,parts,groups,geometry,n,excluded)
    except (ImportError, RuntimeError, OSError, UserWarning) as exc:
        import lite_svg
        paths.pop("png")
        method = lite_svg.draw(out / paths["svg"],groups,geometry,n,excluded)
        geometry["fallback"] = f"Matplotlib 渲染不可用，{type(exc).__name__}。保留 SVG，未交付 PNG"
    key = geometry["label_key"]
    with (out / paths["data"]).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        writer.writeheader()
        writer.writerows(rows)
    (out / paths["geometry"]).write_text(json.dumps(geometry, ensure_ascii=False, allow_nan=False,
                                                    indent=2), encoding="utf-8")
    mapped = "，".join(f"{k}={v}" for k, v in labels.items())
    caption = f"{mapped}。{method}。清洗后 {len(rows)} 行，纳入 {n} 行，因作图字段缺失排除 {excluded} 行。"
    if empty:
        caption += f"另有 {len(empty)} 组无可绘制观测，详见 geometry 的 empty_groups。"
    if key:
        caption += "图中文字对应关系为 " + "，".join(f"{k}={v}" for k, v in key.items()) + "。"
    return {**paths, "type": kind, "n": n, "excluded": excluded, "caption": caption}, bool(key), geometry


def run(records, summary, plan, out, *, statistics=None):
    result = {"figures": [], "warnings": [], "errors": []}
    specs = plan.get("charts", [])
    if not isinstance(specs, list):
        result["errors"].append("charts 应是图形配置列表")
        return result
    for i, spec in enumerate(specs, 1):
        try:
            (out / "figures").mkdir(parents=True, exist_ok=True)
            if spec["type"] in {"grouped_bar","paired_slope","heatmap","scatter_fit","forest"}:
                import scientific_plots
                fig, short, geometry = scientific_plots.draw(
                    records, summary, plan.get("fields", {}), spec, out, i,
                    statistics or {}, _display)
                result["errors"].extend(f"图 {i} {e}" for e in geometry.get("issues", []))
                result["warnings"].extend(f"图 {i} {e}" for e in geometry.get("notes", []))
            else:
                fig, short, geometry = _one(records, summary, plan.get("fields", {}), spec, out, i)
            result["figures"].append(fig)
            if geometry.get("fallback"):
                result["errors"].append(f"图 {i} {geometry['fallback']}")
            if spec["type"]=="line" and any(len(g["points"])<2 for g in geometry["groups"]):
                result["warnings"].append(f"图 {i} 有组仅一个有效横坐标，不能据此判断趋势")
            if short:
                result["warnings"].append(f"图 {i} 存在缺字或长标签，已使用别名，请对照图注与 geometry.label_key")
        except Exception as exc:
            result["errors"].append(f"图 {i} 未完成，{type(exc).__name__}: {exc}")
    return result
