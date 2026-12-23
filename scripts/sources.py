"""Read real tabular inputs, inventory SQLite and compare duplicate-aware projections."""
import csv
import hashlib
import json
import math
import sqlite3
import time
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

DB_EXT = {".sqlite", ".sqlite3", ".db", ".db3"}
TAB_EXT = {".csv", ".data", ".tsv", ".txt", ".psv"}


def write_json(path, data):
    tmp = path.with_suffix(path.suffix + ".new")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=bad_number,
                      object_pairs_hook=_unique_keys)


def _unique_keys(pairs):
    record = {}
    for key, value in pairs:
        if key in record:
            raise ValueError(f"duplicate JSON key {key!r}")
        record[key] = value
    return record


def bad_number(value):
    raise ValueError(f"non-finite JSON value {value}")


def save_csv(path, headers, rows):
    with path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(headers)
        writer.writerows(rows)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def inside(root, name):
    p = (root / name).resolve()
    if not p.is_relative_to(root.resolve()):
        raise ValueError(f"outside input directory: {name}")
    if not p.is_file():
        raise FileNotFoundError(f"missing input file: {name}")
    return p


def db(path):
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
    con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA trusted_schema=OFF")
    deadline = time.monotonic() + 20
    con.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
    return con


def ident(name):
    return '"' + name.replace('"', '""') + '"'


def schema(path):
    with closing(db(path)) as con:
        tables = {}
        for name, kind, ddl in con.execute(
            "SELECT name,type,sql FROM sqlite_master WHERE type IN ('table','view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            desc = tables[name] = {"type": kind, "ddl": ddl}
            try:
                table = ident(name)
                desc["columns"] = [
                    {"name": col[1], "type": col[2], "not_null": bool(col[3]), "pk": col[5]}
                    for col in con.execute(f"PRAGMA table_info({table})")
                ]
                desc["foreign_keys"] = [
                    dict(id=i, seq=j, table=other, source=left, target=right)
                    for i,j,other,left,right,*_ in con.execute(f"PRAGMA foreign_key_list({table})")]
                desc["count"] = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            except sqlite3.Error as e:
                desc["error"] = str(e)
        return tables


def inventory(root):
    items = []
    for p in sorted(root.rglob("*")):
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(root.resolve()):
            continue
        item = {"path": p.relative_to(root).as_posix()}
        items.append(item)
        ext = p.suffix.lower()
        try:
            item.update(bytes=p.stat().st_size, sha256=digest(p))
            with p.open("rb") as fp:
                head = fp.read(4096)
            if ext in DB_EXT or head.startswith(b"SQLite format 3\x00"):
                item["sqlite"] = schema(p.resolve())
            elif ext in TAB_EXT | {".json", ".md", ".yaml", ".yml", ".jsonl"}:
                with p.open("r", encoding="utf-8-sig") as fp:
                    item["preview"] = fp.read(800)
            elif ext == ".xlsx":
                import openpyxl
                book = openpyxl.load_workbook(p, read_only=True)
                item["sheets"] = book.sheetnames
                book.close()
        except Exception as e:
            item["inspection_error"] = f"{type(e).__name__}: {e}"
    return items


def select(path, spec):
    if bool(spec.get("sql")) == bool(spec.get("table")):
        raise ValueError("specify exactly one of table or sql")
    sql = spec.get("sql") or f"SELECT * FROM {ident(spec['table'])}"
    params = spec.get("params", [])
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
               getattr(sqlite3, "SQLITE_RECURSIVE", 33)}

    def authorize(action, a, b, *_):
        if action not in allowed or (action == sqlite3.SQLITE_FUNCTION and (b or "").lower() in
                                     {"load_extension", "readfile", "writefile", "fts3_tokenizer"}):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with closing(db(path)) as con:
        con.set_authorizer(authorize)
        cur = con.execute(sql, params)
        if not cur.description:
            raise ValueError("query returned no fields")
        rows = [list(row) for row in cur]
        return [col[0] for col in cur.description], rows, {"sql": sql, "params": params}


