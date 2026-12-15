"""Small output-contract adapter. Always compare the result to the original task."""
import csv
import re
from pathlib import Path
from sources import inside, read_json


def fields_of(spec):
    """Extract names from common contract shapes. Keep the original alongside the extraction."""
    fields = {}

    def collect(items):
        if isinstance(items, dict):
            fields.update(items)
        elif isinstance(items, list):
            for item in items:
                if isinstance(item, str):
                    fields.setdefault(item, {})
                elif isinstance(item, dict):
                    key = item.get("name") or item.get("field") or item.get("key")
                    if isinstance(key, str):
                        fields[key] = item

    if isinstance(spec, dict):
        for key in ("required", "required_fields", "fields", "properties"):
            collect(spec.get(key))
        if not fields:
            collect(spec)
    else:
        collect(spec)
    return fields


def validate(value, rule, loc):
    """Return structural problems for a conservative subset of JSON Schema."""
    issues = []
    if not isinstance(rule, dict):
        return issues
    kind = rule.get("type")
    options = kind if isinstance(kind, list) else [kind]
    types = {"string": str, "array": list, "object": dict, "boolean": bool, "null": type(None),
             "number": (int, float), "integer": int}
    if all(isinstance(k, str) and k in types for k in options):
        if not any(isinstance(value, types[k]) and not (k in ("number", "integer") and type(value) is bool)
                   for k in options):
            return [f"{loc}: expected {options}"]
    if isinstance(rule.get("enum"), list) and value not in rule["enum"]:
        issues.append(f"{loc}: not in enum")
    if isinstance(value, dict):
        nested = fields_of(rule) if ("properties" in rule or "required" in rule) else {}
        for key, sub in nested.items():
            if key not in value:
                if key in rule.get("required", []):
                    issues.append(f"{loc}/{key}: absent")
            else:
                issues.extend(validate(value[key], sub, loc + "/" + key))
        if rule.get("additionalProperties") is False:
            allowed = set(rule.get("properties", {}))
            issues.extend(f"{loc}/{key}: extra field" for key in value.keys() - allowed)
    if isinstance(value, list):
        if len(value) < rule.get("minItems", 0):
            issues.append(f"{loc}: too few items")
        for i, elem in enumerate(value):
            issues.extend(validate(elem, rule.get("items"), f"{loc}/{i}"))
    return issues


def pointer(data, path):
    if path == "":
        return data
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError(f"invalid JSON pointer {path}")
    for key in path[1:].split("/"):
        key = key.replace("~1", "/").replace("~0", "~")
        data = data[int(key)] if isinstance(data, list) else data[key]
    return data


def bind(template, state, out):
    """Resolve typed values, relative artifact paths and prose slots without evaluating code."""
    def locate(name):
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("artifact must be a relative path inside this run")
        return inside(out, name)

    if isinstance(template, dict):
        if set(template) == {"$from"}:
            return pointer(state, template["$from"])
        if set(template) == {"$file"}:
            path = locate(template["$file"])
            return path.relative_to(out.parent.resolve()).as_posix()
        if set(template) == {"$json", "pointer"}:
            return pointer(read_json(locate(template["$json"])), template["pointer"])
        if set(template) == {"$column", "used_by"}:
            # Read identifiers as text to retain leading zeroes and repeated observations.
            field = template["$column"]
            selected = read_json(locate("lineage.json"))[template["used_by"]]["used"]
            with locate("clean.csv").open(encoding="utf-8", newline="") as stream:
                lookup = {int(r["_row"]): r[field] for r in csv.DictReader(stream)}
            return [lookup[i] if lookup[i] != "" else None for i in selected]
        return {k: bind(v, state, out) for k, v in template.items()}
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


def assemble(state, spec, review, out):
    fields = fields_of(spec)
    problems = []
    if not fields:
        problems.append("未识别 output_contract 的字段，请对照原文检查。")
    if review.get("confirmed") is not True:
        problems.append("尚未复核题意、口径、证据和产物。")
    defaults = {k: state[k] for k in (
        "case_id", "status", "sources", "uncertainty", "change_records", "main_results", "artifacts"
    )}
    defaults["audit"] = out.name + "/audit.json"
    strict = isinstance(spec, dict) and spec.get("additionalProperties") is False
    result = {k: v for k, v in defaults.items() if not strict or k in fields or k == "case_id"}
    for name, template in review.get("values", {}).items():
        if name in ("case_id", "status"):
            problems.append(f"不可覆盖 {name}")
            continue
        try:
            result[name] = bind(template, state, out)
        except Exception as e:
            problems.append(f"{name}: {type(e).__name__}: {e}")
    for name, rule in fields.items():
        if not name.strip():
            problems.append("empty contract field")
        if name not in result or result[name] is None:
            result[name] = None
            problems.append(f"未填或无法确定字段 {name}")
        elif name != "status":
            problems.extend(validate(result[name], rule, name))
    if strict:
        problems.extend(f"额外字段 {k}" for k in result.keys() - fields.keys())
    if state["case_id"] is None:
        problems.append("case_id 缺失")
    if state["errors"] or problems or review.get("unresolved"):
        status = "partial" if state["steps_ok"] else "failed"
    else:
        status = "complete"
    if "status" in result:
        result["status"] = review.get("status_map", {}).get(status, status)
        problems_status = validate(result["status"], fields.get("status"), "status")
        if problems_status:
            problems.extend(problems_status)
            if status == "complete":
                status = "partial"
                result["status"] = review.get("status_map", {}).get(status, status)
    if not strict and "issues" not in fields and "issues" not in result:
        result["issues"] = state["errors"] + problems + review.get("unresolved", [])
    return result, problems, status
