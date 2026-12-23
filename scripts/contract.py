"""Read common output contracts, bind measured values and validate local deliverables."""
import csv
import json
import math
import re
from pathlib import Path

from delivery import Copies, local, probe, refresh
from sources import digest, read_json


_TYPES = {"string": str, "array": list, "object": dict, "boolean": bool, "null": type(None),
          "number": (int, float), "integer": int, "path": str}
_SYNONYMS = {"str":"string", "text":"string", "int":"integer", "float":"number", "bool":"boolean",
             "list":"array", "dict":"object", "file":"path", "filepath":"path", "file_path":"path"}
_CONTAINER = {"properties", "required", "required_fields", "fields"}
_META = _CONTAINER | {"type", "items", "additionalProperties", "required_files", "description", "enum",
                      "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum", "const",
                      "$schema", "$id", "format", "nullable", "examples", "default", "uniqueItems"}
_FILE = re.compile(r"\.(?:csv|tsv|xlsx|jsonl?|txt|md|sql|py|html|png|svg|jpe?g|pdf|docx|pptx|zip)$", re.I)
_NONE = object()
_PATH_ARRAY = {"path[]", "file[]", "paths", "path_array", "list[path]", "array[path]", "array<path>"}


def _kind(x):
    if isinstance(x, str):
        return _SYNONYMS.get(x.lower(), x.lower())
    return None


def _rule(raw):
    if isinstance(raw, str):
        if _kind(raw) in _PATH_ARRAY:
            return {"type":"array", "items":"path"}
        if _kind(raw) in _TYPES:
            return {"type":_kind(raw)}
        if _FILE.search(raw) and not re.search(r"\s", raw):
            return {"type":"path", "value":raw}
    if isinstance(raw, list):
        if raw and all(isinstance(t,str) and _FILE.search(t) for t in raw):
            return {"type":"array", "items":"path", "value":raw}
        if len(raw) == 1:
            return {"type":"array", "items":raw[0]}
    if isinstance(raw,dict) and _kind(raw.get("type")) in _PATH_ARRAY:
        return {**raw,"type":"array","items":"path"}
    return raw if isinstance(raw, dict) else {}


def _path_rule(rule):
    return (_kind(rule.get("type")) == "path" or rule.get("format") in ("path", "file", "file-path")
            or bool(_target(rule)))


def _target(rule):
    if _kind(rule.get("type")) not in (None,"string","path") or "properties" in rule or "items" in rule:
        return None
    v = rule.get("path", rule.get("filename", rule.get("value")))
    if _kind(v) in _TYPES and "type" not in rule:
        return None
    if isinstance(v, str) and (_kind(rule.get("type")) == "path" or _FILE.search(v)
                               or "filename" in rule or "path" in rule):
        return v
    return None


def _targets(rule):
    """A list of filenames is a delivery requirement, not a source of measurements."""
    raw = rule.get("value")
    if not isinstance(raw, list) or not raw or ("array" not in _options(rule) and "items" not in rule):
        return []
    paths = [_target(r) if isinstance(r, dict) else r for r in raw]
    typed = _path_rule(_rule(rule.get("items")))
    if all(isinstance(p, str) and (typed or _FILE.search(p)) for p in paths):
        return paths
    return []


def _schema(spec):
    """Return properties plus the mandatory subset. A required list wins over optional flags."""
    fields, required = {}, set()

    def add(key, item, mandatory):
        if isinstance(key, str):
            rule = _rule(item)
            fields[key] = {**fields.get(key, {}), **rule}
            if mandatory and rule.get("required") is not False or rule.get("required") is True:
                required.add(key)

    def collect(items, mandatory):
        if isinstance(items, dict):
            for key, item in items.items():
                add(key, item, mandatory)
        elif isinstance(items, list):
            for item in items:
                if isinstance(item, str):
                    add(item, {}, mandatory)
                elif isinstance(item, dict):
                    key = item.get("name") or item.get("field") or item.get("key")
                    if isinstance(key, str):
                        add(key, {k:v for k,v in item.items() if k not in ("name","field","key")}, mandatory)
                    elif len(item) == 1:
                        collect(item, mandatory)

    if isinstance(spec, dict):
        specified = any(isinstance(spec.get(k), (dict, list)) for k in ("required", "required_fields"))
        collect(spec.get("properties"), not specified)
        collect(spec.get("fields"), True)
        collect(spec.get("required_fields"), True)
        collect(spec.get("required"), True)
        ignored = _META.copy()
        if any(k in spec for k in ("properties", "fields", "$schema")):
            ignored.update(("title", "definitions", "$defs"))
        if isinstance(spec.get("type"), (str, list)):
            ignored.update(("value", "example", "pattern"))
            if _kind(spec.get("type")) != "object":
                ignored.update(("path", "filename", "name", "field", "key", "label", "unit"))
            if _kind(spec.get("type")) == "object":
                obj = spec.get("value")
                if isinstance(obj, dict) and _CONTAINER.intersection(obj):
                    sub, required_sub = _schema(obj)
                    for key,item in sub.items():
                        add(key, item, key in required_sub)
                else:
                    collect(obj, True)
        collect({k:v for k,v in spec.items() if k not in ignored}, True)
    else:
        collect(spec, True)
    return fields, required


