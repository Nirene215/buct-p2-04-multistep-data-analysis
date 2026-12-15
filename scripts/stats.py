"""Recomputable summaries and explicitly requested analyses. Python >=3.10."""
import csv
import itertools
import json
import math
import statistics as st
import warnings
from collections import defaultdict


def _check(spec, allowed, where):
    if not isinstance(spec, dict):
        raise ValueError(f"{where} 必须为对象")
    unknown = set(spec) - set(allowed.split())
    if unknown:
        raise ValueError(f"{where} 不认识的选项 {sorted(unknown)}")


def _validate(records, fields, cfg):
    _check(cfg, "measures group_by counts correlations method regressions tests alpha", "analysis")
    numeric = [k for k, v in fields.items() if v.get("type") == "number"]
    columns = set(fields) | (set(records[0]) if records else set())
    columns.discard("_row")
    used = set()

    def names(items, allowed, label, minimum=0):
        if not isinstance(items, list) or len(items) < minimum:
            raise ValueError(f"{label} 必须为长度至少 {minimum} 的列表")
        for name in items:
            if not isinstance(name, str) or name not in allowed:
                raise ValueError(f"{label} 字段 {name!r} 不存在或类型不符，候选项 {list(allowed)}")
        if len(set(items)) != len(items):
            raise ValueError(f"{label} 字段重复")
        used.update(items)

    measures = cfg.get("measures", numeric)
    names(measures, numeric, "measures")
    names(cfg.get("group_by", []), columns, "group_by")
    names(cfg.get("counts", []), columns, "counts")
    pairs = cfg.get("correlations", [])
    if pairs == "all":
        if len(measures) < 2:
            raise ValueError("correlations=all 需要至少两个 measures")
        pairs = [list(p) for p in itertools.combinations(measures, 2)]
    if not isinstance(pairs, list) or cfg.get("method", "pearson") not in ("pearson", "spearman"):
        raise ValueError("correlations 用字段对列表或 all，method 用 pearson 或 spearman")
    for pair in pairs:
        names(pair, numeric, "correlations", 2)
        if len(pair) != 2:
            raise ValueError("相关分析每对需要恰好两个字段")
    if not all(isinstance(cfg.get(k, []), list) for k in ("regressions", "tests")):
        raise ValueError("regressions 和 tests 必须为列表")
    for fit in cfg.get("regressions", []):
        _check(fit, "x y", "regressions")
        names(fit.get("x"), numeric, "regressions.x", 1)
        names([fit.get("y")], numeric, "regressions.y")
        if fit["y"] in fit["x"]:
            raise ValueError("回归因变量不能同时作为自变量")
    alpha = cfg.get("alpha", 0.05)
    if not isinstance(alpha, (int, float)) or not 0 < alpha < 1:
        raise ValueError("alpha 应在 (0,1) 内")
    for test in cfg.get("tests", []):
        _check(test, "method field group levels assumptions", "tests")
        names([test.get("field")], numeric, "tests.field")
        names([test.get("group")], columns, "tests.group")
        if test["field"] == test["group"]:
            raise ValueError("分组变量与检验指标须不同")
        if test.get("method") not in ("anova", "welch", "kruskal"):
            raise ValueError("tests.method 应为 anova、welch 或 kruskal")
        if "levels" in test:
            levels = test["levels"]
            types = (int, float) if test["group"] in numeric else (str,)
            if (not isinstance(levels, list) or len(levels) < 2
                    or any(type(x) not in types or type(x) is float and not math.isfinite(x) for x in levels)
                    or len(set(levels)) != len(levels)):
                raise ValueError("levels 需至少两个不重复且符合分组字段类型的值")
            if test["method"] == "welch" and len(levels) != 2:
                raise ValueError("Welch t 需恰好两个组")
    if len({r["_row"] for r in records}) != len(records):
        raise ValueError("_row 不能重复")
    for row in records:
        for k in used:
            if k not in row:
                raise ValueError(f"原记录 {row['_row']} 缺少字段 {k}")
            if k in numeric and row[k] is not None:
                if type(row[k]) not in (int, float) or not math.isfinite(row[k]):
                    raise ValueError(f"原记录 {row['_row']} 的 {k} 未清洗为有限数值")
    return measures, pairs


