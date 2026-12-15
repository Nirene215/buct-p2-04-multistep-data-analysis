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
    return json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=bad_number)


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
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}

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
            data = [json.loads(line, parse_constant=bad_number) for line in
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
            import openpyxl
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
            with path.open("r", encoding=encoding, newline="") as fp:
                data = list(csv.reader(fp, delimiter=sep, strict=True))[skip:]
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