def fields_of(spec):
    return _schema(spec)[0]


def _file_specs(spec):
    """Yield (declared role, output-relative filename). Never treat filenames as result keys."""
    def entries(item, role=""):
        if isinstance(item, str):
            yield role, item
        elif isinstance(item, list):
            for child in item:
                yield from entries(child, role)
        elif isinstance(item, dict):
            if item.get("required") is False:
                return
            name = item.get("name") or item.get("field") or item.get("key") or role
            name = name if isinstance(name, str) else ""
            names = ("path","filename","value","file","paths")
            if any(k in item for k in names):
                target = next(item[k] for k in names if k in item)
                if isinstance(target, (list, str)):
                    yield from entries(target, name)
                else:
                    yield name, ""
            elif name or "type" in item or not item:
                yield name, name
            else:
                for k, child in item.items():
                    if child is False or isinstance(child,dict) and child.get("required") is False:
                        continue
                    if _FILE.search(k) or child is True:
                        yield "", k
                    else:
                        yield from entries(child, k)
        else:
            yield role, ""

    if isinstance(spec, dict) and spec.get("required_files") != {}:
        yield from entries(spec.get("required_files", []))
    fields, required = _schema(spec)
    for k,rule in fields.items():
        if k in required and rule:
            yield from _file_specs(rule)


def required_files(spec):
    """Include mandatory descriptor targets when checking task-level filenames."""
    def visit(obj):
        fields, required = _schema(obj)
        for key, rule in fields.items():
            if key in required:
                if _target(rule):
                    yield _target(rule)
                elif _targets(rule):
                    yield from _targets(rule)
                else:
                    yield from visit(rule)
    paths = [p for _,p in _file_specs(spec)]
    paths.extend(visit(spec))
    return list(dict.fromkeys(paths))


def _options(rule):
    v = rule.get("type")
    options = [_kind(k) for k in (v if isinstance(v, list) else [v]) if k is not None]
    if rule.get("nullable") is True and options:
        options.append("null")
    return options


def validate(value, rule, loc):
    """Structural checks. Unknown schema types are reported rather than assumed valid."""
    rule = _rule(rule)
    options = _options(rule)
    if not options and (any(k in rule for k in ("properties","fields","required_fields"))
                        or isinstance(rule.get("required"), (list,dict))):
        options = ["object"]
    elif not options and "items" in rule:
        options = ["array"]
    if options and not any(k in _TYPES and isinstance(value, _TYPES[k])
                           and not (k in ("integer", "number") and type(value) is bool) for k in options):
        return [f"{loc}: expected {options}"]
    issues = []
    if isinstance(rule.get("enum"), list) and not any(
            value == elem and isinstance(value, bool) == isinstance(elem, bool) for elem in rule["enum"]):
        issues.append(f"{loc}: not in enum")
    if "const" in rule and value != rule["const"]:
        issues.append(f"{loc}: const mismatch")
    if isinstance(value, float) and not math.isfinite(value):
        issues.append(f"{loc}: non-finite number")
    if isinstance(value, str) and (_target(rule) and _target(rule) != value):
        issues.append(f"{loc}: expected path {_target(rule)}")
    if isinstance(value, dict):
        nested, required = _schema(rule)
        for key, sub in nested.items():
            if key in required and (key not in value or (
                    (value[key] is None or isinstance(value[key], str) and not value[key].strip())
                    and not (value[key] is None and ("null" in _options(sub) or sub.get("nullable") is True)))):
                issues.append(f"{loc}/{key}: 未填或无法确定字段")
            elif key in value:
                issues.extend(validate(value[key], sub, f"{loc}/{key}"))
        if rule.get("additionalProperties") is False:
            issues.extend(f"{loc}/{key}: extra field" for key in sorted(value.keys() - nested.keys()))
    if isinstance(value, list):
        if _targets(rule) and value != _targets(rule):
            issues.append(f"{loc}: 路径数组与契约指定的文件或顺序不符")
        if rule.get("uniqueItems") is True:
            keys = {json.dumps(v, sort_keys=True, ensure_ascii=False) for v in value}
            if len(keys) != len(value):
                issues.append(f"{loc}: duplicate array items")
        for i, elem in enumerate(value):
            issues.extend(validate(elem, rule.get("items"), f"{loc}/{i}"))
    for obj, lower, upper in ((str, "minLength", "maxLength"), (list, "minItems", "maxItems"),
                              ((int, float), "minimum", "maximum")):
        if isinstance(value, obj):
            x = len(value) if isinstance(value, (list, str)) else value
            if lower in rule and x < rule[lower] or upper in rule and x > rule[upper]:
                issues.append(f"{loc}: outside allowed range")
    return issues