def _quantile(ordered, p):
    """Linear interpolation at zero-based index p*(n-1)."""
    i, frac = divmod((len(ordered) - 1) * p, 1)
    i = int(i)
    return ordered[i] if not frac else ordered[i] * (1 - frac) + ordered[i+1] * frac


def _describe(values):
    n = len(values)
    if not n:
        return dict.fromkeys("mean sd se min q1 median q3 max iqr".split())
    ordered = sorted(values)
    q1, median, q3 = (_quantile(ordered, p) for p in (0.25, 0.5, 0.75))
    sd = st.stdev(values) if n > 1 else None
    return dict(mean=st.mean(values), sd=sd, se=sd / math.sqrt(n) if n > 1 else None,
                min=ordered[0], q1=q1, median=median, q3=q3, max=ordered[-1], iqr=q3-q1)


def _midrank(values):
    positions = sorted(range(len(values)), key=values.__getitem__)
    ranks = [None]*len(values)
    start = 0
    for _, ties in itertools.groupby(positions, key=values.__getitem__):
        block = list(ties)
        for i in block:
            ranks[i] = start + (len(block)+1)/2
        start += len(block)
    return ranks


def _correlate(rows, spec):
    if len(rows) < 2:
        raise ValueError("完整数值对不足 2")
    x, y = ([r[k] for r in rows] for k in (spec["x"], spec["y"]))
    if min(len(set(x)), len(set(y))) < 2:
        raise ValueError("常量列的相关系数无定义")
    if spec["method"] == "spearman":
        x, y = _midrank(x), _midrank(y)

    def rescale(values):
        # Pearson is invariant to translation and positive scaling. Avoid overflow in sum of squares.
        centered = [v-values[0] for v in values]
        if not all(map(math.isfinite, centered)):
            centered = values
        scale = max(map(abs, centered))
        return [v/scale for v in centered]

    r = st.correlation(rescale(x), rescale(y))
    if not math.isfinite(r) or abs(r) > 1+1e-12:
        raise ArithmeticError("相关系数数值不稳定")
    return {"r": max(-1.0, min(1.0, r))}


def _regress(rows, spec):
    import numpy as np
    p = len(spec["x"]) + 1
    if len(rows) < p:
        raise ValueError("完整行数小于回归参数数目")
    x = np.asarray([[1.0] + [r[k] for k in spec["x"]] for r in rows], dtype=float)
    y = np.asarray([r[spec["y"]] for r in rows], dtype=float)
    if np.ptp(y) == 0:
        raise ValueError("因变量为常量，R² 无定义")
    beta, _, rank, sv = np.linalg.lstsq(x, y, rcond=None)
    if rank < p:
        raise ValueError(f"设计矩阵不满秩，秩 {rank}，参数 {p}")
    residual = y - x @ beta
    r2 = float(1 - residual @ residual / np.sum((y - y.mean())**2))
    return dict(method="OLS", intercept=float(beta[0]), coefficients=dict(zip(spec["x"], beta[1:].tolist())),
                rank=int(rank), condition_number=float(sv[0]/sv[-1]), residual_df=len(rows)-p,
                r2=r2, adjusted_r2=1-(1-r2)*(len(rows)-1)/(len(rows)-p) if len(rows)>p else None,
                rmse=float(np.sqrt(np.mean(residual**2))), mae=float(np.mean(np.abs(residual))),
                scope="样本内拟合，含截距，未作预测验证或因果推断")


class _Unverified(ValueError):
    pass


