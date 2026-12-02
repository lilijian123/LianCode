from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
from typing import TypedDict
from uuid import uuid4

from ..tools import schema


STATES = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}


class DagStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    CLAIMED = "claimed"
    IN_PROGRESS = "in_progress"
    REVIEW = "review"
    DONE = "done"
    BLOCKED = "blocked"


class DagNode(TypedDict):
    id: str
    title: str
    dependencies: list[str]
    acceptance_criteria: list[str]
    assigned_worktree: str | None
    status: DagStatus


class Planning:
    def __init__(self, store, project, session, owner="主 Agent"):
        self.store = store
        self.project_tasks = f"project_tasks:{project}"
        self.session = str(session)
        self.owner = owner
        with self.transaction(None) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='planning_ready'").fetchone() is None:
                self.migrate_ready(db)

    @staticmethod
    def migrate_ready(db):
        db.execute("""CREATE TABLE planning_ready (
            category TEXT NOT NULL, task_id TEXT NOT NULL, PRIMARY KEY(category, task_id)
        )""")
        db.execute("""CREATE TABLE planning_dependencies (
            category TEXT NOT NULL, dependency TEXT NOT NULL, task_id TEXT NOT NULL,
            PRIMARY KEY(category, dependency, task_id)
        )""")
        db.execute("""INSERT OR IGNORE INTO planning_dependencies
            SELECT task.category, edge.value, task.name
            FROM settings AS task, json_each(task.body, '$.blocked_by') AS edge
            WHERE task.category GLOB 'project_tasks:*'
        """)
        db.execute("""INSERT INTO planning_ready
            SELECT task.category, task.name FROM settings AS task
            WHERE task.category GLOB 'project_tasks:*'
                AND json_extract(task.body, '$.status') = 'pending'
                AND json_extract(task.body, '$.owner') IS NULL
                AND NOT EXISTS (
                    SELECT 1 FROM json_each(task.body, '$.blocked_by') AS edge
                    LEFT JOIN settings AS prerequisite
                        ON prerequisite.category = task.category AND prerequisite.name = edge.value
                    WHERE json_extract(prerequisite.body, '$.status') IS NOT 'completed'
                )
        """)

    def todo_write(self, todos):
        items = [{"content": item["content"].strip(), "status": item["status"]} for item in todos]
        if len(items) > 20 or any(not item["content"] or item["status"] not in STATES for item in items):
            raise ValueError("待办最多 20 项，每项需要内容和有效状态")
        if sum(item["status"] == "in_progress" for item in items) > 1:
            raise ValueError("只能有一个正在进行的待办")
        self.store.save("session_todos", self.session, items)
        return self.render_todo(items)

    def todo(self):
        return self.render_todo(self.todo_items())

    def todo_items(self):
        return self.store.settings("session_todos").get(self.session, [])

    @staticmethod
    def render_todo(items):
        return "\n".join(f"{STATES[item['status']]} {item['content']}" for item in items) or "暂无待办"

    def get(self, task_id):
        tasks = self.store.settings(self.project_tasks)
        return self.describe(tasks, task_id)

    def get_dag_node(self, task_id: str) -> DagNode:
        rows = self.store._query("""SELECT task.body, ready.task_id FROM settings AS task
            LEFT JOIN planning_ready AS ready ON ready.category = task.category AND ready.task_id = task.name
            WHERE task.category = ? AND task.name = ?
        """, (self.project_tasks, task_id))
        if not rows:
            raise ValueError(f"任务不存在：{task_id}")
        return self._dag_node(*rows[0])

    def dag_snapshot(self, *, db=None) -> list[DagNode]:
        query = self.store._query if db is None else db.execute
        rows = query("""SELECT task.body, ready.task_id FROM settings AS task
            LEFT JOIN planning_ready AS ready ON ready.category = task.category AND ready.task_id = task.name
            WHERE task.category = ? ORDER BY task.name
        """, (self.project_tasks,))
        return [self._dag_node(body, ready_id) for body, ready_id in rows]

    @staticmethod
    def _dag_node(body, ready_id) -> DagNode:
        task = json.loads(body)
        status = DagStatus.READY if ready_id is not None else task["status"]
        return {
            "id": task["id"],
            "title": task["subject"],
            "dependencies": task["blocked_by"],
            "acceptance_criteria": task.get("acceptance_criteria", []),
            "assigned_worktree": task.get("assigned_worktree"),
            "status": DagStatus.DONE if status == "completed" else DagStatus(status),
        }

    def list(self):
        tasks = self.store.settings(self.project_tasks)
        return [self.describe(tasks, task_id) for task_id in tasks]

    def ready(self, *, db=None):
        query = self.store._query if db is None else db.execute
        rows = query("""SELECT task.body FROM planning_ready AS ready
            JOIN settings AS task ON task.category = ready.category AND task.name = ready.task_id
            WHERE ready.category = ? ORDER BY ready.task_id
        """, (self.project_tasks,))
        return [dict(json.loads(body), waiting_for=[]) for (body,) in rows]

    def create(self, subject, description="", *, acceptance_criteria: list[str] | None = None):
        subject = subject.strip()
        if not subject:
            raise ValueError("任务标题不能为空")
        task = {"id": f"task_{uuid4().hex}", "subject": subject, "description": description,
                "status": "pending", "owner": None, "blocked_by": [],
                "acceptance_criteria": list(acceptance_criteria or ()), "assigned_worktree": None}
        with self.transaction(None) as db:
            db.execute("INSERT INTO settings VALUES(?, ?, ?)",
                       (self.project_tasks, task["id"], json.dumps(task, ensure_ascii=False)))
            self.sync_ready(db, task, ())
        return task

    def update(self, task_id, add_blocked_by):
        with self.change(task_id) as (db, task):
            if task["status"] != "pending":
                raise ValueError("只有待领取任务可以修改依赖")
            rows = db.execute("SELECT name,body FROM settings WHERE category=?", (self.project_tasks,))
            tasks = {key: json.loads(body) for key, body in rows}
            for dependency in add_blocked_by:
                if dependency not in tasks:
                    raise ValueError(f"依赖任务不存在：{dependency}")
            task["blocked_by"] = list(dict.fromkeys(task["blocked_by"] + add_blocked_by))
            tasks[task_id] = task
            graph = {key: node["blocked_by"] for key, node in tasks.items()}
            try:
                TopologicalSorter(graph).prepare()
            except CycleError as error:
                raise ValueError("任务依赖形成环") from error
            db.executemany("INSERT OR IGNORE INTO planning_dependencies VALUES(?, ?, ?)",
                           ((self.project_tasks, dependency, task_id) for dependency in add_blocked_by))
            task["waiting_for"] = self.describe(tasks, task_id)["waiting_for"]
            return task.copy()

    def claim(self, task_id, owner=None, *, db=None):
        with self.change(task_id, db) as (_, task):
            if task["status"] != "pending":
                raise ValueError("该任务已被领取或完成")
            if "recovered_lease" in task:
                raise ValueError("恢复后的任务需要通过版本化租约领取")
            if pending := task["waiting_for"]:
                raise ValueError("前置任务尚未完成：" + "、".join(pending))
            task.update(status="in_progress", owner=owner or self.owner)
        return task

    def claim_ready(self, task_id, owner=None, *, db=None):
        with self.change(task_id, db) as (connection, task):
            ready = connection.execute("""SELECT 1 FROM planning_ready
                WHERE category = ? AND task_id = ?
            """, (self.project_tasks, task_id)).fetchone()
            if ready is None:
                raise ValueError("只有就绪任务可以领取")
            task.update(status=DagStatus.CLAIMED, owner=owner or self.owner)
        return task

    def start_claim(self, task_id, assigned_worktree, owner=None, *, db=None):
        if not assigned_worktree.strip():
            raise ValueError("工作树路径不能为空")
        with self.change(task_id, db) as (_, task):
            if task["status"] != DagStatus.CLAIMED or task["owner"] != (owner or self.owner):
                raise ValueError("当前负责人才能启动已领取的任务")
            task.update(status=DagStatus.IN_PROGRESS, assigned_worktree=assigned_worktree)
            task.pop("recovered_lease", None)
        return task

    def submit_review(self, task_id, evidence, owner=None, *, db=None):
        evidence = evidence.strip()
        if not evidence:
            raise ValueError("验收证据不能为空")
        with self.change(task_id, db) as (_, task):
            if task["status"] != DagStatus.IN_PROGRESS or task["owner"] != (owner or self.owner):
                raise ValueError("当前负责人才能提交进行中的任务验收")
            task.update(status=DagStatus.REVIEW, review_evidence=evidence)
        return task

    def finish_review(self, task_id, accepted, owner=None, *, db=None):
        with self.transaction(db) as connection:
            with self.change(task_id, connection) as (_, task):
                if task["status"] != DagStatus.REVIEW or task["owner"] != (owner or self.owner):
                    raise ValueError("当前负责人才能结束任务验收")
                if not task.get("review_evidence"):
                    raise ValueError("验收证据不能为空")
                task["status"] = "completed" if accepted else DagStatus.BLOCKED
            unblocked = self.promote_downstream(connection, task_id) if accepted else []
        return dict(task, unblocked=unblocked)

    def release(self, task_id, owner=None, *, db=None):
        with self.change(task_id, db) as (_, task):
            if task["status"] != "in_progress" or task["owner"] != (owner or self.owner):
                raise ValueError("当前负责人才能释放进行中的任务")
            if task.get("assigned_worktree"):
                raise ValueError("已分配工作树的任务需经过验收")
            task.update(status="pending", owner=None)
        return task

    def complete(self, task_id, owner=None, *, db=None):
        with self.transaction(db) as connection:
            with self.change(task_id, connection) as (_, task):
                if task["status"] != "in_progress" or task["owner"] != (owner or self.owner):
                    raise ValueError("当前负责人才能完成进行中的任务")
                if task.get("assigned_worktree"):
                    raise ValueError("已分配工作树的任务需经过验收")
                task["status"] = "completed"
            return dict(task, unblocked=self.promote_downstream(connection, task_id))

    def promote_downstream(self, db, task_id):
        downstream = db.execute("""SELECT task_id FROM planning_dependencies
            WHERE category = ? AND dependency = ? ORDER BY task_id
        """, (self.project_tasks, task_id))
        unblocked = []
        for (key,) in downstream:
            candidate = self.read_task(db, key)
            if candidate["status"] == "pending" and not candidate["waiting_for"]:
                self.sync_ready(db, candidate, ())
                unblocked.append(key)
        return unblocked

    def sync_ready(self, db, task, waiting_for):
        key = (self.project_tasks, task["id"])
        if task["status"] == "pending" and task.get("owner") is None and not waiting_for:
            db.execute("INSERT OR IGNORE INTO planning_ready VALUES(?, ?)", key)
        else:
            db.execute("DELETE FROM planning_ready WHERE category = ? AND task_id = ?", key)

    def read_task(self, db, task_id):
        row = db.execute("SELECT body FROM settings WHERE category=? AND name=?",
                         (self.project_tasks, task_id)).fetchone()
        if row is None:
            raise ValueError(f"任务不存在：{task_id}")
        task = json.loads(row[0])
        waiting = db.execute("""SELECT edge.value FROM json_each(?, '$.blocked_by') AS edge
            LEFT JOIN settings AS prerequisite ON prerequisite.category = ? AND prerequisite.name = edge.value
            WHERE json_extract(prerequisite.body, '$.status') IS NOT 'completed'
            ORDER BY edge.key
        """, (row[0], self.project_tasks))
        return dict(task, waiting_for=[key for (key,) in waiting])

    @contextmanager
    def transaction(self, db):
        if db is not None:
            yield db
            return
        with closing(sqlite3.connect(self.store.path)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    @contextmanager
    def change(self, task_id, db=None):
        with self.transaction(db) as connection:
            task = self.read_task(connection, task_id)
            yield connection, task
            waiting = task.pop("waiting_for")
            connection.execute("UPDATE settings SET body=? WHERE category=? AND name=?",
                               (json.dumps(task, ensure_ascii=False), self.project_tasks, task_id))
            self.sync_ready(connection, task, waiting)

    @staticmethod
    def describe(tasks, task_id):
        if task_id not in tasks:
            raise ValueError(f"任务不存在：{task_id}")
        task = tasks[task_id]
        waiting = [key for key in task["blocked_by"] if tasks.get(key, {}).get("status") != "completed"]
        return dict(task, waiting_for=waiting)


def register_planning(registry, planning):
    todo_items = {"type": "array", "maxItems": 20, "items": {
        "type": "object", "required": ["content", "status"], "additionalProperties": False,
        "properties": {"content": {"type": "string", "minLength": 1},
                       "status": {"type": "string", "enum": list(STATES)}},
    }}
    tools = {
        "todo_write": ("更新当前会话待办，只允许一项正在进行", {"todos": todo_items}, planning.todo_write),
        "todo_list": ("读取当前会话执行清单", {}, planning.todo),
        "task_create": ("为项目持久化一项可领取任务", {
            "subject": "任务标题", "description": {"type": "string", "default": ""},
            "acceptance_criteria": {"type": "array", "items": {"type": "string"}, "default": []},
        }, planning.create),
        "task_list": ("列出项目任务与尚未完成的依赖", {}, planning.list),
        "task_get": ("查看任务完整状态", {"task_id": "任务 ID"}, planning.get),
        "task_update": ("为待领取任务追加前置依赖", {
            "task_id": "任务 ID", "add_blocked_by": {"type": "array", "items": {"type": "string"}},
        }, planning.update),
        "task_claim": ("在前置任务均完成后领取任务", {"task_id": "任务 ID"}, planning.claim),
        "task_complete": ("完成当前 Agent 领取的任务", {"task_id": "任务 ID"}, planning.complete),
        "task_release": ("释放由当前 Agent 领取的任务", {"task_id": "任务 ID"}, planning.release),
    }
    for name, (description, fields, handler) in tools.items():
        async def execute(arguments, handler=handler):
            result = handler(**arguments)
            return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)

        reversible = name == "todo_write"
        registry.add(schema(name, description, fields), "任务规划", reversible, execute,
                     action="write" if reversible else None,
                     approval_preview=(lambda args: "更新会话待办\n" + "\n".join(
                         f"[{item['status']}] {item['content']}" for item in args["todos"]
                     )) if reversible else None)
    return set(tools)