def pointer(data, path):
    if path == "":
        return data
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError(f"invalid JSON pointer {path}")
    for key in path[1:].split("/"):
        key = key.replace("~1", "/").replace("~0", "~")
        if isinstance(data, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", key):
                raise ValueError("invalid array index")
            data = data[int(key)]
        else:
            data = data[key]
    return data


def bind(template, state, out):
    """Resolve typed values, relative artifact paths and prose slots without evaluating code."""
    def locate(name):
        file = local(out, name)
        if not file.is_file():
            raise FileNotFoundError(f"missing artifact: {name}")
        return file

    if isinstance(template, dict):
        if set(template) == {"$from"}:
            return pointer(state, template["$from"])
        if set(template) == {"$file"}:
            path = locate(template["$file"])
            return path.relative_to(out.parent.resolve()).as_posix()
        if set(template) == {"$json", "pointer"}:
            return pointer(read_json(locate(template["$json"])), template["pointer"])
        if set(template) == {"$column", "used_by"}:
            field = template["$column"]
            selected = read_json(locate("lineage.json"))[template["used_by"]]["used"]
            with locate("clean.csv").open(encoding="utf-8-sig", newline="") as stream:
                lookup = {int(r["_row"]): r[field] for r in csv.DictReader(stream)}
            return [lookup[i] if lookup[i] != "" else None for i in selected]
        return {k: bind(v, state, out) for k,v in template.items()}
    if isinstance(template, list):
        return [bind(v, state, out) for v in template]
    if isinstance(template, str):
        def render(match):
            v = pointer(state, match.group(1))
            if v is None or isinstance(v, (dict, list)):
                raise ValueError("report slot needs a measured scalar " + match.group(1))
            return format(v, ".6g") if isinstance(v, float) else str(v)
        return re.sub(r"\{\{(/[^{}]*)\}\}", render, template)
    return template


def _key(name):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_",
                  re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower()).strip("_")


_ASSETS = {
    "report.md":"report report_md analysis_report final_report markdown_report analysis 报告 分析报告",
    "audit.json":"audit audit_log log run_log 审计 运行记录",
    "requirements.json":"requirements checklist",
    "quality.json":"quality quality_report data_quality quality_checks 质量报告",
    "clean.csv":"clean cleaned cleaned_data clean_data cleaned_csv cleaned_table clean_table dataset 清洗表 清洗数据",
    "changes.csv":"changes change_log changelog change_records 变更记录",
    "summary.csv":"summary summary_table summary_statistics summary_stats descriptive_stats 描述统计 汇总表",
    "raw.csv":"raw raw_data 原始表",
    "mapping.csv":"mapping field_mapping 字段映射",
    "statistics.json":"statistics stats statistical_results analysis_results results 统计结果",
    "lineage.json":"lineage provenance row_lineage 血缘",
    "crosscheck.json":"crosscheck cross_check reconciliation",
    "checks.csv":"checks validation validation_checks 复算",
    "sql_checks.json":"sql_checks",
    "figure_checks.json":"figure_checks",
    "report_checks.json":"report_checks",
    "chart_reasons.json":"chart_reasons",
    "joined.csv":"joined joined_data joined_table",
    "joins.json":"joins join_report",
    "join_lineage.csv":"join_lineage",
    "transforms.json":"transforms",
    "pair_checks.csv":"pair_checks",
    "queries.json":"queries",
    "plan.json":"plan",
    "scripts/flow.py":"code script analysis_script",
}
_ALIASES = {key:source for source,names in _ASSETS.items() for key in names.split()}
_CHART = {"figure","fig","chart","plot","image","visualization","图表","图","散点图","箱线图"}
_CHARTS = {"figures","plots","charts","figure_paths","chart_paths","plot_paths","图表列表"}
_CHART_TYPES = {
    "correlation_heatmap":"heatmap", "corr_heatmap":"heatmap", "相关热图":"heatmap",
    "grouped_bar":"grouped_bar", "均值柱图":"grouped_bar", "paired_slope":"paired_slope",
    "配对坡度图":"paired_slope", "scatter_fit":"scatter_fit", "regression_plot":"scatter_fit",
    "fit_plot":"scatter_fit", "拟合图":"scatter_fit", "forest":"forest", "森林图":"forest",
    "heatmap":"heatmap","histogram":"hist","boxplot":"box","散点图":"scatter","箱线图":"box",
    **{k:k for k in ("hist","box","line","scatter","mean","bar")}
}


def _chart_type(name):
    # Match the complete compound name before its parts (scatter_fit vs scatter).
    padded = "_" + name + "_"
    return next((kind for k,kind in _CHART_TYPES.items() if "_"+k+"_" in padded), None)


