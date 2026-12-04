import re

from ..tools import ApprovalDenied, schema


def extract_candidates(text):
    candidates = []
    for line in text.splitlines():
        match = re.match(r"(?i)^\s*(?:请)?(记住|以后|项目约定|参考|remember\b|from now on\b)\s*[：:，,]?\s*(.+)$", line)
        if not match:
            continue
        marker, note = match.groups()
        kind = "reference" if marker == "参考" else "project" if marker == "项目约定" else "preference"
        candidates.append({"kind": kind, "text": note.strip()})
    return candidates


def register_memory_tools(registry, store, project, prompt):
    candidates = extract_candidates(prompt)

    async def extract(_):
        if not candidates:
            return "本轮未发现明确的长期约定"
        return "\n".join(f"- {item['kind']} · {item['text']}" for item in candidates)

    async def consolidate(_):
        groups = {}
        duplicates = {}
        for row in store.memories(str(project)):
            key = " ".join(row["body"].casefold().split())
            first = groups.setdefault(key, row)
            if (first["id"] != row["id"] and first["enabled"] == row["enabled"]
                    and (first["pinned"] or not row["pinned"])):
                duplicates[row["id"]] = first["id"]
        if not duplicates:
            return "当前项目没有可合并的重复记忆"
        preview = "\n".join(f"#{remove} 合并至 #{keep}" for remove, keep in duplicates.items())
        description = f"合并项目重复记忆\n{project}\n{preview}"
        answer = await registry.approve(description) if registry.approve is not None else False
        if not answer:
            raise ApprovalDenied(answer=answer)
        for key in duplicates:
            store.delete_memory(str(project), key)
        return f"已合并 {len(duplicates)} 条重复记忆\n{preview}"

    registry.add(schema("extract_memory", "从本轮用户输入提取可长期复用的候选约定", {}),
                 "记忆", False, extract)
    registry.add(schema("consolidate_memory", "合并当前项目的重复长期记忆", {}),
                 "记忆", True, consolidate)
    return candidates
