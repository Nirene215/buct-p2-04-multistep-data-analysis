"""Local-only output copies and read-back checks. No conversion by renaming."""
import csv
import hashlib
import json
import posixpath
import re
import shutil
import struct
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path, PureWindowsPath

from sources import digest, read_json, write_json


def local(root, name):
    """Check both Windows and POSIX syntax even when running on the other OS."""
    if not isinstance(name, str) or not name.strip() or name.startswith(("/", "\\")):
        raise ValueError("需要相对文件路径")
    if re.search(r'[<>:"|?*\x00-\x1f\\]', name):
        raise ValueError("路径只能使用正斜线且不能包含盘符、控制符或通配符")
    path = root.resolve()
    for part in name.split("/"):
        if not part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved():
            raise ValueError("路径含空段、上级目录或保留名")
        path = path / part
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("路径经过符号链接或重定向")
    return path


def _png(stream):
    if stream.read(8) != b"\x89PNG\r\n\x1a\n":
        raise ValueError("PNG 签名错误")
    image = zlib.decompressobj()
    pixels = 0
    header = False
    while True:
        size, tag = struct.unpack(">I4s", stream.read(8))
        if size > 2**27:
            raise ValueError("PNG 块超出检查上限")
        block = stream.read(size)
        if len(block) != size or struct.unpack(">I", stream.read(4))[0] != zlib.crc32(block, zlib.crc32(tag)):
            raise ValueError("PNG 块损坏")
        if not header:
            if tag != b"IHDR" or size != 13 or not all(struct.unpack(">II", block[:8])):
                raise ValueError("PNG 缺少有效尺寸")
            header = True
        elif tag == b"IDAT":
            while block:
                pixels += len(image.decompress(block, 1048576))
                block = image.unconsumed_tail
                if pixels > 2**29:
                    raise ValueError("PNG 像素数据超出检查上限")
        elif tag == b"IEND":
            if size or not image.eof or not pixels:
                raise ValueError("PNG 像素数据缺失或截断")
            return


def probe(path):
    """Open the actual file and parse common machine-readable formats."""
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("缺失、空文件或非普通文件")
    suffix = path.suffix.lower()
    with path.open("rb") as stream:
        if suffix == ".png":
            return _png(stream)
        if suffix in (".jpg", ".jpeg", ".pdf"):
            pdf = suffix == ".pdf"
            if not stream.read(8).startswith(b"%PDF-" if pdf else b"\xff\xd8\xff"):
                raise ValueError("文件头错误")
            stream.seek(max(0, path.stat().st_size - 1024))
            if (b"%%EOF" if pdf else b"\xff\xd9") not in stream.read():
                raise ValueError("文件截断")
            return
        if suffix == ".svg":
            root = ET.parse(stream).getroot()
            if root.tag.split("}")[-1] != "svg":
                raise ValueError("不是 SVG 文档")
            visible = {"circle","ellipse","image","line","path","polygon","polyline","rect","text","use"}
            if not any(n.tag.split("}")[-1] in visible for n in root.iter()):
                raise ValueError("SVG 缺少图形与文字")
            return
        if suffix in (".zip", ".xlsx", ".docx", ".pptx"):
            with zipfile.ZipFile(stream) as archive:
                if not archive.namelist() or archive.testzip():
                    raise ValueError("空压缩包或校验失败")
                xml = {".xlsx":"xl/workbook.xml", ".docx":"word/document.xml",
                       ".pptx":"ppt/presentation.xml"}.get(suffix)
                if xml:
                    ET.fromstring(archive.read(xml))
            return
    if suffix == ".json":
        json.dumps(read_json(path), allow_nan=False)
    elif suffix in (".csv", ".tsv", ".jsonl", ".txt", ".md", ".sql", ".py", ".html"):
        with path.open(encoding="utf-8-sig", newline="") as stream:
            if suffix in (".csv", ".tsv"):
                reader = csv.reader(stream, delimiter="," if suffix == ".csv" else "\t", strict=True)
                header = next(reader, [])
                if not any(cell.strip() for cell in header) or any(len(row) != len(header) for row in reader):
                    raise ValueError("空表头或记录宽度不一致")
            else:
                count = 0
                for line in stream:
                    if line.strip():
                        count += 1
                        if suffix == ".jsonl":
                            json.dumps(json.loads(line), allow_nan=False)
                if not count:
                    raise ValueError("只有空白字符")