def _compare(rows, spec):
    method = spec["method"]
    if not isinstance(spec.get("assumptions"), str) or not spec["assumptions"].strip():
        raise _Unverified("缺少独立性及方法适用依据，请从设计与数据核实后填写 assumptions")
    if len(spec["levels"]) < 2 or (method == "welch" and len(spec["levels"]) != 2):
        raise ValueError("需要至少两个组，Welch t 限两个组")
    samples = [[r[spec["field"]] for r in rows if r[spec["group"]] == k] for k in spec["levels"]]
    if min(map(len, samples)) < 2:
        raise ValueError(f"各组至少要有 2 个有效观测，实际 {[len(x) for x in samples]}")
    from scipy import stats as ss
    groups = [dict(level=k, n=len(x), mean=st.mean(x), sd=st.stdev(x), median=st.median(x),
                   shapiro_p=float(ss.shapiro(x).pvalue) if 3 <= len(x) <= 5000 and min(x) < max(x) else None)
              for k, x in zip(spec["levels"], samples)]
    lev = None
    if any(len({abs(v-g["median"]) for v in x}) > 1 for x, g in zip(samples, groups)):
        lev = float(ss.levene(*samples, center="median").pvalue)
    base = dict(groups=groups, levene_median_p=lev)
    if method == "welch":
        a, b = groups
        diff = a["mean"] - b["mean"]
        u, v = (g["sd"]**2 / g["n"] for g in groups)
        if not u + v:
            raise ValueError("两组内方差均为零，Welch t 无定义")
        df = (u+v)**2 / (u**2/(a["n"]-1) + v**2/(b["n"]-1))
        se = math.sqrt(u+v)
        t = diff/se
        margin = float(ss.t.isf(spec["alpha"]/2, df))*se
        return dict(**base, statistic=t, df=df, p=float(2*ss.t.sf(abs(t), df)),
                    mean_difference=diff, ci=[diff-margin, diff+margin], alternative="two-sided")
    if method == "anova":
        within = math.fsum((g["n"]-1)*g["sd"]**2 for g in groups)
        if not within:
            raise ValueError("组内平方和为零，F 检验无定义")
        overall = st.mean(r[spec["field"]] for r in rows)
        between = math.fsum(g["n"]*(g["mean"]-overall)**2 for g in groups)
        df1, df2 = len(groups)-1, len(rows)-len(groups)
        f = (between/df1) / (within/df2)
        return dict(**base, statistic=f, df=[df1, df2], p=float(ss.f.sf(f, df1, df2)),
                    eta2=between/(between+within))
    h, p = ss.kruskal(*samples)
    return dict(**base, statistic=float(h), df=len(groups)-1, p=float(p),
                h_over_n_minus_one=float(h)/(len(rows)-1))


