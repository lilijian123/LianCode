import asyncio
import difflib
import hashlib
import os
import subprocess
from pathlib import Path

EXCLUDED = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache"}
INLINE_DIFF_LIMIT = 1024 * 1024


def project_files(project, stop=None, *, skip=()):
    for root, dirs, files in os.walk(project):
        if stop is not None and stop.is_set():
            return
        folder = Path(root)
        dirs[:] = sorted(name for name in dirs if name not in EXCLUDED and folder / name not in skip and
                         not (folder / name).is_symlink() and
                         (folder / name).resolve().is_relative_to(project))
        for name in sorted(files):
            if stop is not None and stop.is_set():
                return
            path = folder / name
            if name != ".git" and path not in skip and not path.is_symlink() and path.resolve().is_relative_to(project) and path.is_file():
                yield path


def source_files(project, *, skip=(), retained=()):
    """List tracked and visible project files, with a local walk outside Git."""
    if not any((parent / ".git").exists() for parent in (project, *project.parents)):
        return project_files(project, skip=skip)
    environment = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        environment.pop(key, None)
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        result = subprocess.run(
            ["git", "--no-pager", "-c", "core.fsmonitor=false", "ls-files", "-z",
             "--cached", "--others", "--exclude-standard", "--", "."],
            cwd=project, stdin=subprocess.DEVNULL, capture_output=True, env=environment, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except FileNotFoundError:
        return project_files(project, skip=skip)
    if result.returncode:
        return project_files(project, skip=skip)
    paths = {os.fsdecode(name) for name in result.stdout.split(b"\0") if name}
    paths.update(retained)
    return (path for name in sorted(paths) if (path := project / name).is_file()
            and path.resolve() == path and not any(part in EXCLUDED for part in Path(name).parts)
            and not any(path.is_relative_to(folder) for folder in skip))


def snapshot(project, targets=None):
    files = {}
    for path in project_files(project) if targets is None else targets:
        relative = path.relative_to(project).as_posix()
        try:
            with path.open("rb") as source:
                prefix = source.read(INLINE_DIFF_LIMIT + 1)
                if len(prefix) <= INLINE_DIFF_LIMIT:
                    files[relative] = prefix
                else:
                    source.seek(0)
                    files[relative] = hashlib.file_digest(source, "sha256").hexdigest()
        except FileNotFoundError:
            continue
        except OSError:
            files[relative] = None
    return files


def review(project, before, targets=None):
    after = snapshot(project, targets)
    changes = []
    absent = object()
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path, absent), after.get(path, absent)
        if old is None or new is None:
            changes.append(f"无法读取 {path}\n快照期间无法读取该文件，变更状态未知")
            continue
        if old == new:
            continue
        status = "新增" if old is absent else "删除" if new is absent else "修改"
        changes.append(f"{status} {path}")
        if isinstance(old, str) or isinstance(new, str):
            changes.append("文件超过 1 MiB，已按内容摘要比较")
            continue
        old, new = (b"" if old is absent else old), (b"" if new is absent else new)
        try:
            if b"\0" in (old or b"") or b"\0" in (new or b""):
                raise ValueError
            old_text = (old or b"").decode("utf-8")
            new_text = (new or b"").decode("utf-8")
            lines = difflib.unified_diff(old_text.splitlines(keepends=True), new_text.splitlines(keepends=True),
                                         "/dev/null" if status == "新增" else f"a/{path}",
                                         "/dev/null" if status == "删除" else f"b/{path}", lineterm="\n")
            changes.extend(line.rstrip("\n") if line.endswith("\n") else line + "\n\\ No newline at end of file"
                           for line in lines)
        except ValueError:
            changes.append("二进制或非 UTF-8 文件")
    return "\n".join(changes) or "本次执行无文件变更"


class WorkspaceReview:
    def __init__(self, project, checkpoint=None):
        self.project = project
        self.targets = set()
        self.before = {}
        self.whole = False
        self.checkpoint = checkpoint

    async def capture(self, path):
        if self.whole or (path is not None and path in self.targets):
            return
        if path is not None:
            self.before.update(await asyncio.to_thread(snapshot, self.project, [path]))
            self.targets.add(path)
            return
        baseline = await asyncio.to_thread(snapshot, self.project)
        for target in self.targets:
            baseline.pop(target.relative_to(self.project).as_posix(), None)
        baseline.update(self.before)
        self.before = baseline
        self.whole = True

    async def result(self):
        if not self.whole and not self.targets:
            return "本次未运行修改工作区的工具，工具无文件变更"
        if self.checkpoint:
            return await asyncio.to_thread(lambda: review(self.project, self.before, self.checkpoint.files()))
        return await asyncio.to_thread(review, self.project, self.before, None if self.whole else self.targets)
