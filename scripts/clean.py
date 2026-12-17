"""Loss-aware field projection, screening and attrition audit. Python >= 3.9."""
import csv
import json
import math
import re
import statistics
from collections import defaultdict
from decimal import Decimal
from sources import prepare
import clean_ops as ops


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _strings(items, label):
    _check(isinstance(items, list) and all(isinstance(x, str) for x in items),
           f"{label} must be a list of strings")
    _check(len(items) == len(set(items)), f"Repeated value in {label}")
    return items


def _rules(headers, plan):
    _check(headers and all(h.strip() for h in _strings(headers, "headers")), "Empty column name")
    options = plan.get("clean", {})
    fields = plan.get("fields", {})
    _check(isinstance(options, dict) and isinstance(fields, dict), "clean and fields must be objects")
    cfg = dict(missing=[], missing_codes={}, trim=False, key=[], duplicates="keep", invalid="flag",
               drop_missing=[], iqr=1.5, outliers=[], filters=[])
    _check(not options.keys() - cfg.keys(), f"Unknown clean option: {options.keys() - cfg.keys()}")
    cfg.update(options)
    _check(cfg["duplicates"] in ("keep","drop_exact","key_first","key_last","drop_conflicts"),
           "Bad clean.duplicates")
    _check(cfg["duplicates"] in ("keep","drop_exact") or cfg["key"], "Key-based deduplication requires clean.key")
    for key in ("outliers","filters"):
        _check(isinstance(cfg[key], list) and all(isinstance(x,dict) for x in cfg[key]),
               f"clean.{key} must be an array of objects")
    _check(cfg["invalid"] in ("flag", "null", "drop"), "Bad clean.invalid")
    _check(isinstance(cfg["trim"], bool), "clean.trim must be boolean")
    k = cfg["iqr"]
    _check(k is None or type(k) in (int, float) and math.isfinite(k) and k > 0,
           "clean.iqr must be positive or null")
    _strings(cfg["missing"], "clean.missing")
    by_source, derived = {}, {}
    for name, f in fields.items():
        _check(isinstance(name, str) and name.strip() and isinstance(f, dict), f"Invalid field {name}")
        if "derive" in f:
            _check(name != "_row" and f.get("type") == "number", f"{name}: derived fields require type number")
            _check(not set(f) - {"derive","type","unit","label","description","role","evidence"},
                   f"{name}: derived field takes derive and descriptive metadata only")
            derived[name] = f
            continue
        source = f.get("source", name)
        _check(source in headers, f"{name}: source column {source!r} absent")
        _check(source not in by_source, f"Source column {source!r} used twice")
        by_source[source] = (name, f)

    rules = {}
    numeric = {"min", "max", "scale", "offset"}
    units = {"convert","unit_field"}
    metadata = {"source", "type", "unit", "source_unit", "label", "role", "description", "evidence"}
    for h in headers:
        name, f = by_source.get(h, (h, {}))
        _check(name not in rules and name not in derived and name != "_row", f"Target collision or reserved name: {name}")
        extra = set(f) - metadata - numeric - units - {"missing","missing_codes","allowed","impute"}
        _check(not extra, f"{name}: unknown field options {extra}")
        r = {"type": "text", "missing": cfg["missing"], "missing_codes":cfg["missing_codes"], **f, "source": h}
        _strings(r["missing"], f"{name}.missing")
        _check(isinstance(r["missing_codes"],dict) and all(
            isinstance(k,str) and k and isinstance(v,str) and v.strip() for k,v in r["missing_codes"].items()),
            f"{name}.missing_codes must map non-empty strings to non-empty reasons")
        _check(r["type"] in ("number", "text"), f"{name}: invalid type")
        if r["type"] == "number":
            _check("allowed" not in r, f"{name}: allowed only for text")
            if units.intersection(r):
                _check(r.get("convert") == "auto" and r.get("unit") and not {"scale","offset"}.intersection(f),
                       f"{name}: auto conversion requires unit and no scale/offset")
                if "unit_field" in r:
                    _check(r["unit_field"] in headers and "source_unit" not in r,
                           f"{name}: unit_field must be a source column instead of source_unit")
                    r["unit_index"] = headers.index(r["unit_field"])
                else:
                    r["scale"],r["offset"] = ops.convert(r.get("source_unit"), r["unit"])
            elif r.get("source_unit") and r.get("unit") != r["source_unit"]:
                _check(r.get("unit") and ("scale" in f or "offset" in f),
                       f"{name}: specify target unit and conversion")
            r.setdefault("scale", 1)
            r.setdefault("offset", 0)
            for item in numeric.intersection(r):
                v = r[item]
                _check(type(v) in (int, float) and math.isfinite(v), f"{name}.{item}: invalid number")
            _check(r["scale"] != 0 and r.get("min", -math.inf) <= r.get("max", math.inf),
                   f"{name}: zero scale or inverted bounds")
        else:
            _check(not (numeric | units).intersection(f), f"{name}: numeric rule on text")
            if "allowed" in f:
                _check(_strings(f["allowed"], f"{name}.allowed") and "" not in f["allowed"],
                       f"{name}: empty allowed set or blank label")
        rules[name] = r
    for option, cols in (("key",rules), ("drop_missing",{**rules,**derived})):
        unknown = set(_strings(cfg[option], f"clean.{option}")) - cols.keys()
        _check(not unknown, f"Unknown clean.{option} columns: {unknown}")
    return cfg, rules, ops.order_derived(derived, rules)


