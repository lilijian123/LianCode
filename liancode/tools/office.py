"""Create-only Office tools. The model provides content, never templates, scripts or URLs."""

import asyncio
import math
import re
from io import BytesIO
from pathlib import Path, PureWindowsPath

from .workspace import EXCLUDED


def _text(limit):
    return {"type": "string", "minLength": 1, "maxLength": limit}


def _list(item, limit, minimum=1):
    return {"type": "array", "items": item, "minItems": minimum, "maxItems": limit}


_SECTION = {
    "type": "object", "additionalProperties": False, "required": ["heading"],
    "properties": {
        "heading": _text(120), "paragraphs": _list(_text(4000), 20), "bullets": _list(_text(400), 30),
        "table": dict(_list(_list(_text(180), 7), 50, 2), description="矩形表格，第一行为表头"),
    },
}
_CHART = {
    "type": "object", "additionalProperties": False, "required": ["label", "categories", "values"],
    "description": "可编辑柱状图，label 含单位。图表页最多 3 条要点、每条 30 字，只使用已确认的数据。",
    "properties": {"label": _text(22), "categories": _list(_text(6), 5, 2),
                   "values": _list({"type": "number", "minimum": 0, "maximum": 999999}, 5, 2)},
}
_SLIDE = {
    "type": "object", "additionalProperties": False, "required": ["title", "bullets"],
    "properties": {"title": _text(40), "bullets": _list(_text(56), 5), "notes": _text(1800), "chart": _CHART},
}
OFFICE_TOOLS = {
    "create_docx": ("新建可编辑 Word 文档，每节至少含正文、列表或表格之一", {
        "path": "工作区内新文件相对路径，后缀 .docx", "title": _text(160), "sections": _list(_SECTION, 40),
    }, True),
    "create_pptx": ("新建可编辑 PowerPoint，自动加一页封面，slides 只写内容页", {
        "path": "工作区内新文件相对路径，后缀 .pptx", "title": _text(56),
        "subtitle": {"type": "string", "maxLength": 85, "default": ""}, "slides": _list(_SLIDE, 40),
    }, True),
}
OFFICE_SUFFIXES = {".docx", ".pptx"}
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])\s*(?:\..*)?$", re.I)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff\u202a-\u202e\u2066-\u2069]")


def office_path(project: Path, raw: str, *, create=None) -> Path:
    """Check Windows path syntax even on Unix. Never resolve a supplied UNC or drive path."""
    relative = PureWindowsPath(raw)
    suffix = relative.suffix.lower()
    blocked = EXCLUDED | {".harness", ".liancode"}
    if (relative.anchor or not relative.parts or _CONTROL.search(raw) or re.search(r'[<>:"|?*\r\n\t]', raw)
            or any(part == ".." or part.casefold() in blocked or part.endswith((" ", ".")) or _RESERVED.fullmatch(part)
                   for part in relative.parts)):
        raise ValueError("请指定工作区内普通文件的相对路径，不可使用系统目录、保留名或上级路径")
    if suffix not in OFFICE_SUFFIXES or (create and suffix != "." + create.removeprefix("create_")):
        raise ValueError("文件后缀与所选办公工具不符，请使用 .docx 或 .pptx")
    path = project.joinpath(*relative.parts)
    if path.resolve() != path or not path.is_relative_to(project):
        raise ValueError("不能通过链接或项目外路径读写办公文件")
    if create and path.exists():
        raise ValueError(f"{relative.name} 已存在，请指定新文件名，不会覆盖原文件")
    return path


def _chart_outline(slide):
    chart = slide["chart"]
    labels, numbers = chart["categories"], chart["values"]
    if len(labels) != len(numbers) or len(set(labels)) != len(labels) or not all(map(math.isfinite, numbers)):
        raise ValueError("图表分类不能重复，每个分类需要一个有效数值")
    if len(slide["bullets"]) > 3 or any(len(point) > 30 for point in slide["bullets"]):
        raise ValueError("图表页最多 3 条要点，每条不超过 30 字")
    # Labels also become cells in the chart's embedded XLSX, never formulas or hyperlinks.
    for value in [chart["label"], *labels]:
        if not value.strip() or re.search(r"^\s*[=+@-]|:|[{}]", value):
            raise ValueError("图表名称及分类仅支持普通文字")
    yield chart["label"]
    for category, value in zip(labels, numbers, strict=True):
        yield f"{category}：{value}"


