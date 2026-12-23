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
import planner
import reviewing
import proof

VERSION = "3.0.0"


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


def publish(out, state, spec, review=None, *, checkpoint=False):
    review = review or {}
    if not checkpoint:
        reviewing.evaluate(state, out, review, contract.required_files(spec))
        try:
            proof.audit(out,state,review)
        except Exception as exc:
            msg=f"report check [{type(exc).__name__}] {exc}"
            state["errors"].append(msg)
            state["exceptions"].append(msg)
            src.write_json(out/"report_checks.json",{"passed":False,"error":msg})
        if (out/"plan.json").exists():
            report.render(state, out)
            src.write_json(out / "audit.json", state)
    state["artifacts"] = {name: out.name + "/" + name for name in
                          ("plan.json","raw.csv","mapping.csv","clean.csv","quality.json","changes.csv",
                           "summary.csv","statistics.json","lineage.json","checks.csv","pair_checks.csv","crosscheck.json",
                           "queries.json","report.md","audit.json","joins.json","joined.csv","join_lineage.csv",
                           "requirements.json","transforms.json","sql_checks.json","figure_checks.json",
                           "chart_reasons.json","report_checks.json")
                          if (out / name).is_file() or name in ("report.md","audit.json")}
    state["change_records"] = state["artifacts"].get("changes.csv")
    state["main_results"] = {"findings":state["findings"], "quality": state["quality"], "summary": state["summary"],
                             **state["statistics"], "queries": [
                                 dict(q, file=out.name + "/" + q["file"]) if "file" in q else q
                                 for q in state["queries"]],
                             "figures": [{k: out.name + "/" + v if k in ("data","png","svg","geometry") else v
                                          for k, v in f.items()} for f in state["figures"]]}
    result, issues, status = contract.assemble(state, spec, review, out, checkpoint=checkpoint)
    state.update(status=status, issues=list(dict.fromkeys(issues + review.get("unresolved", []) +
                 state.get("exceptions",[]))), updated=now())
    # Long arrays already live in statistics.json and the flat audit fields.
    state.pop("main_results")
    src.write_json(out / "audit.json", state)
    src.write_json(out.parent / "result.json", result)
    report.render(state, out)
    if not checkpoint:
        problems = contract.refresh(out)
        if problems:
            state["errors"].extend(problems)
            state["status"]="partial"
            state["main_results"]=result.get("main_results",{})
            result,_,_=contract.assemble(state,spec,review,out)
            state.pop("main_results")
            src.write_json(out.parent/"result.json",result)
            src.write_json(out/"audit.json",state)
            report.render(state,out)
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
    draft, notes = planner.inspect(root,args.work,data)
    args.draft = draft
    args.draft_errors = notes.get("exceptions",[])
    say({"inventory": str(args.work / "inventory.json"), "files": [r["path"] for r in data["files"]],
         "draft":str(draft),"review":notes["review"],"unreadable":notes["unreadable"],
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
    args.run=out.resolve()
    snap = out / "snapshot"
    snap.mkdir()
    state = dict(version=VERSION, case_id=None, run_dir=out.name, environment=info(), started=now(), status="partial",
                 sources=[], steps=[], steps_ok=0, errors=[], uncertainty=[], quality={}, queries=[], figures=[],
                 summary=[], statistics={}, findings=[], issues=[], exceptions=[])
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
        publish(out, state, spec, checkpoint=True)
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
        allowed = set("title task evidence source fields clean queries crosscheck analysis charts limitations joins decimals".split())
        if not isinstance(plan, dict) or set(plan) - allowed:
            raise ValueError(f"invalid plan keys, supported: {sorted(allowed)}")
        src.write_json(out / "plan.json", plan)
        state["title"] = plan.get("title")
        if args.plan==getattr(args,"draft",None):
            state["errors"].extend(getattr(args,"draft_errors",[]))
        if not plan.get("source") or not isinstance(plan["source"],dict) or not plan["source"].get("path"):
            state["errors"].append("找不到可用主表，请按字典核对文件、列名和编码。")
        if "decimals" in plan:
            if type(plan["decimals"])!=int or not 0<=plan["decimals"]<=12:
                raise ValueError("decimals must be an integer from 0 to 12")
            state["decimals"]=plan["decimals"]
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
    prepared = None
    records = None

    def ingest():
        nonlocal raw
        if not (plan.get("source") or {}).get("path"):
            raise FileNotFoundError("未找到主数据表")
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

    def join():
        nonlocal prepared
        prepared=clean.prepare(raw,plan,out,read)
        state["joins"]=prepared[2].get("joins",[])
        return state["joins"]

    def process():
        nonlocal records
        data=prepared or raw
        result = clean.run(data[0], data[1], plan, out)
        state.update(quality=result["quality"])
        state["errors"].extend(result.get("errors",[]))
        state["uncertainty"].extend(result["warnings"])
        records = result["records"]
        return {"kept": len(records), "detail": "quality.json"}

    def analyze():
        # Do not use a pending design as evidence. Preserve the descriptive estimators.
        import copy
        import planning
        requested=copy.deepcopy(plan)
        cfg=requested.get("analysis",{})
        for target,key in [(cfg,"correlation_assumptions")]+[
                (r,"assumptions") for name in ("regressions","tests") for r in cfg.get(name,[])]:
            if key in target and not planning.basis_ok(target[key]):
                target.pop(key)
                state["errors"].append("推断设计依据仍待核实 "+key)
        result = stats.run(records, requested, out)
        state.update(summary=result["summary"], statistics=result["results"])
        state["uncertainty"].extend(result["warnings"])
        state["errors"].extend(result["errors"])
        return {"summary_n": len(result["summary"]), "detail": "statistics.json"}

    def draw():
        result = charts.run(records, state["summary"], plan, out, statistics=state["statistics"])
        state["figures"] = result["figures"]
        state["chart_reasons"]=reviewing.reasons(state["figures"])
        src.write_json(out/"chart_reasons.json",state["chart_reasons"])
        state["uncertainty"].extend(result["warnings"])
        state["errors"].extend(result["errors"])
        state["errors"].extend(reviewing.check_figures(out,state))
        return result["figures"]

    def check():
        checks=report.check_numbers(out,state)
        checks["sqlite_and_lineage"]=reviewing.check_sql(out,state)
        state["checks"]=checks
        return checks

    if stage("prepare", ["case.json", args.plan.name], "read contract, freeze evidence", setup):
        for i, q in enumerate(plan.get("queries", []),1):
            stage(f"Q{i}", f"plan.queries[{i-1}]", "read-only SQL", lambda: query_one(q, i))
        if stage("import", plan.get("source"), "plan.source → raw.csv", ingest):
            if "crosscheck" in plan:
                stage("reconcile", ["raw.csv","plan.crosscheck.source"], "multiset of mapped tuples", crosscheck)
            ready=not plan.get("joins") or stage("join","raw.csv","plan.joins",join)
            if ready and stage("clean", "joined.csv" if prepared else "raw.csv", "plan.fields + plan.clean", process):
                if stage("statistics", "clean.csv", "plan.analysis", analyze):
                    stage("check", ["clean.csv","lineage.json","changes.csv"], "recompute + SQLite + row conservation",check)
                if plan.get("charts"):
                    stage("figures", ["clean.csv","statistics.json"], "plan.charts", draw)
    state["findings"]=reviewing.findings(state)
    publish(out,state,spec)
    src.write_json(out / "initial.json", state)
    src.write_json(args.work/"requirements.json",state["requirements"])
    src.write_json(args.work/"latest.json",{"run":str(args.run),"status":state["status"]})
    seal(out)
    say(dict(run=str(out), status=state["status"], errors=state["errors"], review=state["issues"][:12],
             warnings=state["uncertainty"], report=str(out / "report.md")))
    return 1 if state["errors"] else 0


def finish(args):
    out = args.run
    additions = compare_files(out)
    state = src.read_json(out / "initial.json")
    spec = src.read_json(out / "contract.json")
    try:
        review = src.read_json(args.review)
        allowed="confirmed findings uncertainty unresolved values status_map files checks pending".split()
        if not isinstance(review,dict) or set(review)-set(allowed):
            raise ValueError("unexpected review keys")
        for k in ("findings","uncertainty","unresolved"):
            if not isinstance(review.get(k, []), list) or not all(isinstance(x,str) for x in review.get(k, [])):
                raise ValueError(f"{k} must be a list of strings")
        for k in ("checks","values","status_map","files"):
            if not isinstance(review.get(k,{}),dict):
                raise ValueError(f"{k} must be an object")
        proof.validate_prose(review.get("findings",[]))
        findings = contract.bind(review.get("findings") or state["findings"], state, out)
        notes = contract.bind(review.get("uncertainty", []), state, out)
        state["findings"] = findings
        state["uncertainty"].extend(notes)
    except Exception as exc:
        state["errors"].append(f"review [{type(exc).__name__}] {exc}")
        review = {"confirmed":False,"unresolved":["复核文件或数据指针无效，请修正后重做 finish。"]}
    state["steps"].append({"stage":"review", "input":"initial.json", "rule":"review.json", "started":now(),
                           "additional_files":additions, "result":["report.md","../result.json"]})
    src.write_json(out / "review.json", review)
    publish(out, state, spec, review)
    state["steps"][-1]["status"] = state["status"]
    src.write_json(out / "audit.json", state)
    more=contract.refresh(out)
    if more and state["status"]=="complete":
        raise ValueError(more)
    if getattr(args, "work", None):
        src.write_json(args.work/"requirements.json",state["requirements"])
        src.write_json(args.work/"latest.json",{"run":str(out),"status":state["status"]})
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
    if result["case_id"] != state["case_id"]:
        raise ValueError("case_id or contract mismatch")
    issues=contract.preflight(result,spec,out)
    if state["status"] == "complete":
        if report.content(state,out)!=(out/"report.md").read_text(encoding="utf8"):
            raise ValueError("report differs from the saved audit and result tables")
        if not src.read_json(out/"report_checks.json")["passed"]:
            raise ValueError("report source checks failed")
        original = src.read_json(out / "snapshot" / "case.json")
        if original["case_id"] != result["case_id"] or original["output_contract"] != spec:
            raise ValueError("frozen input does not match the delivered contract")
        if issues:
            raise ValueError("final field checks failed: " + ", ".join(issues))
    for fig in state["figures"]:
        if fig.get("png") and (out / fig["png"]).read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("invalid PNG file")
        for name in ("svg","data","geometry"):
            src.inside(out, fig[name])
    say({"manifest":"ok", "case_id":state["case_id"], "status":state["status"],
         "issues": list(dict.fromkeys(state["issues"]+issues))[:16], "errors":state["errors"]})
    return int(state["status"] != "complete")


def auto(args):
    inspect_case(args)
    args.plan=args.plan or args.draft
    run(args)
    if args.review and (args.run/"contract.json").exists():
        finish(args)
    if not (args.run/"contract.json").exists():
        return 1
    return verify(args)


def extension(args):
    dest=args.run/"extra"/"analysis.py"
    if not (args.run/"clean.csv").is_file():
        raise ValueError("run must contain clean.csv")
    dest.parent.mkdir(exist_ok=True)
    with dest.open("x",encoding="utf-8") as stream:
        stream.write(reviewing.TEMPLATE)
    say({"template":str(dest),"status":"not_executed"})
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect","run","finish","verify","auto","extension"):
        p = commands.add_parser(name)
        if name in ("inspect","run","auto"):
            p.add_argument("--input", type=Path, default=Path("/input"))
            p.add_argument("--work", type=Path, default=Path("/app/work"))
        if name in ("run","auto"):
            p.add_argument("--output", type=Path, default=Path("/app/output"))
            p.add_argument("--plan", type=Path, required=name=="run")
        if name in ("finish","verify","extension"):
            p.add_argument("--run", type=Path, required=True)
        if name in ("finish","auto"):
            p.add_argument("--review", type=Path, required=name=="finish")
        if name == "finish":
            p.add_argument("--work",type=Path)
    args = parser.parse_args()
    if hasattr(args,"input"):
        args.input = args.input.resolve()
        args.work = args.work.resolve()
        if any(d.resolve().is_relative_to(args.input) for d in (args.work, getattr(args,"output",args.work))):
            raise ValueError("work/output directories must be outside input")
        args.work.mkdir(exist_ok=True, parents=True)
        os.environ.setdefault("MPLCONFIGDIR", str(args.work / "mpl-cache"))
    if hasattr(args,"run"):
        args.run = args.run.resolve()
    return {"inspect":inspect_case,"auto":auto,"run":run,"finish":finish,"verify":verify,
            "extension":extension}[args.command](args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        say({"status":"failed", "error":f"{type(exc).__name__}: {exc}"})
        sys.exit(2)
