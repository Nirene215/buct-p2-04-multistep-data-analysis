"""Loss-aware field projection, screening and attrition audit. Python >= 3.10."""
import csv
import json
import math
import re
import statistics
from collections import defaultdict
from decimal import Decimal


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
    cfg = dict(missing=[], trim=False, key=[], duplicates="keep", invalid="flag",
               drop_missing=[], iqr=1.5)
    _check(not options.keys() - cfg.keys(), f"Unknown clean option: {options.keys() - cfg.keys()}")
    cfg.update(options)
    _check(cfg["duplicates"] in ("keep", "drop_exact"), "Bad clean.duplicates")
    _check(cfg["invalid"] in ("flag", "null", "drop"), "Bad clean.invalid")
    _check(isinstance(cfg["trim"], bool), "clean.trim must be boolean")
    k = cfg["iqr"]
    _check(k is None or type(k) in (int, float) and math.isfinite(k) and k > 0,
           "clean.iqr must be positive or null")
    _strings(cfg["missing"], "clean.missing")
    by_source = {}
    for name, f in fields.items():
        _check(isinstance(name, str) and name.strip() and isinstance(f, dict), f"Invalid field {name}")
        source = f.get("source", name)
        _check(source in headers, f"{name}: source column {source!r} absent")
        _check(source not in by_source, f"Source column {source!r} used twice")
        by_source[source] = (name, f)

    rules = {}
    numeric = {"min", "max", "scale", "offset"}
    metadata = {"source", "type", "unit", "source_unit", "label", "role", "description", "evidence"}
    for h in headers:
        name, f = by_source.get(h, (h, {}))
        _check(name not in rules and name != "_row", f"Target collision or reserved name: {name}")
        extra = set(f) - metadata - numeric - {"missing", "allowed"}
        _check(not extra, f"{name}: unknown field options {extra}")
        r = {"type": "text", "missing": cfg["missing"], **f, "source": h}
        _strings(r["missing"], f"{name}.missing")
        _check(r["type"] in ("number", "text"), f"{name}: invalid type")
        if r["type"] == "number":
            _check("allowed" not in r, f"{name}: allowed only for text")
            if r.get("source_unit") and r.get("unit") != r["source_unit"]:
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
            _check(not numeric.intersection(f), f"{name}: numeric rule on text")
            if "allowed" in f:
                _check(_strings(f["allowed"], f"{name}.allowed") and "" not in f["allowed"],
                       f"{name}: empty allowed set or blank label")
        rules[name] = r
    for option in ("key", "drop_missing"):
        unknown = set(_strings(cfg[option], f"clean.{option}")) - rules.keys()
        _check(not unknown, f"Unknown clean.{option} columns: {unknown}")
    return cfg, rules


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
    cfg, rules = _rules(headers, plan)
    nums = [name for name, f in rules.items() if f["type"] == "number"]
    before = {name: [] for name in nums}
    with (out / "mapping.csv").open("w", encoding="utf-8", newline="") as stream:
        table = csv.writer(stream)
        table.writerow(["source", "field", "type", "source_unit", "unit", "rule_json"])
        for field, f in rules.items():
            table.writerow([f["source"], field, f["type"], f.get("source_unit"), f.get("unit"), _json(f)])

    records, repeated, bad_rows, stages, warnings = [], set(), set(), [], []
    first, groups = {}, defaultdict(list)
    missing = dict.fromkeys(rules, 0)
    invalid = dict.fromkeys(rules, 0)
    malformed = missing_keys = key_conflicts = key_repeats = 0
    outliers, fences = {}, {}

    def snapshot(stage):
        stages.append({"stage": stage, "rows": len(records),
                       "missing": {n: sum(r[n] is None for r in records) for n in rules},
                       "distribution": {n: _distribution(r[n] for r in records) for n in nums}})

    with (out / "changes.csv").open("w", encoding="utf-8", newline="") as stream:
        table = csv.writer(stream)
        table.writerow(["_row", "field", "action", "before_json", "after_json", "reason"])

        def log(i, name, action, raw, new, reason):
            table.writerow([i, name, action, _json(raw), _json(new), reason])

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
                if value in (None, "") or value in rule["missing"]:
                    missing[name] += 1
                    log(i, name, "missing", raw, None, "null, blank or missing marker")
                    rec[name] = None
                    continue
                if rule["type"] == "number":
                    try:
                        original, value = _number(value, rule)
                    except (ValueError, ArithmeticError):
                        invalid[name] += 1
                        malformed += 1
                        bad_rows.add(i)
                        log(i, name, "parse_error", raw, None, "not a finite representable number")
                        rec[name] = None
                        continue
                    before[name].append(original)
                    log(i, name, "number", raw, value, "parse and apply x * scale + offset")
                    bad = not (rule.get("min", -math.inf) <= value <= rule.get("max", math.inf))
                else:
                    if raw != value:
                        log(i, name, "text", raw, value, "string conversion or trim")
                    bad = "allowed" in rule and value not in rule["allowed"]
                if bad:
                    invalid[name] += 1
                    bad_rows.add(i)
                    new = None if cfg["invalid"] == "null" else value
                    log(i, name, "invalid", value, new, "outside bounds or labels: " + cfg["invalid"])
                    value = new
                rec[name] = value
            records.append(rec)
            if cfg["key"]:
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
            for j in ids:
                log(j, "_row", "key_conflict" if different else "key_repeat", group, group,
                    f"first record {ids[0]}, group size {len(ids)}")
        snapshot("typed")
        for stage, remove in [
            ("drop_exact", lambda r: cfg["duplicates"] == "drop_exact" and r["_row"] in repeated),
            ("drop_invalid", lambda r: cfg["invalid"] == "drop" and r["_row"] in bad_rows),
            ("drop_missing", lambda r: any(r[n] is None for n in cfg["drop_missing"])),
        ]:
            kept = []
            for r in records:
                if remove(r):
                    log(r["_row"], "_row", "drop", r["_row"], None, stage)
                else:
                    kept.append(r)
            records = kept
            snapshot(stage)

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
    if sum(invalid.values()) > malformed and cfg["invalid"] == "flag":
        warnings.append("存在超界值或未认可类别，已标记并保留，参与后续计算。")
    if key_conflicts or missing_keys:
        warnings.append(f"{key_conflicts} 组同键异值，{missing_keys} 行键缺失。未按键自动合并。")
    if not records:
        warnings.append("清洗后无记录，无法给出统计推断。")
    summary = dict(rows_in=len(rows), rows_out=len(records), dropped=len(rows)-len(records),
                   duplicate_rows=len(repeated), key_repeats=key_repeats, key_conflicts=key_conflicts,
                   missing_keys=missing_keys, missing=missing, invalid=invalid, malformed=malformed,
                   missing_after=stages[-1]["missing"], outliers=outliers)
    detail = dict(**summary, rules=cfg, warnings=warnings, stages=stages, iqr_fences=fences,
                  source_distribution={n: _distribution(v) for n, v in before.items()})
    (out / "quality.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2,
                                                  allow_nan=False) + "\n", encoding="utf-8")
    with (out / "clean.csv").open("w", encoding="utf-8", newline="") as stream:
        table = csv.DictWriter(stream, fieldnames=["_row", *rules])
        table.writeheader()
        table.writerows(records)
    return {"records": records, "quality": summary, "warnings": warnings}