def load(root, spec, *, typed=False):
    path = inside(root, spec["path"])
    kind = spec.get("format", path.suffix.lower().lstrip("."))
    meta = {"path": path.relative_to(root.resolve()).as_posix(), "sha256": digest(path)}
    if "." + kind in DB_EXT or kind == "sqlite":
        headers, rows, details = select(path, spec)
        meta.update(details, locator="query record (1-based)")
    elif kind in ("json", "jsonl"):
        if kind == "json":
            data = read_json(path)
            for key in spec.get("keys", []):
                data = data[key]
        else:
            data = [json.loads(line, parse_constant=bad_number, object_pairs_hook=_unique_keys) for line in
                    path.read_text(encoding="utf-8-sig").splitlines()]
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise ValueError("expected a non-empty JSON array of records")
        headers = list(data[0])
        rows = []
        for i, row in enumerate(data, 1):
            if not isinstance(row, dict) or set(row) != set(headers):
                raise ValueError(f"JSON record {i}: inconsistent fields")
            rows.append([row[h] for h in headers])
        meta.update(locator="JSON record (1-based)", keys=spec.get("keys", []))
    else:
        skip = spec.get("skip", 0)
        if type(skip) is not int or skip < 0 or type(spec.get("header", True)) is not bool:
            raise ValueError("skip needs a nonnegative integer and header needs true/false")
        if kind == "xlsx":
            try:
                import openpyxl
            except ImportError as exc:
                raise ImportError("XLSX requires openpyxl. Supply an authorized CSV export or install openpyxl") from exc
            book = openpyxl.load_workbook(path, read_only=True, data_only=False)
            try:
                sheet = book[spec["sheet"]]
                data = []
                for line in sheet.iter_rows(min_row=skip + 1):
                    if any(c.data_type in ("e", "f") for c in line):
                        raise ValueError("formula or Excel error: verify cell values before extraction")
                    data.append([None if c.value is None else str(c.value) for c in line])
                meta["sheet"] = sheet.title
            finally:
                book.close()
        else:
            if "." + kind not in TAB_EXT and "delimiter" not in spec:
                raise ValueError(f"unrecognized format {kind}, specify format")
            sep = spec.get("delimiter", {"tsv": "\t", "psv": "|"}.get(kind, ","))
            encoding = spec.get("encoding", "utf-8-sig")
            try:
                with path.open("r", encoding=encoding, newline="") as fp:
                    data = list(csv.reader(fp, delimiter=sep, strict=True))[skip:]
            except UnicodeDecodeError as exc:
                raise ValueError(f"{spec['path']}: decoding with {encoding} failed. "
                                 f"Check the source encoding and specify encoding explicitly. {exc}") from exc
            meta.update(delimiter=sep, encoding=encoding)
        if spec.get("header", True):
            if "columns" in spec or not data:
                raise ValueError("missing header or conflicting columns; use header:false for headerless files")
            headers, rows = data[0], data[1:]
            skip += 1
        else:
            headers, rows = spec["columns"], data
        meta.update(locator="sheet row or delimited record = _row + offset", offset=skip)
    if (not isinstance(headers, list) or not headers or any(not isinstance(h, str) or not h.strip()
            for h in headers) or len(headers) != len(set(headers))):
        raise ValueError("headers must be unique nonempty strings")
    for i, row in enumerate(rows, 1):
        if len(row) != len(headers):
            raise ValueError(f"record {i}: expected {len(headers)} fields, got {len(row)}")
        for j, v in enumerate(row):
            if v is None:
                continue
            if not isinstance(v, (str, int, float)) or (isinstance(v, float) and not math.isfinite(v)):
                raise ValueError(f"record {i}, {headers[j]}: unsupported or non-finite value")
            if not typed:
                row[j] = str(v)
    meta.update(headers=headers, rows=len(rows))
    return headers, rows, meta