# Aliases only resolve keys actually present in a measured statistical record.
_STAT_KEYS = {
    "p_value":"p", "pvalue":"p", "holm_p":"p_holm", "bh_p":"p_bh", "effect_size":"effect",
    "confidence_interval":"ci", "correlation_coefficient":"r", "corr":"r", "相关系数":"r",
    "or":"odds_ratio", "rr":"risk_ratio", "rd":"risk_difference",
    "or_ci":"odds_ratio_ci", "rr_ci":"risk_ratio_ci", "rd_ci":"risk_difference_ci",
    "beta":"slope", "beta_ci":"slope_ci", "r_squared":"r2", "cramer_v":"cramers_v",
    "adjusted_r_squared":"adjusted_r2", "correlation_ci":"ci", "r_ci":"ci",
    "n_pairs":"n", "pair_count":"n", "paired_n":"n", "n_complete":"n",
}
_STATS = {
    "correlations":("correlation","corr","pearson","spearman"),
    "regressions":("regression","linear_regression","ols"),
    "tests":("test","fisher","chi2","welch","student","mannwhitney","anova","kruskal","paired_t","wilcoxon")
}
_METHOD_OBJECTS = {name for names in _STATS.values() for name in names}
_SCALARS = {
    "correlations":set("r r_ci correlation_coefficient 相关系数 n_pairs pair_count paired_n n_complete".split()),
    "regressions":set("r2 adjusted_r2 rmse mae coefficients coefficient_table slope slope_ci intercept residual_df residual_sd".split()),
    "tests":set("odds_ratio risk_ratio risk_difference odds_ratio_ci risk_ratio_ci risk_difference_ci cramers_v "
                "statistic effect effect_name mean_difference levene_median_p".split())
}
_COMMON = set("p p_bh p_holm reject_bh reject_holm family family_size ci ci_method ci_for "
              "method_reason diagnostics sensitivity permutation".split())
_QUALITY = {
    "rows_in":"input_rows raw_rows original_rows rows_before n_input n_raw original_count 原始行数",
    "rows_out":"retained retained_rows kept kept_rows cleaned_rows rows_after row_count n_rows n_clean n_retained final_rows 保留行数",
    "dropped":"dropped_rows removed_rows rows_removed 剔除行数",
    "duplicate_rows":"duplicates duplicate_count 重复行数",
}
_QNAMES = {name:k for k,v in _QUALITY.items() for name in v.split()}
_METRICS = {
    "mean":"average avg 均值 平均值", "sd":"std stdev stddev std_dev standard_deviation 标准差",
    "n":"valid_n n_valid sample_size valid_count 有效数", "median":"中位数",
    "min":"minimum 最小值", "max":"maximum 最大值", "missing":"n_missing missing_count 缺失数",
    "se":"standard_error", "q1":"", "q3":"", "iqr":""
}
_METRIC = {name:k for k,v in _METRICS.items() for name in [k, *v.split()]}


def _asset_key(name):
    return re.sub(r"_(?:path|file|filename|uri)$", "", _key(name))