def run(records, plan, out):
    cfg = plan.get("analysis", {})
    fields = plan.get("fields", {})
    measures, pairs = _validate(records, fields, cfg)
    summary, notes, errors, lineage = [], [], [], {}
    results = {key: [] for key in ("counts", "correlations", "regressions", "tests")}

    def register(key, selected, excluded=()):
        lineage[key] = {"used": [r["_row"] for r in selected], "excluded": [r["_row"] for r in excluded]}

    def partition(rows, cols, allowed=lambda r: True):
        selected, excluded = [], []
        for r in rows:
            (selected if all(r[c] is not None for c in cols) and allowed(r) else excluded).append(r)
        return selected, excluded

    if not records:
        errors.append("清洗后没有记录，无法统计")
    group_by = cfg.get("group_by", [])
    groups = defaultdict(list)
    groups[()] = records
    if group_by:
        for row in records:
            groups[tuple(row[g] for g in group_by)].append(row)
    for key, rows in groups.items():
        for field in measures:
            valid, missing = partition(rows, [field])
            sid = f"S{len(summary)+1}"
            register(sid, valid, missing)
            item = dict(id=sid, group=dict(zip(group_by, key)), field=field,
                        unit=fields[field].get("unit", ""), total=len(rows), n=len(valid), missing=len(missing))
            try:
                metrics = _describe([r[field] for r in valid])
                json.dumps(metrics, allow_nan=False)
                if not valid:
                    (notes if key else errors).append(f"{sid} {field} 无有效值")
                summary.append(dict(**item, **metrics, status="ok" if valid else "no_data"))
            except (ArithmeticError, ValueError) as exc:
                errors.append(f"{sid} {field} 描述统计失败 {exc}")
                summary.append(dict(**item, **_describe([]), status="failed"))
    for field in cfg.get("counts", []):
        buckets = defaultdict(list)
        for row in records:
            buckets[row[field]].append(row)
        for level, members in buckets.items():
            sid = f"C{len(results['counts'])+1}"
            register(sid, members)
            results["counts"].append(dict(id=sid, field=field, level=level, n=len(members),
                                          total=len(records), proportion=len(members)/len(records)))

    def compute(category, code, spec, fn, cols, allowed=lambda r: True):
        valid, missing = partition(records, cols, allowed)
        sid = f"{code}{len(results[category])+1}"
        register(sid, valid, missing)
        entry = dict(spec, id=sid, n=len(valid), excluded=len(missing))
        results[category].append(entry)
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", RuntimeWarning)
                metrics = fn(valid, spec)
            json.dumps(metrics, allow_nan=False)
            entry.update(metrics, status="ok")
            notes.extend(f"{sid} {w.message}" for w in caught)
        except Exception as exc:
            status = "failed"
            if isinstance(exc, ImportError):
                status = "unavailable"
            elif isinstance(exc, _Unverified):
                status = "unverified"
            elif isinstance(exc, ValueError):
                status = "undefined"
            reason = f"{type(exc).__name__}: {exc}"
            entry.update(status=status, reason=reason)
            errors.append(f"{sid} {reason}")
        return entry

    for x, y in pairs:
        spec = dict(x=x, y=y, method=cfg.get("method", "pearson"))
        item = compute("correlations", "R", spec, _correlate, [x, y])
        if item["n"] == 2 and item["status"] == "ok":
            notes.append(f"{item['id']} 仅有两个有效数值对，相关系数绝对值必为 1")
    for fit in cfg.get("regressions", []):
        item = compute("regressions", "M", fit, _regress, fit["x"]+[fit["y"]])
        if item.get("residual_df") == 0 or item.get("condition_number", 0) > 1e8:
            notes.append(f"{item['id']} 零残差自由度或条件数过大，核对样本量、尺度与共线性")
    alpha = cfg.get("alpha", 0.05)
    for test in cfg.get("tests", []):
        group, field = test["group"], test["field"]
        levels = test.get("levels", list(dict.fromkeys(r[group] for r in records if r[group] is not None)))
        item = compute("tests", "T", dict(test, levels=levels, alpha=alpha), _compare, [field, group],
                       lambda r: r[group] in levels)
        if item["status"] == "ok":
            if item["method"] == "kruskal" and any(g["n"] < 5 for g in item["groups"]):
                notes.append(f"{item['id']} 有组 n<5，Kruskal–Wallis 渐近 p 值可能不可靠")
            if item["method"] == "anova" and (item["levene_median_p"] or 0) < alpha:
                notes.append(f"{item['id']} 方差齐性存疑或无法诊断，请复核 ANOVA 适用性")
    family = results["tests"]
    adjusted = 0.0
    completed = sorted((t for t in family if t["status"] == "ok"), key=lambda t: t["p"])
    for i, t in enumerate(completed):
        adjusted = min(1.0, max(adjusted, (len(family)-i)*t["p"]))
        t.update(family_size=len(family), p_holm=adjusted, reject_holm=adjusted <= alpha)

    data = dict(summary=summary, results=results, warnings=notes, errors=errors)
    columns = "id group field unit total n missing mean sd se min q1 median q3 max iqr status".split()
    with (out / "summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in summary:
            writer.writerow(dict(row, group=json.dumps(row["group"], ensure_ascii=False)))
    for name, payload in (("statistics", data), ("lineage", lineage)):
        (out / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False,
                                                      indent=2) + "\n", encoding="utf-8")
    return data