def reconcile(primary, other, check):
    """Compare multisets, retaining multiplicity and row positions on both sides."""
    h1, r1, _ = primary
    h2, r2, _ = other
    mapping = check.get("map", {h: h for h in h1})
    nums = set(check.get("numeric", []))
    if not mapping or len(set(mapping.values())) != len(mapping) or nums - set(mapping):
        raise ValueError("need one-to-one map and numeric subset of mapped primary fields")

    def project(headers, rows, names):
        cols = [headers.index(name) for name in names]
        result = {}
        for i, row in enumerate(rows, 1):
            key = []
            for label, j in zip(mapping, cols):
                value = row[j]
                if value is not None and label in nums:
                    try:
                        value = Decimal(value)
                    except InvalidOperation as e:
                        raise ValueError(f"non-numeric record {i}, {headers[j]}: {value}") from e
                    if not value.is_finite():
                        raise ValueError(f"non-finite record {i}, {headers[j]}")
                key.append(value)
            result.setdefault(tuple(key), []).append(i)
        return result

    left = project(h1, r1, mapping)
    right = project(h2, r2, mapping.values())
    differences = []
    matches = 0
    for key in dict.fromkeys([*left, *right]):
        a, b = left.get(key, []), right.get(key, [])
        matches += min(len(a), len(b))
        if len(a) != len(b):
            differences.append({"values": [str(x) if isinstance(x, Decimal) else x for x in key],
                                "primary_records": a, "other_records": b, "delta": len(a) - len(b)})
    return {"map": mapping, "numeric": sorted(nums), "matched": matches, "primary_n": len(r1),
            "other_n": len(r2), "equal_on_projection": not differences, "differences": differences}


class JoinedRows(list):
    """Keep primary ordinals intact until clean.run can log each actual removal once."""
    def __init__(self, rows):
        super().__init__(list(row) for row in rows)
        self.links = [[] for _ in rows]
        self.steps, self.exclusions, self.origins = [], {}, {}
        self.warnings, self.errors = [], []