def office_amount(name, data):
    return f"{len(data['sections'])} 节" if name == "create_docx" else f"{len(data['slides']) + 1} 页（含封面）"


def office_outline(name, data):
    """Produce the same content for validation and the human-readable approval."""
    lines = [data["title"]]
    if name == "create_docx":
        for section in data["sections"]:
            if not any(section.get(field) for field in ("paragraphs", "bullets", "table")):
                raise ValueError("每节至少需要正文、列表或表格之一")
            lines.append(section["heading"])
            lines.extend(section.get("paragraphs", []))
            lines.extend(section.get("bullets", []))
            table = section.get("table", [])
            for row in table:
                if len(row) != len(table[0]) or any(not cell.strip() for cell in row):
                    raise ValueError("表格各行列数须与表头一致，且单元格不能为空")
                lines.append("  |  ".join(row))
    else:
        if data["subtitle"]:
            lines.append(data["subtitle"])
        for page, slide in enumerate(data["slides"], 2):
            if not slide["title"].strip() or any(not point.strip() for point in slide["bullets"]):
                raise ValueError("页面标题和要点不能为空")
            lines.append(f"第 {page} 页：{slide['title']}")
            lines.extend("• " + point for point in slide["bullets"])
            if "chart" in slide:
                lines.extend(_chart_outline(slide))
            if "notes" in slide:
                if not slide["notes"].strip():
                    raise ValueError("讲者备注不能为空")
                lines.append("讲者备注：" + slide["notes"])
        if any(re.search(r"[\r\n\t]", line) for line in lines):
            raise ValueError("演示文稿请将每个要点写成单独一项，不要插入换行或制表符")
    if any(not line.strip() or _CONTROL.search(line) for line in lines):
        raise ValueError("办公内容不能为空或包含非法控制字符")
    if sum(map(len, lines)) > 100_000:
        raise ValueError("单个文件限 10 万字符，请分册生成")
    content = "\n".join(lines)
    return content if len(content) <= 8000 else content[:8000] + "\n[仅显示预览片段]"


def _render(name, data):
    from .office_formats import make_document, make_presentation

    package = make_document(data) if name == "create_docx" else make_presentation(data)
    props = package.core_properties
    props.title, props.author, props.last_modified_by, props.comments = data["title"], "LianCode", "LianCode", ""
    buffer = BytesIO()
    package.save(buffer)
    return buffer.getvalue()


