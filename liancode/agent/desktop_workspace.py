"""Project metadata and conversation grouping for the desktop workbench."""

import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from uuid import uuid4

FREE_PROJECT = "@free"
WORKSPACE_OPERATIONS = {"add_project", "create_project", "update_project", "delete_project", "new_task",
                        "rename_task", "move_task", "delete_task", "select_workspace"}


def _title(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("名称不能为空")
    value = value.strip()
    value.encode()
    return value


def _directory(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请选择本地目录")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("找不到本地目录")
    return str(path.resolve())


def _sources(values):
    if not isinstance(values, list):
        raise ValueError("项目源列表无效")
    sources = []
    for item in values:
        if not isinstance(item, dict) or item.get("kind") not in ("git", "local"):
            raise ValueError("项目源类型无效")
        kind, value = item["kind"], _title(item.get("value"))
        if kind == "local":
            value = _directory(value)
        elif not re.fullmatch(r"[\w.-]+@[\w.-]+:[^\s]+", value):
            address = urlsplit(value)
            if (address.scheme not in ("http", "https", "ssh", "git") or not address.hostname or not address.path
                    or address.password or address.query or address.fragment
                    or (address.username and address.scheme != "ssh")):
                raise ValueError("请输入不包含凭据的 Git 仓库 URL")
        source = {"kind": kind, "value": value}
        if source not in sources:
            sources.append(source)
    return sources


class DesktopWorkspace:
    def __init__(self, store, active):
        self.store = store
        self.active = active
        self.database = str(store.path.resolve())
        self.path = Path(os.environ.get("LIANCODE_HARNESS_HOME") or Path.home() / ".harness") / "workspace.json"

    def _load(self):
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return {"projects": {}, "conversations": {}}

    def _save(self, state):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", dir=self.path.parent, encoding="utf-8", delete=False) as output:
                temporary = Path(output.name)
                json.dump(state, output, ensure_ascii=False, indent=2)
                output.write("\n")
            os.replace(temporary, self.path)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def _task(self, state, details):
        project = state["conversations"].get(self.database, {}).get(str(details["id"]), details["project"])
        return dict(details, project=project) if project is not None else None

    def _projects(self, state):
        paths = [*self.store.settings("ui").get("projects", []),
                 *(item["project"] for item in self._tasks(state) if item["project"] != FREE_PROJECT)]
        projects = {path: {"name": Path(path).name or path, "path": path, "sources": []} for path in paths}
        projects.update(state["projects"])
        return projects

    def _tasks(self, state):
        return [item for details in self.store.task_catalog() if (item := self._task(state, details)) is not None]

    def snapshot(self):
        state = self._load()
        projects = self._projects(state)
        current = self.store.settings("ui").get("current_project")
        return {"projects": list(projects), "project_details": projects, "tasks": self._tasks(state),
                "current_project": current if current in projects or current == FREE_PROJECT else None,
                "selected_conversations": self.store.settings("selected_conversations")}

    def archived(self, task):
        return self._load()["conversations"].get(self.database, {}).get(str(task), "") is None

    def context(self, project, task):
        state = self._load()
        return {"project_sources": state["projects"].get(project, {}).get("sources", []),
                "free_conversation": state["conversations"].get(self.database, {}).get(str(task)) == FREE_PROJECT}

    def _free_directory(self):
        path = self.path.parent / "free-chats" / str(uuid4())
        path.mkdir(parents=True)
        return str(path)

    def _select(self, project, task):
        self.store.save_workspace_selection(project, task)

    def register_branch(self, original, branch):
        state = self._load()
        source = self._task(state, self.store.task_details(original))
        project = source["project"]
        if project == FREE_PROJECT:
            state["conversations"].setdefault(self.database, {})[str(branch["id"])] = project
            self._save(state)
        self._select(project, branch["id"])
        return dict(branch, project=project)

    def _reassign(self, state, task, project):
        state["conversations"].setdefault(self.database, {})[str(task["id"])] = project
        if project is not None:
            directory = self._free_directory() if project == FREE_PROJECT else project
            self.store.set_task_project(task["id"], directory)
        selections = self.store.settings("selected_conversations")
        if selections.get(task["project"]) == task["id"]:
            self.store.save("selected_conversations", task["project"], None)

    def respond(self, operation, request):
        state = self._load()
        project, task = request.get("project"), request.get("task")
        projects = self._projects(state)
        old_task = None
        if operation in ("rename_task", "move_task", "delete_task") or task is not None:
            if type(task) is not int or not 0 < task < 2**53:
                return {"ok": False, "error": "invalid_request"}
            details = self.store.task_details(task)
            old_task = self._task(state, details) if details else None
            if old_task is None:
                return {"ok": False, "error": "task_not_found"}

        try:
            if operation in ("create_project", "add_project"):
                project = _directory(request.get("path"))
                record = projects.get(project, {"path": project, "name": Path(project).name or project, "sources": []})
                if "name" in request or operation == "create_project":
                    record = dict(record, name=_title(request.get("name")))
                state["projects"][project] = record
                self._save(state)
                legacy = self.store.settings("ui").get("projects", [])
                if project not in legacy:
                    self.store.save("ui", "projects", [*legacy, project])
                if request.get("select", True) is not False:
                    self.store.save("ui", "current_project", project)
                return {"ok": True, "project": project}
            if operation == "rename_task":
                title = _title(request.get("title"))
                self.store.rename_task(task, title)
                return {"ok": True, "task": dict(old_task, title=title)}
            if operation == "delete_task":
                if task in self.active:
                    return {"ok": False, "error": "task_busy"}
                self._reassign(state, old_task, None)
                self._save(state)
                return {"ok": True}
            if not isinstance(project, str) or (project != FREE_PROJECT and project not in projects):
                return {"ok": False, "error": "project_not_found"}
            if operation in ("update_project", "delete_project"):
                if project == FREE_PROJECT:
                    return {"ok": False, "error": "project_not_found"}
                if operation == "update_project":
                    state["projects"][project] = {"path": project, "name": _title(request.get("name")),
                                                  "sources": _sources(request.get("sources"))}
                else:
                    tasks = [item for item in self._tasks(state) if item["project"] == project]
                    if any(item["id"] in self.active for item in tasks):
                        return {"ok": False, "error": "task_busy"}
                    for item in tasks:
                        self._reassign(state, item, FREE_PROJECT)
                    state["projects"].pop(project, None)
                    legacy = self.store.settings("ui").get("projects", [])
                    self.store.save("ui", "projects", [path for path in legacy if path != project])
                    self.store.delete("selected_conversations", project)
                    if self.store.settings("ui").get("current_project") == project:
                        self.store.save("ui", "current_project", FREE_PROJECT)
                self._save(state)
                return {"ok": True}
            if operation == "move_task":
                if task in self.active:
                    return {"ok": False, "error": "task_busy"}
                if old_task["project"] != project:
                    if project != FREE_PROJECT:
                        _directory(project)
                    self._reassign(state, old_task, project)
                    self._save(state)
                return {"ok": True, "task": dict(old_task, project=project)}
            if operation == "new_task":
                title = _title(request.get("title"))
                directory = self._free_directory() if project == FREE_PROJECT else _directory(project)
                task = self.store.new_task(directory, title)
                state["conversations"].setdefault(self.database, {})[str(task)] = project
                self._save(state)
                self._select(project, task)
                return {"ok": True, "task": {"id": task, "project": project, "title": title}}
            if old_task and old_task["project"] != project:
                return {"ok": False, "error": "invalid_request"}
            self._select(project, task)
            return {"ok": True}
        except (OSError, ValueError) as error:
            return {"ok": False, "error": str(error)}
