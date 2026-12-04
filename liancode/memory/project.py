import json
import re
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..storage import memory_terms


MEMORY_KINDS = ("decision", "pitfall", "preference")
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


def search_project_memory(project, query):
    terms = set(memory_terms(query))
    if not terms:
        return []
    try:
        directory = memory_directory(project)
    except ValueError:
        return []
    matches = []
    for path in directory.glob("*.json"):
        try:
            if not path.resolve().is_relative_to(directory):
                continue
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (not isinstance(row, dict) or row.get("kind") not in MEMORY_KINDS
                or not all(isinstance(row.get(field), str) for field in ("title", "body"))):
            continue
        text = f"{row['title']}\n{row['body']}"
        if score := len(terms.intersection(memory_terms(text))):
            matches.append((score, path.stem, dict(row, id=f"file:{path.stem}")))
    return [row for _, _, row in sorted(matches, reverse=True)[:8]]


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
    project_id = str(project)
    memories = {}
    for row in [*store.pinned_memory(project_id), *search_project_memory(project, query),
                *store.search_memory(project_id, query)]:
        memories.setdefault(row["id"], row)
    used = []
    remaining = min(5500, budget // 6)
    for row in list(memories.values())[:8]:
        text = f"[{row['id']}] {row['title']}\n{row['body']}"
        if remaining < 80:
            break
        used.append(row["id"])
        excerpts.append(text[:remaining])
        remaining -= len(excerpts[-1])
    return instructions, "\n\n".join(excerpts), used
