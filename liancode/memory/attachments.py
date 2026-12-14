"""Resolve explicit desktop references for the current model turn."""

import asyncio
import base64
import binascii
import json
from itertools import islice
from pathlib import Path

from ..tools.git import inspect_git
from ..tools.office import OFFICE_SUFFIXES, office_path, office_text
from ..tools.workspace import EXCLUDED, source_files
from .context import excerpt

IMAGE_LIMIT = 4 * 1024 * 1024
TEXT_LIMIT = 64 * 1024
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
DIFF = "Git Diff"
OUTPUT = "近期终端/测试输出"


def validate_attachments(values):
    if not isinstance(values, list) or len(values) > 8:
        raise ValueError("每条消息最多附加 8 项上下文")
    images = 0
    items = []
    for item in values:
        if not isinstance(item, dict) or not isinstance(name := item.get("name"), str) or not 1 <= len(name) <= 512:
            raise ValueError("上下文名称无效")
        kind = item.get("kind")
        if kind not in ("file", "directory", "diff", "output", "text", "image"):
            raise ValueError("上下文类型无效")
        entry = {"kind": kind, "name": name}
        if kind in ("text", "image"):
            data = item.get("data")
            if not isinstance(data, str):
                raise ValueError("附件内容无效")
            if kind == "text" and len(data.encode()) > TEXT_LIMIT:
                raise ValueError("拖入的文本文件最多 64 KiB")
            if kind == "image":
                header, _, encoded = data.partition(",")
                if header not in {f"data:{mime};base64" for mime in IMAGE_TYPES}:
                    raise ValueError("图片格式仅支持 PNG、JPEG、WebP 和 GIF")
                if len(encoded) > (IMAGE_LIMIT + 2) // 3 * 4:
                    raise ValueError("每条消息的图片总大小最多 4 MiB")
                try:
                    length = len(base64.b64decode(encoded, validate=True))
                except (ValueError, binascii.Error) as error:
                    raise ValueError("图片内容无效") from error
                images += length
                if not length or images > IMAGE_LIMIT:
                    raise ValueError("每条消息的图片总大小最多 4 MiB")
            entry["data"] = data
        items.append(entry)
    return items


def context_choices(project, query, *, selected_task):
    def score(name):
        target = name.casefold()
        if query in target:
            return (not target.startswith(query), len(target), target)
        end = -1
        for character in query:
            end = target.find(character, end + 1)
            if end < 0:
                return None
        return (2, len(target), target)

    query = query.strip().casefold()
    shortcuts = []
    if project:
        shortcuts.append(("diff", DIFF))
    if selected_task:
        shortcuts.append(("output", OUTPUT))
    rows = [(kind, name) for kind, name in shortcuts if score(name) is not None]
    if project:
        folders = set()
        candidates = []
        for path in source_files(project, skip={project / ".harness"}):
            candidates.append(("file", path.relative_to(project).as_posix()))
            folders.update(folder.relative_to(project).as_posix()
                           for folder in path.parents if folder != project and folder.is_relative_to(project))
        candidates.extend(("directory", folder) for folder in folders)
        hits = [(match, name, kind) for kind, name in candidates if (match := score(name)) is not None]
        rows.extend((kind, name) for _, name, kind in sorted(hits)[:30 - len(rows)])
    return [{"kind": kind, "name": name} for kind, name in rows]


def _read_reference(project, kind, name):
    if kind == "file" and Path(name).suffix.lower() in OFFICE_SUFFIXES:
        return office_text(office_path(project, name))
    path = (project / name).resolve()
    if (not path.is_relative_to(project) or path != project / name
            or any(part in EXCLUDED | {".harness"} for part in Path(name).parts)):
        raise ValueError("引用路径超出项目范围")
    if kind == "directory":
        if not path.is_dir():
            raise ValueError("目录不存在")
        return "\n".join(item.relative_to(path).as_posix()
                         for item in islice(source_files(path, skip={path / ".harness"}), 70)) or "目录为空"
    with path.open("rb") as source:
        sample = source.read(TEXT_LIMIT + 1)
    if b"\0" in sample:
        raise ValueError("二进制文件无法作为文本引用")
    return sample.decode("utf-8", errors="replace")


async def resolve_attachments(store, task, project, attachments, context_tokens):
    budget = max(400, min(18000, context_tokens // 3))
    section_limit = max(200, budget // max(1, len(attachments)))
    sections = []
    images = []
    for item in attachments:
        kind, name = item["kind"], item["name"]
        if kind == "image":
            images.append(item["data"])
            sections.append(f"图片附件 {json.dumps(name, ensure_ascii=False)}")
            continue
        try:
            if kind == "text":
                content = item["data"]
            elif kind == "output":
                records = store.events(task, "check")
                content = "\n\n".join(str(record["data"]) for record in records[-3:]) or "本对话暂无终端或测试输出"
            elif kind == "diff":
                content, _ = await inspect_git(project, project, "diff_preview", {})
                status, _ = await inspect_git(project, project, "git_status", {})
                content = f"{status}\n\n{content}"
            else:
                content = await asyncio.to_thread(_read_reference, project, kind, name)
        except (OSError, ValueError) as error:
            content = f"无法读取引用：{error}"
        sections.append(f"{kind} {json.dumps(name, ensure_ascii=False)}\n{excerpt(content, section_limit)}")
    return "\n\n".join(sections), images