class _Fill:
    """Use unique semantic matches. Ambiguity is a request for a review binding."""
    def __init__(self, state, spec, review, out, copies):
        self.state, self.out, self.copies = state, out, copies
        self.summary = state.get("summary", [])
        self.overall = [r for r in self.summary if not r.get("group") and r.get("status","ok") == "ok"]
        self.stats = state.get("statistics", {})
        self.stat_ids = {id(rec) for family in _STATS for rec in self.stats.get(family, [])}
        self.figures = state.get("figures", [])
        self.declared = list(_file_specs(spec))
        self.files = review.get("files", {})
        self.prefix = out.name + "/"
        self.problems = []

    def artifact(self, name, target=None):
        key = _asset_key(name)
        suffix = Path(target).suffix.lower() if target else ""
        if target:
            if target in self.files:
                return self.files[target]
            if target.startswith(self.prefix):
                return target[len(self.prefix):]
            if target in _ASSETS or target in self.state.get("artifacts", {}):
                return target
            if local(self.out, "extra/" + target).is_file():
                return "extra/" + target
            exact = [p for f in self.figures for k,p in f.items()
                     if k in ("png","svg","data","geometry") and (p == target or Path(p).name == Path(target).name)]
            if len(exact) == 1:
                return exact[0]
        stem = _asset_key(Path(target).stem) if target else ""
        for candidate in (key, stem):
            path = _ALIASES.get(candidate)
            if not path and candidate.endswith(("_csv","_md","_json")):
                path = _ALIASES.get(candidate.rsplit("_", 1)[0])
            if path and (not suffix or Path(path).suffix == suffix):
                return path
        extension = suffix.lstrip(".") or ("svg" if key.endswith("_svg") else "png")
        kind = _chart_type(key) or _chart_type(stem)
        chart = kind or any(re.sub(r"_(png|svg)$","",k) in _CHART | _CHARTS for k in (key,stem))
        options = [f for f in self.figures if kind is None or f.get("type") == kind]
        if kind == "forest":
            label = "_" + key + "_" + stem + "_"
            effects = {code for code,full in (("or","odds_ratio"),("rd","risk_difference"))
                       if "_"+code+"_" in label or "_"+full+"_" in label}
            if effects:
                def same_effect(fig):
                    geom = read_json(local(self.out, fig["geometry"]))
                    effect = geom.get("spec",{}).get("effect")
                    return len(effects) == 1 and effect in effects
                options = [f for f in options if same_effect(f)]
        if chart and extension in ("png", "svg") and len(options) == 1:
            if not suffix and not key.endswith("_png") and "png" not in options[0]:
                return options[0].get("svg")
            return options[0].get(extension)
        return None

    def deliver(self, name, target, existing=None):
        if target == "result.json":
            return target
        local(self.out.parent, target)
        origin = self.files.get(target)
        if origin is None and isinstance(existing, str) and existing.startswith(self.prefix):
            origin = existing[len(self.prefix):]
        if origin is None:
            origin = self.artifact(name, target)
        if not origin and target in self.copies.requested:
            return target
        if not origin:
            raise ValueError(f"无法唯一对应 {target}，可在 review.files 中指定本轮实际文件")
        self.copies.copy(target, origin)
        return target

    def statistic(self, key, rule):
        """Select a single record by family, method or ID, never by position."""
        scalar = _STAT_KEYS.get(key, key)
        for family, aliases in _STATS.items():
            rows = self.stats.get(family, [])
            for alias in aliases:
                if key == alias or key.startswith(alias + "_"):
                    if alias not in ("test","regression","linear_regression","correlation","corr"):
                        rows = [r for r in rows if _key(str(r.get("method",""))) == alias]
                    if len(rows) != 1:
                        return None
                    if key == alias:
                        if family == "correlations" and not ("object" in _options(rule) or fields_of(rule)):
                            return rows[0].get("r")
                        return rows[0]
                    item = key[len(alias)+1:]
                    if family == "correlations" and item == "coefficient":
                        return rows[0].get("r")
                    return rows[0].get(_STAT_KEYS.get(item,item))
            for record in rows:
                code = _key(str(record.get("id","")))
                if code and key.startswith(code + "_"):
                    item = key[len(code)+1:]
                    return record.get(_STAT_KEYS.get(item,item))
            if scalar in _SCALARS[family] or key in _SCALARS[family]:
                return rows[0].get(scalar) if len(rows) == 1 else None
        if scalar in _COMMON:
            # v2 gave unqualified test statistics priority. Scoped fields avoid ambiguity.
            rows = self.stats.get("tests") or self.stats.get("correlations") or self.stats.get("regressions",[])
            return rows[0].get(scalar) if len(rows) == 1 else None
        return _NONE

    def metric(self, name, scope=None):
        matches = []
        for row in self.overall if scope is None else [scope]:
            labels = {_key(str(row[k])) for k in ("field","unit") if row.get(k)}
            for alias, metric in _METRIC.items():
                if name == alias or any(name in (alias+"_"+k, k+"_"+alias) for k in labels):
                    matches.append(row.get(metric))
                    break
        return matches[0] if len(matches) == 1 else None

    def semantic(self, name, rule, row=None):
        key = _key(name)
        options = _options(rule)
        s = self.state
        if row is not None:
            if name in row:
                value = row[name]
                if name == "group" and "string" in options and isinstance(value, dict) and len(value) == 1:
                    return next(iter(value.values()))
                return value
            if isinstance(row.get("group"), dict) and name in row["group"]:
                return row["group"][name]
            if key in ("path", "file", "chart", "figure") and (row.get("png") or row.get("svg")):
                return row.get("png") or row["svg"]
            if key in ("chart_type","figure_type") and "type" in row:
                return row["type"]
            if key in _STAT_KEYS:
                return row.get(_STAT_KEYS[key])
            return self.metric(key, row)
        if key == "chart_reasons":
            reasons = s.get("chart_reasons") or s.get("main_results",{}).get(key)
            if not reasons:
                return None
            return [dict(r,geometry=self.prefix+r["geometry"]) if r.get("geometry") and
                    not r["geometry"].startswith(self.prefix) else r for r in reasons]
        if key == "report_checks" and ("object" in options or fields_of(rule)):
            proof = read_json(local(self.out,"report_checks.json"))
            # The proof sidecar is relative to this run. Qualify references when moving them into result.json.
            if "verified" in proof:
                proof["verified"] = [self.prefix + p for p in proof["verified"]]
            if "finding_pointers" in proof:
                proof["finding_pointers"] = [self.prefix + "audit.json#" + p for p in proof["finding_pointers"]]
            return proof
        if key in _CHARTS:
            if not self.figures:
                return None
            data = [{k:self.prefix + v if k in ("png","svg","data","geometry") else v for k,v in fig.items()}
                    for fig in self.figures]
            sub = _rule(rule.get("items"))
            if key == "figures" and not sub or _kind(sub.get("type")) == "object" or fields_of(sub):
                return data
            return [f.get("png") or f["svg"] for f in data]
        if key in ("summary","summaries","summary_stats","summary_statistics","descriptive_statistics","描述统计"):
            if "object" in options or fields_of(rule):
                return self.overall[0] if len(self.overall) == 1 else None
            return self.summary or None
        if key in ("groups","by_group","group_stats","group_summary","group_summaries","分组统计"):
            return [r for r in self.summary if r.get("group")] or None
        if key in ("statistical_results","stats","statistics"):
            return self.summary if "array" in options else self.stats
        if key in ("results","analysis_results","analysis","main_results","主要结果"):
            return self.summary if "array" in options else s.get("main_results")
        if key in ("limitations","uncertainty","uncertainties","warnings","局限性"):
            return s.get("uncertainty")
        if key in ("findings","key_findings","conclusions","主要发现"):
            return s.get("findings") or None
        if key in ("quality","data_quality","quality_report","质量报告"):
            return s.get("quality") or None
        if key in ("checks","requirements","joins") and ("array" in options or "object" in options):
            return s.get(key)
        if key in ("queries","query_results","query_paths","query_files"):
            rows = s.get("main_results",{}).get("queries",[])
            if key in ("query_paths","query_files") or _path_rule(_rule(rule.get("items"))):
                return [q["file"] for q in rows if q.get("file")] or None
            return rows or None
        if key in ("crosscheck","reconciliation"):
            return s.get("crosscheck")
        if key in ("evidence","证据") and not fields_of(rule):
            return s.get("sources") if "array" in options else s.get("artifacts")
        if key in ("tests","test_results","regressions","correlations","counts"):
            return self.stats.get("tests" if key == "test_results" else key) or None
        qa = s.get("quality", {})
        qname = _QNAMES.get(key, key)
        if qname in qa:
            return qa[qname]
        stat = self.statistic(key, rule)
        if stat is not _NONE:
            return stat
        pairs = self.stats.get("correlations", [])
        if key in ("rows","used_rows","source_rows","row_ids","sample_ids","样本编号"):
            ref = pairs[0] if len(pairs) == 1 else self.overall[0] if not pairs and len(self.overall) == 1 else None
            if not ref:
                return None
            if key in ("sample_ids","样本编号"):
                with local(self.out,"clean.csv").open(encoding="utf-8-sig", newline="") as stream:
                    headers = next(csv.reader(stream))
                ids = [h for h in headers if _key(h) in ("sample_id", "sample", "样本编号")]
                if len(ids) != 1:
                    return None
                return bind({"$column":ids[0],"used_by":ref["id"]},s,self.out)
            return bind({"$json":"lineage.json","pointer":"/"+ref["id"]+"/used"},s,self.out)
        if key == "unit" and len(self.overall) == 1:
            return self.overall[0].get("unit")
        if key == "title":
            return s.get("title")
        return self.metric(key)

    def resolve(self, name, rule, supplied=_NONE, row=None, explicit=False, member=False):
        rule = _rule(rule)
        target = _target(rule)
        options = _options(rule)
        nested, required = _schema(rule)
        value = supplied
        if explicit and value is None:
            return None
        array = "array" in options or "items" in rule
        matches = [t for k,t in self.declared if k == name and k] if row is None and not member else []
        fixed = _targets(rule)
        sub = _rule(rule.get("items"))
        path_array = array and (_path_rule(sub) or "string" in _options(sub) or not sub)
        if not fixed and (path_array or not options and not nested and (len(matches) > 1 or _key(name) in _CHARTS)):
            fixed = matches
        if fixed:
            if explicit and (not isinstance(value,list) or len(value) != len(fixed)):
                raise ValueError("手工文件数组长度与指定目标数量不一致")
            targets = []
            for i, dest in enumerate(fixed):
                try:
                    targets.append(self.deliver(name, dest, value[i] if explicit else None))
                except Exception as exc:
                    self.problems.append(f"{name}/{i} ({dest}): {exc}")
                    targets.append(None)
            return targets
        if not explicit and name == "sources" and isinstance(value, list) and _path_rule(_rule(rule.get("items"))):
            value = [self.prefix + "snapshot/" + item["path"] for item in value]
        if not explicit and name == "artifacts" and isinstance(value,dict) and "array" in options:
            value = list(value.values())
        expects_file = _path_rule(rule) or "string" in options and _asset_key(name) in _ALIASES
        if not target and not array and "object" not in options:
            if len(matches) == 1 and (not options or "string" in options or expects_file):
                target = matches[0]
            elif len(matches) > 1 and expects_file:
                raise ValueError("同名文件要求有多个目标，需数组或显式映射")
        if target:
            return self.deliver(name, target, value)
        if value is _NONE and (row is not None or not expects_file):
            value = self.semantic(name, rule, row)
        if value is _NONE or value is None:
            auto_file = expects_file or not (_key(name) in _METRIC or
                        re.match(r"^(?:mean|average|avg)_",_key(name)) and not _key(name).endswith(("_path","_plot","_chart")))
            if auto_file and not nested and row is None and not array and not any(k in options for k in ("object","number","integer")):
                path = self.artifact(name)
                if path:
                    aliases = [t for k,t in self.declared if t and self.artifact(k,t) == path]
                    if len(aliases) == 1:
                        return self.deliver(name, aliases[0])
                    return bind({"$file":path}, self.state, self.out)
            value = None
        if nested and (value is None or isinstance(value, dict)):
            obj = value or {}
            # Keep inferential aliases on the same test or model, including inside arrays.
            statistical = id(value) in self.stat_ids or _key(name) in _METHOD_OBJECTS
            scoped = obj if row is not None or statistical else None
            result = {}
            for key, sub in nested.items():
                given = obj.get(key, _NONE) if scoped is None else _NONE
                before = len(self.problems)
                try:
                    v = self.resolve(key, sub, given, scoped, explicit and key in obj)
                except Exception as exc:
                    if key in required or explicit and key in obj:
                        self.problems.append(f"{name}/{key}: {exc}")
                    v = None
                if key not in required and not (explicit and key in obj) and (
                        len(self.problems) > before or v is None or validate(v,sub,key)):
                    del self.problems[before:]
                    continue
                if (key in required and v is None and key not in obj
                        and ("null" in _options(sub) or sub.get("nullable") is True)):
                    self.problems.append(f"{name}/{key}: 未确定的必填项不能自动用 null 代替")
                if v is not None or key in required:
                    result[key] = v
            if explicit and row is None:
                result.update({k:v for k,v in obj.items() if k not in result})
            return result or None
        if isinstance(value, list) and rule.get("items"):
            sub = _rule(rule["items"])
            return [self.resolve(name, sub, v, v if isinstance(v, dict) else None, explicit, member=True)
                    for v in value]
        return value


