"""Command line entry point for staged, auditable tabular science analysis."""
import argparse
import importlib.metadata
import json
import os
import platform
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
import charts
import clean
import contract
import report
import sources as src
import stats

VERSION = "1.0.0"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def info():
    env = dict(python=platform.python_version(), sqlite=sqlite3.sqlite_version)
    for p in ("matplotlib", "numpy", "scipy", "openpyxl"):
        try:
            env[p] = importlib.metadata.version(p)
        except importlib.metadata.PackageNotFoundError:
            env[p] = None
    return env


def say(payload):
    print(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2))


def files(out):
    return {p.relative_to(out).as_posix(): src.digest(p) for p in sorted(out.rglob("*"))
            if p.is_file() and not p.is_symlink() and p != out / "manifest.json" and "__pycache__" not in p.parts}


def seal(out):
    src.write_json(out / "manifest.json", {"files": files(out), "result_sha256": src.digest(out.parent / "result.json")})


def compare_files(out, check_result=True):
    expected = src.read_json(out / "manifest.json")
    current = files(out)
    changes = [name for name, h in expected["files"].items() if current.get(name) != h]
    if check_result and src.digest(out.parent / "result.json") != expected["result_sha256"]:
        changes.append("../result.json")
    if changes:
        raise ValueError("changed or missing sealed artifacts: " + ", ".join(changes))
    return sorted(set(current) - set(expected["files"]))


def publish(out, state, spec, review=None):
    review = review or {}
    state["artifacts"] = {name: out.name + "/" + name for name in
                          ("plan.json","raw.csv","mapping.csv","clean.csv","quality.json","changes.csv",
                           "summary.csv","statistics.json","lineage.json","checks.csv","pair_checks.csv","crosscheck.json",
                           "queries.json","report.md","audit.json")
                          if (out / name).is_file() or name in ("report.md","audit.json")}
    state["change_records"] = state["artifacts"].get("changes.csv")
    state["main_results"] = {"findings":state["findings"], "quality": state["quality"], "summary": state["summary"],
                             **state["statistics"], "queries": [
                                 dict(q, file=out.name + "/" + q["file"]) if "file" in q else q
                                 for q in state["queries"]],
                             "figures": [{k: out.name + "/" + v if k in ("data","png","svg","geometry") else v
                                          for k, v in f.items()} for f in state["figures"]]}
    result, issues, status = contract.assemble(state, spec, review, out)
    state.update(status=status, issues=issues + review.get("unresolved", []), updated=now())
    # Long arrays already live in statistics.json and the flat audit fields.
    state.pop("main_results")
    src.write_json(out / "audit.json", state)
    src.write_json(out.parent / "result.json", result)
    report.render(state, out)
    return result


def inspect_case(args):
    root = args.input
    data = {"environment": info(), "files": src.inventory(root)}
    try:
        case = src.read_json(root / "case.json")
        spec = case["output_contract"]
        data.update(case_id=case["case_id"], contract=spec, field_hints=list(contract.fields_of(spec)))
    except Exception as e:
        data["case_error"] = f"{type(e).__name__}: {e}"
    src.write_json(args.work / "inventory.json", data)
    say({"inventory": str(args.work / "inventory.json"), "files": [r["path"] for r in data["files"]],
         "case_id": data.get("case_id"), "field_hints": data.get("field_hints"), "error": data.get("case_error")})
    return 1 if "case_error" in data else 0


def create_run(folder):
    folder.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        out = folder / f"run-{n:03d}"
        try:
            out.mkdir()
            return out
        except FileExistsError:
            n += 1