def _quartile(values, p):
    x = (len(values) - 1) * p
    lo, hi = math.floor(x), math.ceil(x)
    w = x - lo
    return (1 - w) * values[lo] + w * values[hi]


def _distribution(values):
    xs = sorted(x for x in values if x is not None)
    if not xs:
        return {"n": 0}
    return dict(n=len(xs), min=xs[0], mean=statistics.mean(xs), q1=_quartile(xs, .25),
                median=_quartile(xs, .5), q3=_quartile(xs, .75), max=xs[-1])


def _number(text, rule):
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", text.strip()):
        raise ValueError("malformed")
    source = Decimal(text.strip())
    original = float(source)
    if not math.isfinite(original) or (source and not original):
        raise ValueError("out of float range")
    converted = source * Decimal(str(rule["scale"])) + Decimal(str(rule["offset"]))
    value = float(converted)
    if not math.isfinite(value) or (converted and not value):
        raise ValueError("out of float range")
    return original, value


def run(headers, rows, plan, out):
    """Return typed records with stable one-based source positions and a compact QA digest."""
    cfg, rules, derived = _rules(headers, plan)
    all_rules = {**rules, **derived}
    _check(not plan.get("joins") or hasattr(rows,"links"), "Call clean.prepare before clean.run for joins")
    nums = [name for name, f in rules.items() if f["type"] == "number"]
    before = {name: [] for name in nums}
    mixed = {name:defaultdict(list) for name,f in rules.items() if "unit_field" in f}
    with (out / "mapping.csv").open("w", encoding="utf-8", newline="") as stream:
        table = csv.writer(stream)
        table.writerow(["source", "field", "type", "source_unit", "unit", "rule_json"])
        for field, f in all_rules.items():
            table.writerow([f.get("source"), field, f["type"], f.get("source_unit"), f.get("unit"), _json(f)])

    records, repeated, bad_rows, stages, warnings = [], set(), set(), [], []
    warnings.extend(getattr(rows,"warnings",[]))
    errors = list(getattr(rows,"errors",[]))
    exclusions = getattr(rows,"exclusions",{})
    origins = getattr(rows,"origins",{})
    causes = {}
    missing_classes = {k:defaultdict(int) for k in rules}
    denominators = dict.fromkeys(rules,len(rows))
    transforms = dict(imputation={}, outliers=[], derived={}, filters=[])
    first, groups = {}, defaultdict(list)
    missing = dict.fromkeys(rules, 0)
    invalid = dict.fromkeys(rules, 0)
    malformed = missing_keys = key_conflicts = key_repeats = unit_errors = 0
    outliers, fences = {}, {}
    keys_to_drop = set()

    active_fields = dict(rules)

    def snapshot(stage, changed=False):
        previous = stages[-1]["rows"] if stages else len(rows)
        size = len(records)
        if stages and size == previous and not changed:
            counts = stages[-1]["missing"]
            dist = stages[-1]["distribution"]
        else:
            counts = {n: sum(r[n] is None for r in records) for n in active_fields}
            dist = {n: _distribution(r[n] for r in records) for n in nums}
        stages.append(dict(stage=stage, before=previous, rows=size, dropped=previous-size,
                           retention_rate=size/previous if previous else None, missing=counts,
                           missing_rate={n:v/size if size else None for n,v in counts.items()}, distribution=dist))

    with (out / "changes.csv").open("w", encoding="utf-8", newline="") as stream:
        table = csv.writer(stream)
        table.writerow(["_row", "field", "action", "before_json", "after_json", "reason"])

        def log(i, name, action, raw, new, reason):
            table.writerow([i, name, action, _json(raw), _json(new), reason])

        def drop(stage, remove, changed=False):
            nonlocal records
            kept = []
            for r in records:
                if remove(r):
                    log(r["_row"], "_row", "drop", r["_row"], None, stage)
                else:
                    kept.append(r)
            records = kept
            snapshot(stage, changed)

        for i, row in enumerate(rows, 1):
            _check(len(row) == len(headers), f"Row {i}: width mismatch")
            key = tuple(row)
            if key in first:
                repeated.add(i)
                log(i, "_row", "duplicate", i, i, f"same raw values as {first[key]}")
            else:
                first[key] = i
            rec = {"_row": i}
            for (name, rule), raw in zip(rules.items(), row):
                value = None if raw is None else str(raw)
                if value is not None and cfg["trim"]:
                    value = value.strip()
                if value in (None, "") or value in rule["missing"] or value in rule["missing_codes"]:
                    link = origins.get(rule["source"])
                    if link is not None and rows.links[i-1][link] is None:
                        reason = "join_unmatched"
                    elif value in (None,""):
                        reason = "null" if value is None else "blank"
                    else:
                        reason = rule["missing_codes"].get(value,"marker")
                    missing[name] += 1
                    causes[i,name] = reason
                    missing_classes[name][reason] += 1
                    log(i, name, "missing", raw, None, reason)
                    rec[name] = None
                    continue
                if rule["type"] == "number":
                    conversion = rule
                    reason = "parse and apply x * scale + offset"
                    if "unit_index" in rule:
                        unit = row[rule["unit_index"]]
                        try:
                            scale, offset = ops.convert(unit, rule["unit"])
                        except ValueError as exc:
                            invalid[name] += 1
                            unit_errors += 1
                            bad_rows.add(i)
                            causes[i,name] = "unit_error"
                            log(i,name,"unit_error",raw,None,str(exc))
                            rec[name] = None
                            continue
                        conversion = {"scale":scale, "offset":offset}
                        reason = f"{unit} -> {rule['unit']}, x * {scale} + {offset}"
                    try:
                        original, value = _number(value, conversion)
                    except (ValueError, ArithmeticError):
                        invalid[name] += 1
                        malformed += 1
                        bad_rows.add(i)
                        causes[i,name] = "parse_error"
                        log(i, name, "parse_error", raw, None, "not a finite representable number")
                        rec[name] = None
                        continue
                    if name in mixed:
                        mixed[name][unit].append(original)
                    else:
                        before[name].append(original)
                    log(i, name, "number", raw, value, reason)
                    bad = not (rule.get("min", -math.inf) <= value <= rule.get("max", math.inf))
                else:
                    if raw != value:
                        log(i, name, "text", raw, value, "string conversion or trim")
                    bad = "allowed" in rule and value not in rule["allowed"]
                if bad:
                    invalid[name] += 1
                    bad_rows.add(i)
                    new = None if cfg["invalid"] == "null" else value
                    if new is None:
                        causes[i,name] = "invalid"
                    log(i, name, "invalid", value, new, "outside bounds or labels: " + cfg["invalid"])
                    value = new
                rec[name] = value
            records.append(rec)
            if cfg["key"] and i not in exclusions:
                group = tuple(rec[n] for n in cfg["key"])
                if None in group:
                    missing_keys += 1
                    log(i, "_row", "key_missing", group, group, "excluded from key comparison")
                else:
                    groups[group].append(i)
        for group, ids in groups.items():
            if len(ids) < 2:
                continue
            key_repeats += 1
            different = any(tuple(rows[j-1]) != tuple(rows[ids[0]-1]) for j in ids[1:])
            key_conflicts += int(different)
            if cfg["duplicates"] == "key_first":
                keys_to_drop.update(ids[1:])
            elif cfg["duplicates"] == "key_last":
                keys_to_drop.update(ids[:-1])
            elif cfg["duplicates"] == "drop_conflicts":
                keys_to_drop.update(ids if different else ids[1:])
            for j in ids:
                log(j, "_row", "key_conflict" if different else "key_repeat", group, group,
                    f"first record {ids[0]}, group size {len(ids)}")
        snapshot("typed")
        for step in getattr(rows,"steps",[]):
            drop(step["id"],lambda r:exclusions.get(r["_row"]) == step["id"])
        if cfg["duplicates"] in ("keep","drop_exact"):
            drop("drop_exact", lambda r:cfg["duplicates"]=="drop_exact" and r["_row"] in repeated)
        else:
            drop(cfg["duplicates"], lambda r:r["_row"] in keys_to_drop)
        drop("drop_invalid", lambda r:cfg["invalid"]=="drop" and r["_row"] in bad_rows)

        def apply_outliers(after_derive):
            for pos,spec in enumerate(cfg["outliers"],1):
                name = spec.get("field")
                if (name in derived) != after_derive:
                    continue
                if after_derive and spec.get("action") in ("null","clip"):
                    _check(not any(name in f["derive"]["args"] for f in derived.values()),
                           f"{name}: changing a derived input after dependent calculations is not allowed")
                result, drops = ops.screen(spec,active_fields,records,log,errors,causes,_distribution)
                transforms["outliers"].append(dict(index=pos, **result))
                drop(f"outlier_{pos}",lambda r:r["_row"] in drops,result["action"] in ("null","clip"))

        apply_outliers(False)
        for name, f in rules.items():
            if "impute" in f:
                _check(name not in cfg["key"], f"{name}: cannot impute a primary key")
                result = ops.impute(name,rules,records,causes,log,errors)
                transforms["imputation"][name] = result
                snapshot("impute_"+name,changed=bool(result["filled"]))
        for name,f in derived.items():
            result = ops.derive(name, f["derive"], records, log, warnings)
            transforms["derived"][name] = result
            missing[name] = result["missing_inputs"]
            invalid[name] = result["undefined"]
            denominators[name] = len(records)
            active_fields[name] = f
            nums.append(name)
        if derived:
            snapshot("derive",changed=True)
        apply_outliers(True)
        drop("drop_missing",lambda r:any(r[n] is None for n in cfg["drop_missing"]))
        for index,spec in enumerate(cfg["filters"],1):
            keep = ops.make_filter(spec,all_rules)
            stage = f"filter_{index}"
            drop(stage,lambda r:not keep(r))
            transforms["filters"].append(dict(stage=stage,rule=spec,before=stages[-1]["before"],
                                              rows=len(records), dropped=stages[-1]["dropped"]))

        if cfg["iqr"] is not None:
            for name, dist in stages[-1]["distribution"].items():
                n = dist["n"]
                if n < 4:
                    fences[name] = {"n": n, "skipped": "n < 4"}
                    outliers[name] = None
                    continue
                margin = cfg["iqr"] * (dist["q3"] - dist["q1"])
                lo, hi = dist["q1"] - margin, dist["q3"] + margin
                if not (math.isfinite(lo) and math.isfinite(hi)):
                    fences[name] = {"n": n, "skipped": "IQR overflow"}
                    warnings.append(f"{name}: IQR 围栏溢出，未判定。")
                    outliers[name] = None
                    continue
                fences[name] = {"n": n, "low": lo, "high": hi}
                outliers[name] = 0
                for r in records:
                    value = r[name]
                    if value is not None and not lo <= value <= hi:
                        log(r["_row"], name, "iqr_flag", value, value, f"outside [{lo}, {hi}]")
                        outliers[name] += 1

    if malformed:
        warnings.append(f"{malformed} 个数值无法解析或表示，已置空，原值见 changes.csv。")
    if unit_errors:
        errors.append(f"{unit_errors} 个单元格缺少可用单位换算，已置空，原值与原因见 changes.csv。")
    if sum(invalid[k] for k in rules) > malformed + unit_errors and cfg["invalid"] == "flag":
        warnings.append("存在超界值或未认可类别，已标记并保留，参与后续计算。")
    if key_conflicts or missing_keys:
        warnings.append(f"{key_conflicts} 组同键异值，{missing_keys} 行键缺失。重复策略 {cfg['duplicates']}，缺键不按键去重。")
    if not records:
        warnings.append("清洗后无记录，无法给出统计推断。")
    summary = dict(rows_in=len(rows), rows_out=len(records), dropped=len(rows)-len(records),
                   duplicate_rows=len(repeated), key_repeats=key_repeats, key_conflicts=key_conflicts,
                   missing_keys=missing_keys, missing=missing, invalid=invalid, malformed=malformed,
                   missing_after=stages[-1]["missing"], outliers=outliers,
                   missing_classes=missing_classes, unit_errors=unit_errors,
                   missing_denominator=denominators,
                   missing_rate={k:n/denominators[k] if denominators[k] else None for k,n in missing.items()},
                   missing_rate_after=stages[-1]["missing_rate"],
                   imputed={n:s["filled"] for n,s in transforms["imputation"].items()},
                   outlier_actions=[{k:s[k] for k in ("index","field","method","action","flagged")}
                                    for s in transforms["outliers"]],
                   attrition=[{k:s[k] for k in ("stage","before","rows","dropped","retention_rate")} for s in stages])
    detail = dict(**summary, rules=cfg, warnings=warnings, errors=errors, stages=stages, iqr_fences=fences,
                  source_distribution={n: _distribution(v) for n,v in before.items() if n not in mixed},
                  by_source_unit={n:{unit:_distribution(vals) for unit,vals in data.items()} for n,data in mixed.items()})
    (out / "quality.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2,
                                                  allow_nan=False) + "\n", encoding="utf-8")
    (out / "transforms.json").write_text(json.dumps(transforms, ensure_ascii=False, indent=2,
                                                    allow_nan=False) + "\n", encoding="utf-8")
    with (out / "clean.csv").open("w", encoding="utf-8", newline="") as stream:
        table = csv.DictWriter(stream, fieldnames=["_row", *all_rules])
        table.writeheader()
        table.writerows(records)
    return {"records": records, "quality": summary, "warnings": warnings, "errors": errors}
