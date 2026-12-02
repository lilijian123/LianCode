import asyncio
import json
from hashlib import sha256
from pathlib import Path

from .records import Records, stamp


class Worktrees:
    def __init__(self, store, scope, project, planning=None):
        self.records = Records(store, scope, "worktrees")
        self.project = Path(project).resolve()
        self.planning = planning
        digest = sha256(str(scope).encode()).hexdigest()[:12]
        self.directory = (store.path.parent / "worktrees" / digest).resolve()
        self.branch_prefix = f"liancode/{digest}"

    def list(self):
        return list(self.records.load().values())

    def binding_for(self, task_id, *, db=None):
        records = self.records.load() if db is None else self.records._read(db)
        return records.get(str(task_id))

    def path_for(self, task_id):
        row = self.binding_for(task_id)
        return Path(row["path"]) if row else None

    def bind(self, task_id, path, *, owner, lease_version, base_commit, branch):
        target = self._binding_target(path)
        return self._save_binding(str(task_id), target, owner, lease_version, base_commit, branch)

    def _binding_target(self, path):
        target = (self.directory / path).resolve()
        if target == self.directory or not target.is_relative_to(self.directory):
            raise ValueError("工作树目录超出当前工作区")
        return target

    def _save_binding(self, key, target, owner, lease_version, base_commit, branch):
        row = {"task": key, "path": str(target), "repo": str(self.project), "owner": owner,
               "lease_version": lease_version, "base_commit": base_commit, "branch": branch, "created": stamp()}
        with self.records.change() as records:
            if key in records:
                raise ValueError("任务已绑定 Git 工作树")
            if any(Path(binding["path"]) == target for binding in records.values()):
                raise ValueError("此工作树目录已绑定其他任务")
            records[key] = row
        return row

    async def verify_populated(self, binding):
        target = self._binding_target(binding["path"])
        if target != Path(binding["path"]) or Path(binding["repo"]) != self.project or not target.is_dir():
            raise ValueError("任务工作树路径或仓库与绑定不一致")
        top, git_dir, common, index = (await self._git(
            target, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir",
            "--git-common-dir", "--git-path", "index",
        )).splitlines()
        project_common = await self._git(self.project, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if Path(top) != target or Path(git_dir) == Path(common) or Path(common) != Path(project_common):
            raise ValueError("任务目录不是该仓库的独立 Git 工作树")
        entries = await self._git(self.project, "worktree", "list", "--porcelain", "-z")
        if not any(Path(entry.removeprefix("worktree ")) == target
                   for entry in entries.split("\0") if entry.startswith("worktree ")):
            raise ValueError("Git 未登记该任务工作树")
        branch = await self._git(target, "symbolic-ref", "HEAD")
        if branch != f"refs/heads/{binding['branch']}":
            raise ValueError("任务工作树分支与绑定不一致")
        await self._git(target, "merge-base", "--is-ancestor", binding["base_commit"], "HEAD")
        if (not Path(index).is_file()
                or await self._git(target, "diff-files", "--name-only", "--diff-filter=D")
                or await self._git(target, "diff-index", "--cached", "--no-renames", "--name-only", "--diff-filter=D", "HEAD")):
            raise ValueError("任务工作树尚未完整检出")

    async def verify_recoverable(self, binding):
        await self.verify_populated(binding)
        path = Path(binding["path"])
        if await self._git(path, "rev-parse", "HEAD") != binding["base_commit"]:
            raise ValueError("工作树已偏离初始提交")
        await self._require_clean(path)

    def rebind(self, task_id, owner, lease_version, *, db):
        records = self.records._read(db)
        records[task_id].update(owner=owner, lease_version=lease_version)
        db.execute("UPDATE settings SET body=? WHERE category=? AND name=?",
                   (json.dumps(records, ensure_ascii=False), self.records.category, self.records.scope))

    async def create(self, task_id, approve, *, owner=None, lease_version=None):
        key = str(task_id)
        if self.path_for(key):
            raise ValueError("任务已绑定 Git 工作树")
        await self._git(self.project, "rev-parse", "--show-toplevel")
        digest = sha256(key.encode()).hexdigest()[:12]
        target = self._binding_target(digest)
        branch = f"{self.branch_prefix}/{digest}"
        if not await approve(f"创建任务工作树 {key}\nGit 项目：{self.project}\n目标：{target}\n分支：{branch}"):
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        base_commit = await self._git(self.project, "rev-parse", "HEAD")
        await self._git(self.project, "worktree", "add", "-b", branch, str(target), base_commit)
        return self._save_binding(key, target, owner, lease_version, base_commit, branch)

    async def plan_disposition(self, task_id, action="keep"):
        if action not in ("merge", "pr", "keep", "discard"):
            raise ValueError("工作树处置计划只能选择 merge、pr、keep 或 discard")
        key = str(task_id)
        if self.planning is None:
            raise ValueError("工作树处置计划需要验收记录")
        node = self.planning.get_dag_node(key)
        if node["status"] != "done":
            raise ValueError("只有通过验收的任务可以规划工作树处置")
        binding = self.binding_for(key)
        if binding is None or node["assigned_worktree"] != binding["path"]:
            raise ValueError("任务验收的工作树与当前绑定不一致")
        target = self._binding_target(binding["path"])
        if target != Path(binding["path"]) or Path(binding["repo"]) != self.project:
            raise ValueError("任务工作树路径或仓库与绑定不一致")
        if action == "discard":
            await self._require_clean(target)
        plan = {"action": action, "planned_at": stamp(), "task": key, "path": binding["path"],
                "repo": binding["repo"], "branch": binding["branch"], "base_commit": binding["base_commit"],
                "owner": binding["owner"], "lease_version": binding["lease_version"]}
        with self.records.change() as records:
            if records.get(key) != binding:
                raise ValueError("任务工作树绑定已变更")
            records[key]["disposition"] = plan
        return plan

    async def remove(self, task_id, approve):
        key = str(task_id)
        path = self.path_for(key)
        if path is None:
            return False
        if self.planning and self.planning.get(key)["status"] != "completed":
            raise ValueError("只有已完成任务的工作树可以移除")
        if not path.resolve().is_relative_to(self.directory):
            raise ValueError("工作树目录超出当前工作区")
        await self._require_clean(path)
        if not await approve(f"移除任务工作树 {key}\n目标：{path}\n分支将保留"):
            return False
        await self._git(self.project, "worktree", "remove", str(path))
        with self.records.change() as records:
            records.pop(key)
        return True

    async def _require_clean(self, path):
        if await self._git(path, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all", "--ignored"):
            raise ValueError("工作树有未提交、未跟踪或忽略的文件，请检查后再移除或丢弃")

    @staticmethod
    async def _git(root, *args):
        process = await asyncio.create_subprocess_exec(
            "git", "-C", str(root), *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        reader = asyncio.create_task(process.communicate())
        try:
            output, issues = await asyncio.shield(reader)
        except asyncio.CancelledError:
            if process.returncode is None:
                process.kill()
            await reader
            raise
        if process.returncode != 0:
            raise ValueError("Git 工作树操作失败：" + issues.decode(errors="replace").strip())
        return output.decode(errors="replace").strip()