def run(args):
    root = args.input
    out = create_run(args.output)
    snap = out / "snapshot"
    snap.mkdir()
    state = dict(version=VERSION, case_id=None, run_dir=out.name, environment=info(), started=now(), status="partial",
                 sources=[], steps=[], steps_ok=0, errors=[], uncertainty=[], quality={}, queries=[], figures=[],
                 summary=[], statistics={}, findings=[], issues=[])
    spec, plan = {}, {}
    tracked = set()

    def snapshot(name):
        path = src.inside(root, name)
        key = path.relative_to(root).as_posix()
        if key not in tracked:
            dest = snap / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
            token = src.digest(dest)
            if src.digest(path) != token:
                raise ValueError(f"input changed during snapshot: {name}")
            state["sources"].append(dict(path=key, sha256=token, bytes=dest.stat().st_size))
            tracked.add(key)
        return snap / key

    def stage(name, inputs, rule, fn):
        start = time.monotonic()
        step = {"stage": name, "input": inputs, "rule": rule, "started": now()}
        n = len(state["errors"])
        w = len(state["uncertainty"])
        try:
            step["result"] = fn()
            step["status"] = "partial" if len(state["errors"]) > n else "ok"
            state["steps_ok"] += 1
        except Exception as exc:
            kind = ("missing_material" if isinstance(exc, FileNotFoundError) else
                    "permission_denied" if isinstance(exc, PermissionError) else
                    "invalid_input" if isinstance(exc, (KeyError, ValueError, TypeError)) else "execution_failure")
            step.update(status="failed", category=kind)
            state["errors"].append(f"{name} [{kind}] {type(exc).__name__}: {exc}")
        step.update(errors=state["errors"][n:], warnings=state["uncertainty"][w:],
                    seconds=round(time.monotonic()-start, 4))
        state["steps"].append(step)
        publish(out, state, spec)
        return step["status"] != "failed"

    def setup():
        nonlocal spec, plan
        (out / "scripts").mkdir()
        for file in Path(__file__).resolve().parent.glob("*.py"):
            shutil.copyfile(file, out / "scripts" / file.name)
        case = src.read_json(snapshot("case.json"))
        state["case_id"] = case["case_id"]
        spec = case["output_contract"]
        src.write_json(out / "contract.json", spec)
        plan = src.read_json(args.plan)
        allowed = set("title task evidence source fields clean queries crosscheck analysis charts limitations".split())
        if not isinstance(plan, dict) or set(plan) - allowed:
            raise ValueError(f"invalid plan keys, supported: {sorted(allowed)}")
        src.write_json(out / "plan.json", plan)
        state["title"] = plan.get("title")
        for name in [plan.get("task","task.md"), *plan.get("evidence", [])]:
            try:
                snapshot(name)
            except (OSError, ValueError) as exc:
                state["errors"].append(f"evidence [missing_material] {exc}")
        for attr in ("queries", "limitations", "evidence"):
            if not isinstance(plan.get(attr, []), list):
                raise TypeError(f"{attr} must be an array")
        state["uncertainty"] += [str(x) for x in plan.get("limitations", [])]
        return {"case_id": state["case_id"], "fields": list(contract.fields_of(spec))}

    def read(src_spec, *, typed=False):
        snapshot(src_spec["path"])
        return src.load(snap, src_spec, typed=typed)

    def query_one(q, i):
        qid = f"Q{i}"
        item = {"id": qid, "purpose": q.get("purpose") if isinstance(q, dict) else None}
        state["queries"].append(item)
        folder = out / "queries"
        folder.mkdir(exist_ok=True)
        try:
            if not q.get("sql"):
                raise ValueError("sql is required")
            (folder / (qid + ".sql")).write_text(q["sql"]+"\n", encoding="utf-8")
            headers, rows, meta = read(dict(q, format="sqlite"), typed=True)
            csv_name = "queries/" + qid + ".csv"
            src.save_csv(out / csv_name, headers, rows)
            item.update(meta, file=csv_name, status="ok")
            src.write_json(folder / (qid + ".json"), {"columns": headers, "rows": rows})
            if not rows:
                state["uncertainty"].append(f"{qid} 查询成功，结果为空。核对筛选条件。")
            return item
        except Exception as e:
            item.update(status="failed", error=f"{type(e).__name__}: {e}")
            raise
        finally:
            src.write_json(out / "queries.json", state["queries"])

    raw = None
    records = None

    def ingest():
        nonlocal raw
        loaded = read(plan["source"])
        headers, rows, meta = loaded
        raw_headers = list(headers)
        if "_row" in raw_headers:
            alias = "_source_row"
            while alias in raw_headers:
                alias = "_" + alias
            raw_headers[raw_headers.index("_row")] = alias
            meta["raw_csv_alias"] = {"_row": alias}
        src.save_csv(out / "raw.csv", ["_row", *raw_headers], ([i,*row] for i,row in enumerate(rows,1)))
        state["source"] = meta
        raw = loaded
        return meta

    def crosscheck():
        spec2 = plan["crosscheck"]
        other = read(spec2["source"])
        result = src.reconcile(raw, other, spec2)
        result["other"] = other[2]
        src.write_json(out / "crosscheck.json", result)
        result["difference_count"] = len(result.pop("differences"))
        state["crosscheck"] = result
        if not result["equal_on_projection"]:
            state["uncertainty"].append("两来源记录的多重集合不符，未自动替换或拼接。请复核 crosscheck.json。")
        return result

    def process():
        nonlocal records
        result = clean.run(raw[0], raw[1], plan, out)
        state.update(quality=result["quality"])
        state["uncertainty"].extend(result["warnings"])
        records = result["records"]
        return {"kept": len(records), "detail": "quality.json"}

    def analyze():
        result = stats.run(records, plan, out)
        state.update(summary=result["summary"], statistics=result["results"])
        state["uncertainty"].extend(result["warnings"])
        state["errors"].extend(result["errors"])
        return {"summary_n": len(result["summary"]), "detail": "statistics.json"}

    def draw():
        result = charts.run(records, state["summary"], plan, out)
        state["figures"] = result["figures"]
        state["uncertainty"].extend(result["warnings"])
        state["errors"].extend(result["errors"])
        return result["figures"]

    if stage("prepare", ["case.json", args.plan.name], "read contract, freeze evidence", setup):
        for i, q in enumerate(plan.get("queries", []),1):
            stage(f"Q{i}", f"plan.queries[{i-1}]", "read-only SQL", lambda: query_one(q, i))
        if stage("import", plan.get("source"), "plan.source → raw.csv", ingest):
            if "crosscheck" in plan:
                stage("reconcile", ["raw.csv","plan.crosscheck.source"], "multiset of mapped tuples", crosscheck)
            if stage("clean", "raw.csv", "plan.fields + plan.clean", process):
                if stage("statistics", "clean.csv", "plan.analysis", analyze):
                    stage("check", ["clean.csv","lineage.json","changes.csv"], "recompute + row conservation",
                          lambda: report.check_numbers(out, state))
                if plan.get("charts"):
                    stage("figures", ["clean.csv","statistics.json"], "plan.charts", draw)
    src.write_json(out / "initial.json", state)
    seal(out)
    say(dict(run=str(out), status=state["status"], errors=state["errors"], review=state["issues"],
             warnings=state["uncertainty"], report=str(out / "report.md")))
    return 1 if state["errors"] else 0