def _report(source, name):
    # A copy at a different depth needs different Markdown links.
    def link(match):
        ref = match.group(1)
        if ref.startswith(("#", "/")) or ":" in ref or ".." in ref.split("/"):
            return match.group()
        relative = posixpath.relpath(source.parent.name + "/" + ref, posixpath.dirname(name) or ".")
        return "](" + relative + ")"
    text = source.read_text(encoding="utf-8")
    return re.sub(r"\]\(([^)\s]+)\)", link, text).encode("utf-8")


class Copies:
    """Own only files created by this pipeline with unchanged content."""
    registry = "delivery.json"

    def __init__(self, out):
        self.out = out.resolve()
        self.index = local(self.out, self.registry)
        self.records = read_json(self.index) if self.index.is_file() else {}
        self.owned = {k: v["sha256"] for k, v in self.records.items()}
        self.requested = {}
        self.targets = {}

    def previous(self, name, current):
        # Only trust a sealed prior run of the same case.
        if name in self.owned or not (self.out / "contract.json").is_file():
            return False
        for older in sorted(self.out.parent.glob("run-*"), reverse=True):
            if older == self.out or older.is_symlink() or not re.fullmatch(r"run-\d+", older.name):
                continue
            try:
                entries = read_json(local(older, "manifest.json"))["files"]
                for path in (self.registry, "contract.json", "snapshot/case.json"):
                    if digest(local(older, path)) != entries[path]:
                        raise ValueError("清单不匹配")
                if any(digest(local(self.out, path)) != entries[path]
                       for path in ("contract.json", "snapshot/case.json")):
                    continue
                last = read_json(local(older, self.registry))
                if name in last:
                    return current == last[name]["sha256"]
            except (KeyError, TypeError, OSError, ValueError):
                continue
        return False

    def copy(self, name, origin):
        source = local(self.out, origin)
        dest = local(self.out.parent, name)
        if source == dest:
            probe(source)
            return
        if (re.match(r"(?i)^(?:run-\d+|result\.json(?:\.new)?)(?:/|$)", name)
                or any(part.startswith(".") for part in name.split("/"))):
            raise ValueError("不能改写运行目录、隐藏文件或根结果")
        if source.suffix.lower() != dest.suffix.lower():
            raise ValueError("不能靠修改扩展名转换文件格式")
        if dest in self.targets and self.targets[dest] != name:
            raise ValueError("多个不同路径在当前文件系统上指向同一文件")
        if name in self.requested:
            if self.requested[name] != origin:
                raise ValueError("同一目标对应多个来源")
            return
        probe(source)
        dest.parent.mkdir(exist_ok=True, parents=True)
        content = _report(source, name) if origin == "report.md" else None
        token = hashlib.sha256(content).hexdigest() if content is not None else digest(source)
        if dest.exists():
            if not dest.is_file():
                raise ValueError("目标不是普通文件")
            current = digest(dest)
            if self.owned.get(name) != current and not self.previous(name, current):
                raise ValueError("目标已存在且并非未更改的同案例副本，拒绝覆盖")
        else:
            current = None
        if current != token:
            # A sibling temporary file ensures malformed/truncated writes do not replace good copies.
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as handle:
                    tmp = Path(handle.name)
                    if content is not None:
                        handle.write(content)
                    else:
                        with source.open("rb") as src:
                            shutil.copyfileobj(src, handle)
                if digest(tmp) != token:
                    raise ValueError("复制期间来源文件发生变化")
                if (current is None and dest.exists()) or (current is not None and digest(dest) != current):
                    raise ValueError("复制期间目标文件发生变化")
                tmp.replace(dest)
            finally:
                if tmp is not None:
                    tmp.unlink(missing_ok=True)
        self.requested[name] = origin
        self.targets[dest] = name
        self.records[name] = {"source":origin, "sha256":token}
        self.owned[name] = token

    def save(self):
        if self.records:
            local(self.out, self.registry + ".new")
            write_json(self.index, self.records)


def refresh(out):
    """Synchronize copies after rendering the final report and audit."""
    problems = []
    try:
        copies = Copies(out)
        for name, row in copies.records.items():
            try:
                copies.copy(name, row["source"])
            except Exception as exc:
                problems.append(f"{name}: {exc}")
        copies.save()
    except Exception as exc:
        problems.append(f"delivery.json: {exc}")
    return problems