def _clean(value, loc, errors):
    if isinstance(value, dict):
        return {k:_clean(v, f"{loc}/{k}", errors) for k,v in value.items()}
    if isinstance(value, list):
        return [_clean(v, f"{loc}/{i}", errors) for i,v in enumerate(value)]
    if isinstance(value, float) and not math.isfinite(value):
        errors.append(f"{loc}: non-finite number")
        return None
    if isinstance(value,str) and re.match(r"^(?:[a-zA-Z]:[/\\]|[/\\]|file://)", value):
        errors.append(f"{loc}: 禁止绝对路径")
        return None
    return value


def _preflight(result, spec, out, pending):
    issues, checked = [], set()
    if not isinstance(result, dict):
        return ["result.json 必须是对象"]
    root = {"fields":spec} if isinstance(spec, list) else spec
    if result.get("case_id") is None or result.get("case_id") == "":
        issues.append("case_id 缺失")
    if not fields_of(spec) and not required_files(spec):
        issues.append("未识别 output_contract 的字段，请对照原文检查。")
    issues.extend(validate(result, root, "$"))
    _clean(result, "$", issues)

    def check(path, label, source=False):
        if not isinstance(path, str) or not path.strip():
            issues.append(f"{label}: 应为非空路径")
            return
        if pending and path == "result.json":
            return
        if (path,source) in checked:
            return
        checked.add((path,source))
        try:
            if source and not path.startswith(out.name + "/"):
                # Input metadata uses paths relative to the frozen snapshot.
                file = local(out / "snapshot", path)
                if not file.is_file():
                    raise ValueError("缺少输入快照")
            else:
                if re.match(r"^run-\d+/", path) and not path.startswith(out.name + "/"):
                    raise ValueError("引用了其他运行轮次")
                probe(local(out.parent, path))
        except Exception as exc:
            issues.append(f"{label} ({path}): {exc}")

    def walk(x, rule, loc):
        if isinstance(x, dict):
            children = fields_of(rule)
            for k,v in x.items():
                walk(v, children.get(k, {}), loc + "/" + k)
        elif isinstance(x, list):
            item = _rule(rule.get("items"))
            for i,v in enumerate(x):
                walk(v, item, f"{loc}/{i}")
        elif x is not None:
            source = bool(re.search(r"/(?:sources|queries|evidence)/\d+/path$|/crosscheck/other/path$", loc))
            if re.search(r"/report_checks/(?:verified|finding_pointers)/\d+$",loc) and isinstance(x,str):
                check(x.partition("#")[0],loc)
                return
            if re.search(r"/(?:issues|exceptions|uncertainty|limitations|findings)(/\d+)?$", loc) and not _path_rule(rule):
                return
            if source or _path_rule(rule) or (isinstance(x,str) and (
                x.startswith("run-") and "/" in x or
                re.search(r"/(?:file|path|filename|[^/]+_(?:path|file|filename))$", loc, re.I)
                or _FILE.search(x) and not re.search(r"\s", x)
            )):
                check(x, loc, source)

    walk(result, _rule(root), "$")
    for filename in required_files(spec):
        check(filename, "required_files")
    index = local(out, Copies.registry)
    if index.exists():
        for name, record in read_json(index).items():
            check(name, "delivery.json")
            path = local(out.parent, name)
            if not path.is_file() or digest(path) != record["sha256"]:
                issues.append(f"{name}: 已登记的交付副本缺失或内容变化")
    return list(dict.fromkeys(issues))