def finish(args):
    out = args.run
    additions = compare_files(out)
    state = src.read_json(out / "initial.json")
    spec = src.read_json(out / "contract.json")
    review = src.read_json(args.review)
    if not isinstance(review, dict) or set(review) - set("confirmed findings uncertainty unresolved values status_map".split()):
        raise ValueError("unexpected review keys")
    for k in ("findings","uncertainty","unresolved"):
        if not isinstance(review.get(k, []), list) or not all(isinstance(x,str) for x in review.get(k, [])):
            raise ValueError(f"{k} must be a list of strings")
    state["findings"] = contract.bind(review.get("findings", []), state, out)
    state["uncertainty"].extend(contract.bind(review.get("uncertainty", []), state, out))
    state["steps"].append({"stage":"review", "input":"initial.json", "rule":"review.json", "started":now(),
                           "additional_files":additions, "result":["report.md","../result.json"]})
    src.write_json(out / "review.json", review)
    publish(out, state, spec, review)
    state["steps"][-1]["status"] = state["status"]
    src.write_json(out / "audit.json", state)
    seal(out)
    say({"result":str(out.parent / "result.json"), "status":state["status"], "issues":state["issues"],
         "errors":state["errors"]})
    return int(state["status"] != "complete")


def verify(args):
    out = args.run
    extra = compare_files(out)
    if extra:
        raise ValueError(f"unexpected unrecorded files: {extra}")
    state = src.read_json(out / "audit.json")
    result = src.read_json(out.parent / "result.json")
    spec = src.read_json(out / "contract.json")
    if result["case_id"] != state["case_id"] or contract.fields_of(spec).keys() - result.keys():
        raise ValueError("case_id or contract mismatch")
    if state["status"] == "complete":
        original = src.read_json(out / "snapshot" / "case.json")
        if original["case_id"] != result["case_id"] or original["output_contract"] != spec:
            raise ValueError("frozen input does not match the delivered contract")
        issues = [msg for key, rule in contract.fields_of(spec).items()
                  for msg in contract.validate(result[key], rule, key)]
        if issues:
            raise ValueError("final field checks failed: " + ", ".join(issues))
    for fig in state["figures"]:
        if (out / fig["png"]).read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("invalid PNG file")
        for name in ("svg","data","geometry"):
            src.inside(out, fig[name])
    say({"manifest":"ok", "case_id":state["case_id"], "status":state["status"],
         "issues": state["issues"], "errors":state["errors"]})
    return int(state["status"] != "complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect","run","finish","verify"):
        p = commands.add_parser(name)
        if name in ("inspect","run"):
            p.add_argument("--input", type=Path, default=Path("/input"))
            p.add_argument("--work", type=Path, default=Path("/app/work"))
        if name == "run":
            p.add_argument("--output", type=Path, default=Path("/app/output"))
            p.add_argument("--plan", type=Path, required=True)
        if name in ("finish","verify"):
            p.add_argument("--run", type=Path, required=True)
        if name == "finish":
            p.add_argument("--review", type=Path, required=True)
    args = parser.parse_args()
    if hasattr(args,"work"):
        args.input = args.input.resolve()
        args.work = args.work.resolve()
        if any(d.resolve().is_relative_to(args.input) for d in (args.work, getattr(args,"output",args.work))):
            raise ValueError("work/output directories must be outside input")
        args.work.mkdir(exist_ok=True, parents=True)
        os.environ.setdefault("MPLCONFIGDIR", str(args.work / "mpl-cache"))
    if hasattr(args,"run"):
        args.run = args.run.resolve()
    return {"inspect":inspect_case, "run":run, "finish":finish, "verify":verify}[args.command](args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        say({"status":"failed", "error":f"{type(exc).__name__}: {exc}"})
        sys.exit(2)