def _join(headers, rows, spec, read, out):
    jid = f"J{len(rows.steps)+1}"
    if not isinstance(spec, dict):
        raise ValueError(f"{jid}: join requires a configuration object")
    unknown = set(spec) - set("source on select how validate trim numeric missing duplicates required evidence".split())
    if unknown:
        raise ValueError(f"{jid}: unknown join properties {sorted(unknown)}")
    how, mode = spec.get("how", "left"), spec.get("validate", "many_to_one")
    policy = spec.get("duplicates", "error")
    if (how not in ("left", "inner") or mode not in ("many_to_one", "one_to_one") or
            policy not in ("error", "identical", "first", "last")):
        raise ValueError(f"{jid}: invalid join how, validate or duplicates")
    if not all(isinstance(spec.get(k, False), bool) for k in ("trim", "required")):
        raise ValueError(f"{jid}: trim and required must be boolean")
    right_h, right, meta = read(spec["source"])
    on = spec.get("on")
    if isinstance(on, str):
        on = {on:on}
    if isinstance(on, list):
        on = {k:k for k in on}
    if (not isinstance(on, dict) or not on or len(set(on.values())) != len(on)
            or set(on) - set(headers) or set(on.values()) - set(right_h)):
        raise ValueError(f"{jid}: missing or invalid join keys {on}")
    select = spec.get("select", {name:name for name in right_h if name not in on.values()})
    if isinstance(select, list):
        select = {k:k for k in select}
    if (not isinstance(select, dict) or not select or set(select) - set(right_h)
            or any(not isinstance(k, str) or not k.strip() for k in select.values())
            or len(set(select.values())) != len(select) or set(select.values()) & (set(headers) | {"_row"})):
        raise ValueError(f"{jid}: choose existing right columns and unique new names with select")
    for option in ("numeric", "missing"):
        values = spec.get(option, [])
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError(f"{jid}.{option}: expected a string array")
    numeric, missing = set(spec.get("numeric", [])), set(spec.get("missing", [])) | {None, ""}
    if numeric - set(on):
        raise ValueError(f"{jid}: numeric must name left join keys")

    def key(row, indices, side, i):
        values = []
        for name, col in zip(on, indices):
            v = row[col]
            if v is not None and spec.get("trim"):
                v = v.strip()
            if v in missing:
                return None
            if name in numeric:
                try:
                    v = Decimal(v)
                    if not v.is_finite():
                        raise InvalidOperation
                except InvalidOperation as err:
                    raise ValueError(f"{jid}: non-numeric {side} key {name}, record {i}") from err
            values.append(v)
        return tuple(values)

    left_idx = [headers.index(n) for n in on]
    right_idx = [right_h.index(n) for n in on.values()]
    selected = [right_h.index(n) for n in select]
    index, absent = {}, []
    for i, r in enumerate(right, 1):
        k = key(r, right_idx, "right", i)
        if k is None:
            absent.append(i)
        else:
            index.setdefault(k, []).append(i)
    repeats = [ids for ids in index.values() if len(ids) > 1]
    conflicts = [ids for ids in repeats if any(right[n-1] != right[ids[0]-1] for n in ids[1:])]
    detail = dict(id=jid, source=meta, on=on, select=select, how=how, validate=mode, duplicates=policy,
                  right_missing_key=absent, repeated_right_keys=repeats, conflicting_right_keys=conflicts)
    if (repeats and policy == "error") or (conflicts and policy == "identical"):
        write_json(out / "joins.json", [*rows.steps, dict(detail, status="failed")])
        raise ValueError(f"{jid}: duplicate right keys at records {repeats[0][:8]}, see joins.json")
    if repeats:
        rows.warnings.append(f"{jid} 右表 {len(repeats)} 组重复键，按 {policy} 处理，位置见 joins.json。")
    seen, used, unmatched = {}, set(), []
    before = len(rows) - len(rows.exclusions)
    for i, row in enumerate(rows, 1):
        target = None
        if i not in rows.exclusions:
            k = key(row, left_idx, "left", i)
            if k is not None:
                if k in seen and mode == "one_to_one":
                    raise ValueError(f"{jid}: one_to_one violated by left records {seen[k]} and {i}")
                seen[k] = i
                if k in index:
                    target = index[k][-1 if policy == "last" else 0]
                    used.add(target)
            if target is None:
                unmatched.append(i)
                if how == "inner":
                    rows.exclusions[i] = jid
        rows.links[i-1].append(target)
        row.extend([None]*len(selected) if target is None else [right[target-1][j] for j in selected])
    if unmatched:
        messages = rows.errors if spec.get("required") else rows.warnings
        messages.append(f"{jid} 左表 {len(unmatched)}/{before} 条无匹配，按 {how} 处理。")
    if absent:
        rows.warnings.append(f"{jid} 右表 {len(absent)} 条键缺失，未参与匹配。")
    after = len(rows) - len(rows.exclusions)
    detail.update(before=before, rows=after, dropped=before-after, matched=before-len(unmatched),
                  match_rate=(before-len(unmatched))/before if before else None,
                  unmatched_left=unmatched, unused_right=[n for n in range(1,len(right)+1) if n not in used],
                  status="partial" if unmatched and spec.get("required") else "ok")
    rows.steps.append(detail)
    rows.origins.update({name:len(rows.steps)-1 for name in select.values()})
    headers.extend(select.values())


def prepare(raw, plan, out, read):
    """Sequential left/inner lookups. Never silently expand the observation unit."""
    specs = plan.get("joins", [])
    if not isinstance(specs, list):
        raise ValueError("joins must be an array")
    if not specs:
        return raw
    headers, primary, meta = raw
    headers, rows = list(headers), JoinedRows(primary)
    for spec in specs:
        _join(headers, rows, spec, read, out)
        write_json(out / "joins.json", rows.steps)
    save_csv(out / "join_lineage.csv", ["_row", *[s["id"] for s in rows.steps], "excluded_by"],
             ([i, *links, rows.exclusions.get(i)] for i, links in enumerate(rows.links, 1)))
    view = headers[:]
    if "_row" in view:
        alias = "_source_row"
        while alias in view:
            alias = "_" + alias
        view[view.index("_row")] = alias
    save_csv(out / "joined.csv", ["_row", *view], ([i,*row] for i,row in enumerate(rows,1)))
    brief = [{k:s[k] for k in ("id","how","before","matched","match_rate","dropped","rows","status")}
             for s in rows.steps]
    return headers, rows, dict(meta, headers=headers, joins=brief)