def preflight(result, spec, out):
    """Read-only check including nested path values and independent required_files."""
    try:
        return _preflight(result, spec, out, False)
    except Exception as exc:
        return [f"预检失败 {type(exc).__name__}: {exc}"]


def _mapped(status, rule, review):
    explicit = review.get("status_map", {})
    choices = {"complete":("complete","completed","ok","success","succeeded","done","完成","成功"),
               "partial":("partial","incomplete","partial_success","needs_review","部分完成","未完成"),
               "failed":("failed","failure","error","失败")}
    enum = rule.get("enum", [])
    if isinstance(explicit, dict) and status in explicit:
        value = explicit[status]
        if not isinstance(value, str) or not value.strip() or len(set(explicit.values())) != len(explicit):
            raise ValueError("status_map 应使用互不重复的非空字符串")
        if any(str(value).lower() in labels for key,labels in choices.items() if key != status):
            raise ValueError("status_map 不能改变状态含义")
        return value
    return next((item for item in enum if str(item).lower() in choices[status]), status)


def assemble(state, spec, review, out, checkpoint=False):
    """Return (root result, contract issues, internal status). Checkpoints do not publish copies."""
    fields, required = _schema(spec)
    strict = isinstance(spec, dict) and spec.get("additionalProperties") is False
    problems = []
    pending = [*state.get("errors", []), *state.get("exceptions", []), *review.get("unresolved", [])]
    if review.get("confirmed") is not True or checkpoint:
        problems.append("尚未复核题意、口径、证据和产物。")
    result = {k:state.get(k) for k in ("case_id","status","sources","uncertainty","change_records",
                                        "main_results","artifacts")
              if not strict or k in fields or k == "case_id"}
    if not strict or "audit" in fields:
        result["audit"] = out.name + "/audit.json"
    if not checkpoint:
        try:
            copies = Copies(out)
            mapper = _Fill(state,spec,review,out,copies)
            values = review.get("values", {})
            if not isinstance(values, dict) or not isinstance(mapper.files, dict):
                raise TypeError("review.values 和 review.files 必须为对象")
            for key in dict.fromkeys([*fields,*values]):
                if not key.strip():
                    problems.append("契约字段名不能为空")
                    continue
                if key in ("issues","exceptions") and key not in values:
                    continue
                if key in ("case_id","status"):
                    if key in values:
                        problems.append(f"不可覆盖 {key}")
                    continue
                try:
                    rule = fields.get(key, {})
                    if key in values:
                        supplied = bind(values[key],state,out)
                    elif key in result and not (_path_rule(rule) and not isinstance(result[key],str)):
                        supplied = result[key]
                    else:
                        supplied = _NONE
                    before = len(mapper.problems)
                    v = mapper.resolve(key,rule,supplied,explicit=key in values)
                    if key not in required and key not in values and (
                            len(mapper.problems)>before or v is None or validate(v,rule,key)):
                        del mapper.problems[before:]
                        result.pop(key,None)
                        continue
                    if v is None and key in required and supplied is _NONE and "null" in _options(rule):
                        problems.append(f"{key}: 无法确定，可复核后显式说明空值依据")
                    if v is not None or key in required or key in values:
                        result[key] = v
                except Exception as exc:
                    if key in required or key in values:
                        result[key] = None
                        problems.append(f"{key}: {type(exc).__name__}: {exc}")
            for name, filename in [*mapper.declared, *(("",p) for p in mapper.files)]:
                try:
                    if filename not in copies.requested:
                        mapper.deliver(name, filename, result.get(name))
                except Exception as exc:
                    problems.append(f"required_files ({filename}): {exc}")
            problems.extend(mapper.problems)
            copies.save()
        except Exception as exc:
            problems.append(f"契约适配 {type(exc).__name__}: {exc}")
    result = _clean(result, "$", problems)

    def finalize():
        status = ("partial" if state.get("steps_ok") else "failed") if problems or pending else "complete"
        if "status" in result:
            try:
                result["status"] = _mapped(status, fields.get("status",{}), review)
            except Exception as exc:
                problems.append(str(exc))
                status = "partial" if status == "complete" else status
                result["status"] = status
        for k in ("issues","exceptions"):
            if (not strict or k in fields) and (not isinstance(review.get("values"),dict) or k not in review["values"]):
                notes = list(dict.fromkeys([*pending,*problems]))
                if _kind(fields.get(k,{}).get("type")) == "string":
                    result[k] = "。".join(notes) or "未记录未决问题。"
                else:
                    result[k] = notes
        return status

    status = finalize()
    if not checkpoint:
        try:
            problems.extend(_preflight(result, spec, out, True))
        except Exception as exc:
            problems.append(f"预检失败 {type(exc).__name__}: {exc}")
        problems = list(dict.fromkeys(problems))
        status = finalize()
    return result, problems, status