async def create_office(project, name, data):
    # The background thread never writes. Cancellation during rendering cannot create a late artifact.
    payload = await asyncio.to_thread(_render, name, data)
    path = office_path(project, data["path"], create=name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as output:
        output.write(payload)
    amount = office_amount(name, data)
    return f"已创建 {path.relative_to(project).as_posix()}，{amount}，{len(payload):,} 字节"


def _document_lines(read):
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    body = read("word/document.xml").find(ns + "body")
    if body is None:
        raise ValueError("Word 正文缺失")

    def visible_text(block):
        return "".join(t.text or "" for t in block.iter(ns + "t")
                       if t.getparent().find(ns + "rPr/" + ns + "vanish") is None)

    for item in body:
        if item.tag == ns + "p":
            yield visible_text(item)
        elif item.tag == ns + "tbl":
            for row in item.iterfind(ns + "tr"):
                yield " | ".join(visible_text(cell) for cell in row.iterfind(ns + "tc"))


def _presentation_lines(read):
    ns = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
    drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    rel_id = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    chart_ns = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"

    def targets(rels, pattern):
        return {item.get("Id"): item.get("Target") for item in read(rels)
                if item.get("TargetMode") != "External" and re.fullmatch(pattern, item.get("Target", ""))}

    def visible(element):
        # A hidden group also hides its nested text boxes, tables and charts.
        for ancestor in (element, *element.iterancestors()):
            props = ancestor.find("*/" + ns + "cNvPr")
            if props is not None and props.get("hidden") in ("1", "true"):
                return False
        return True

    def text(element):
        return "".join(t.text or "" for t in element.iter(drawing + "t"))

    slides = targets("ppt/_rels/presentation.xml.rels", r"slides/slide[0-9]+\.xml")
    ids = read("ppt/presentation.xml").findall(ns + "sldIdLst/" + ns + "sldId")
    if not ids or len(ids) > 200:
        raise ValueError("内容页缺失或超过 200 页")
    for index, entry in enumerate(ids, 1):
        part = slides[entry.get(rel_id)]
        slide = read("ppt/" + part)
        if slide.get("show") in ("0", "false"):
            continue
        yield f"第 {index} 页"
        for shape in filter(visible, slide.iter(ns + "sp")):
            properties = shape.find(ns + "nvSpPr/" + ns + "cNvPr")
            name = properties.get("name", "") if properties is not None else ""
            for paragraph in shape.iter(drawing + "p"):
                line = text(paragraph)
                # Omit only our standalone layout markers, not numbers in a normal text box.
                if (name == "页码" or re.fullmatch(r"序号 \d+", name)) and line.isdecimal():
                    continue
                yield "• " + line if re.fullmatch(r"要点 \d+", name) else line
        for table in filter(visible, slide.iter(drawing + "tbl")):
            for row in table.iterfind(drawing + "tr"):
                yield " | ".join(text(cell) for cell in row.iterfind(drawing + "tc"))
        rels = None
        for chart in filter(visible, slide.iter(chart_ns + "chart")):
            if rels is None:
                rels = targets(f"ppt/slides/_rels/{part.split('/')[-1]}.rels", r"\.\./charts/chart[0-9]+\.xml")
            chart_part = rels.get(chart.get(rel_id))
            if not chart_part:
                continue
            for series in read("ppt/" + chart_part[3:]).iter(chart_ns + "ser"):
                yield series.findtext(chart_ns + "tx//" + chart_ns + "v", default="")
                categories = series.findall(chart_ns + "cat//" + chart_ns + "pt")
                values = {p.get("idx"): p.findtext(chart_ns + "v")
                          for p in series.findall(chart_ns + "val//" + chart_ns + "pt")}
                for p in categories:
                    if p.get("idx") in values:
                        yield f"{p.findtext(chart_ns + 'v')}：{values[p.get('idx')]}"


def office_text(path):
    """Only selected local XML parts. Never extract archives or load linked files and workbooks."""
    from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
    from zlib import error as CompressionError

    from lxml import etree

    if path.stat().st_size > 24 * 1024 * 1024:
        raise ValueError("办公文件超过 24 MiB，请在本地办公软件中查看")
    try:
        with ZipFile(path) as package:
            budget = 5 * 1024 * 1024

            def read(part):
                nonlocal budget
                info = package.getinfo(part)
                if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                    raise ValueError("不支持该办公文件的压缩格式")
                budget -= info.file_size
                if budget < 0:
                    raise ValueError("办公文件正文超过预览上限")
                parser = etree.XMLParser(load_dtd=False, resolve_entities=False, no_network=True)
                root = etree.fromstring(package.read(part), parser)
                if root.getroottree().docinfo.doctype:
                    raise ValueError("无法读取含自定义文档类型的办公文件")
                return root

            lines = _document_lines(read) if path.suffix.lower() == ".docx" else _presentation_lines(read)
            return "\n".join(line for line in lines if line.strip())
    except (BadZipFile, CompressionError, EOFError, KeyError, RuntimeError, etree.XMLSyntaxError) as exc:
        raise ValueError("无法读取办公文件，请确认文件完整且未加密") from exc
