import json
import re
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..preferences import workbench_settings
from ..storage import memory_terms


MEMORY_KINDS = ("decision", "pitfall", "preference")
MAX_MEMORY_FILE = 1024 * 1024
CREDENTIAL = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{12,}"
    r"|(?i:\bbearer[ \t]+[\w./+=-]+|\b\w+://[^\s/:@]+:[^\s/@]+@"
    r"|\b[\w-]*?(?:api[ _-]?key|(?:access|auth|refresh)[ _-]?token|token|pass(?:word|wd)|secret|authorization)"
    r"['\"]?[ \t]*[:=][ \t]*[^\s])"
)


def prepare_project_memory(kind, title, body):
    title, body = title.strip(), body.strip()
    if not body:
        raise ValueError("记忆不能为空")
    if CREDENTIAL.search(title) or CREDENTIAL.search(body):
        raise ValueError("记忆可能包含凭据，无法保存")
    return {"kind": kind, "title": title or body.splitlines()[0][:100], "body": body}


def memory_directory(project):
    directory = (project / ".harness" / "memory").resolve()
    if not directory.is_relative_to(project):
        raise ValueError("记忆目录位于项目目录外")
    return directory


def save_project_memory(project, record):
    content = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(content) > MAX_MEMORY_FILE:
        raise ValueError("单条项目记忆超过 1 MiB，请缩短正文")
    key = sha256(content).hexdigest()
    directory = memory_directory(project)
    directory.mkdir(parents=True, exist_ok=True)
    output = NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(content)
        temporary.replace(directory / f"{key}.json")
    finally:
        temporary.unlink(missing_ok=True)
    return f"file:{key}"


def _file_memories(project, query):
    terms = set(memory_terms(query)[:64])
    if not project.is_absolute() or (query and not terms):
        return []
    try:
        directory = memory_directory(project)
        paths = list(directory.glob("*.json"))
    except (OSError, ValueError, RuntimeError):
        return []
    matches = []
    for path in paths:
        try:
            if path.is_symlink() or not path.is_file() or path.resolve().parent != directory:
                continue
            with path.open("rb") as source:
                content = source.read(MAX_MEMORY_FILE + 1)
            if len(content) > MAX_MEMORY_FILE:
                continue
            row = json.loads(content.decode("utf-8"))
            if (not isinstance(row, dict) or row.get("kind") not in MEMORY_KINDS
                    or not all(isinstance(row.get(field), str) for field in ("title", "body"))):
                continue
            enabled = row.get("enabled", True)
            if type(enabled) is not bool or (query and not enabled):
                continue
            # Never forward arbitrary JSON fields, file names or path information to a client.
            record = prepare_project_memory(row["kind"], row["title"], row["body"])
            text = f"{record['title']}\n{record['body']}"
            text.encode()
            key = path.stem if re.fullmatch("[0-9a-f]{64}", path.stem) else sha256(path.name.encode()).hexdigest()
        except (OSError, ValueError, RuntimeError):
            continue
        score = len(terms.intersection(memory_terms(text))) if query else 0
        if not query or score:
            matches.append((score, key, dict(record, id=f"file:{key}", source="项目文件",
                                             origin="file", read_only=True, enabled=enabled, pinned=False)))
    return [row for _, _, row in sorted(matches, key=lambda item: item[:2], reverse=True)]


def read_project_memories(store, project, query="", *, listing=False, include_pinned=False):
    """Read both stores without syncing them. Management may show disabled items; recall never does."""
    if not listing and store and not workbench_settings(store)["project_memory"]:
        return []
    project_id = str(project)
    query = query.strip()
    limit = 100 if listing else 8
    if not query and not listing and not include_pinned:
        return []
    rows = {}

    def add_database(items):
        for row in items:
            if any(not isinstance(row[field], str) or CREDENTIAL.search(row[field])
                   for field in ("title", "body", "source")):
                continue
            record = {field: row[field] for field in ("id", "title", "body", "source", "enabled", "pinned")}
            rows.setdefault(row["id"], dict(record, origin="sqlite", read_only=False))

    if store and listing and not query:
        add_database(store.memories(project_id))
    elif store and include_pinned:
        add_database(store.pinned_memory(project_id))
    if query or listing:
        for row in _file_memories(Path(project), query):
            rows.setdefault(row["id"], row)
    if store and query:
        add_database(store.search_memory(project_id, query, limit=limit))
    result = list(rows.values())
    return result if listing and not query else result[:limit]


def search_project_memory(project, query):
    """File-only callers use the same validation and matching rules."""
    return read_project_memories(None, project, query)


def memory_excerpt(row):
    source = "项目文件" if row["origin"] == "file" else "SQLite"
    return f"[{row['id']}] {source} · {row['title']}\n{row['body']}"


def project_context(store, project, query, budget):
    instructions, memory, used = project_context_sections(store, project, query, budget)
    return "\n\n".join(filter(None, (instructions, memory))), used


def project_context_sections(store, project, query, budget, *, read_rules=True, search_memories=True):
    instructions = ""
    excerpts = []
    root_rule = project / "AGENTS.md"
    try:
        if read_rules and root_rule.resolve().is_relative_to(project) and root_rule.is_file():
            with root_rule.open(encoding="utf-8") as source:
                instructions = "项目 AGENTS.md\n" + source.read(min(9000, budget // 5))
    except (OSError, UnicodeError):
        pass
    if not search_memories:
        return instructions, "", []
    memories = read_project_memories(store, project, query, include_pinned=True)
    used = []
    remaining = min(5500, budget // 6)
    for row in memories:
        text = memory_excerpt(row)
        if remaining < 80:
            break
        used.append(row["id"])
        excerpts.append(text[:remaining])
        remaining -= len(excerpts[-1])
    return instructions, "\n\n".join(excerpts), used
