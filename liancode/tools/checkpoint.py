"""File checkpoints for interactive desktop turns, independent of Git state."""

import hashlib
import os
import shutil
import stat
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from .workspace import EXCLUDED, INLINE_DIFF_LIMIT, project_files


def _signature(path):
    with path.open("rb") as source:
        return [hashlib.file_digest(source, "sha256").hexdigest(), stat.S_IMODE(os.fstat(source.fileno()).st_mode)]


def _bundle(store, run):
    folder = store.path.resolve().with_name(store.path.name + ".checkpoints")
    return folder / f"{run}.zip"


class RoundCheckpoint:
    def __init__(self, store, project, run):
        self.store, self.project, self.run = store, project.resolve(), run
        self.bundle = _bundle(store, run)
        self.temp = TemporaryDirectory(prefix="liancode-round-")
        self.before = None
        self.review_before = {}

    def files(self):
        database = self.store.path.resolve()
        excluded = {database.with_name(database.name + suffix)
                    for suffix in ("", "-shm", "-wal", "-journal", ".session.lock")}
        excluded.update((self.bundle.parent, self.project / ".harness"))
        if not any((parent / ".git").exists() for parent in (self.project, *self.project.parents)):
            return project_files(self.project, skip=excluded)
        environment = os.environ.copy()
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
            environment.pop(key, None)
        environment["GIT_OPTIONAL_LOCKS"] = "0"
        try:
            result = subprocess.run(
                ["git", "--no-pager", "-c", "core.fsmonitor=false", "ls-files", "-z",
                 "--cached", "--others", "--exclude-standard", "--", "."],
                cwd=self.project, stdin=subprocess.DEVNULL, capture_output=True, env=environment, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except FileNotFoundError:
            return project_files(self.project, skip=excluded)
        if result.returncode:
            return project_files(self.project, skip=excluded)
        paths = {os.fsdecode(name) for name in result.stdout.split(b"\0") if name}
        paths.update(self.before or {})
        return (path for name in sorted(paths) if (path := self.project / name).is_file()
                and path.resolve() == path and not any(part in EXCLUDED for part in Path(name).parts)
                and not any(path.is_relative_to(skip) for skip in excluded))

    def capture(self):
        baseline = {}
        for index, path in enumerate(self.files()):
            original = Path(self.temp.name) / str(index)
            shutil.copyfile(path, original)
            mode = stat.S_IMODE(path.stat().st_mode)
            relative = path.relative_to(self.project).as_posix()
            if original.stat().st_size <= INLINE_DIFF_LIMIT:
                content = original.read_bytes()
                digest = hashlib.sha256(content).hexdigest()
            else:
                digest = _signature(original)[0]
                content = digest
            baseline[relative] = (original, [digest, mode])
            self.review_before[relative] = content
        self.before = baseline

    def finish(self):
        try:
            return self._seal()
        finally:
            self.close()

    def _seal(self):
        if self.before is None:
            return False
        current = {path.relative_to(self.project).as_posix(): _signature(path) for path in self.files()}
        files = {}
        for relative in sorted(self.before.keys() | current.keys()):
            old = self.before.get(relative)
            new = current.get(relative)
            if not old or old[1] != new:
                files[relative] = {"before": old[1] if old else None, "after": new,
                                   "backup": old[0].name if old else None}
        if not files:
            return False
        self.bundle.parent.mkdir(parents=True, exist_ok=True)
        with ZipFile(self.bundle, "w", compression=ZIP_DEFLATED) as archive:
            for relative, item in files.items():
                if item["backup"] is not None:
                    archive.write(self.before[relative][0], item["backup"])
        self.store.save("round_checkpoints", str(self.run), {"project": str(self.project), "files": files})
        return True

    def __enter__(self):
        self.capture()
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.temp.cleanup()


def _restore(path, source, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            shutil.copyfileobj(source, output)
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def rollback(store, project, run, *, apply):
    saved = store.round_checkpoint(run)
    project = project.resolve()
    if not saved or saved["project"] != str(project) or saved.get("restored"):
        raise ValueError("这轮没有可用的代码快照")
    if not project.is_dir():
        raise ValueError("项目目录不存在")
    files = saved["files"]
    conflicts = []
    preview = []
    for relative, item in files.items():
        path = project / relative
        if path.resolve() != path or not path.is_relative_to(project) or (path.exists() and not path.is_file()):
            conflicts.append(relative)
        else:
            current = _signature(path) if path.is_file() else None
            if current != item["after"]:
                conflicts.append(relative)
        change = "新增" if item["before"] is None else "删除" if item["after"] is None else "修改"
        preview.append({"path": relative, "change": change, "conflict": relative in conflicts})
    if not apply:
        return preview
    if conflicts:
        raise ValueError("以下文件在该轮之后有变动，未执行回滚：" + "、".join(conflicts))

    with ZipFile(_bundle(store, run)) as archive, TemporaryDirectory(prefix="liancode-undo-") as scratch:
        after = {}
        for index, (relative, item) in enumerate(files.items()):
            if item["after"] is not None:
                after[relative] = Path(scratch) / str(index)
                shutil.copyfile(project / relative, after[relative])
        restored = []
        try:
            for relative, item in files.items():
                target = project / relative
                if item["backup"] is None:
                    target.unlink()
                else:
                    with archive.open(item["backup"]) as source:
                        _restore(target, source, item["before"][1])
                restored.append(relative)
            store.save("round_checkpoints", str(run), dict(saved, restored=True))
        except Exception:
            for relative in reversed(restored):
                target = project / relative
                if relative in after:
                    with after[relative].open("rb") as source:
                        _restore(target, source, files[relative]["after"][1])
                else:
                    target.unlink()
            raise
    return preview
