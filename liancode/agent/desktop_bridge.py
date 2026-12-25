"""Desktop operations on the authenticated local session connection."""

import asyncio
import json
import sqlite3
from contextvars import ContextVar
from dataclasses import asdict, fields
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

import httpx
import keyring

from ..tools.permissions import PermissionMode
from ..tools.checkpoint import rollback
from ..tools.office import OFFICE_SUFFIXES
from .project_files import FILE_OPERATIONS, project_file_request
from ..memory.attachments import context_choices, validate_attachments
from ..collaboration.active import ActiveWork
from ..preferences import workbench_settings
from .model import KEYRING_SERVICE, MODEL_CAPABILITIES, ModelConnection, test_connection
from .desktop_cron import poll_schedules
from .desktop_doctor import inspect_environment
from .desktop_notifications import approval_summary, completion_title, safe_text
from .desktop_extensions import EXTENSION_OPERATIONS, respond_extensions
from .desktop_tools import DESKTOP_TOOLS_OPS, desktop_tools_operation, direct_tool
from .desktop_workspace import FREE_PROJECT, WORKSPACE_OPERATIONS, DesktopWorkspace
from .desktop_preferences import PREFERENCE_OPERATIONS, budget_for, preferences, run_budget
from .providers import PROVIDER_OPERATIONS, Providers
from .transport import LocalSessionServer


# An accepted submit spawns a task that inherits these request values.
desktop_model = ContextVar("desktop_model", default=None)
desktop_direct = ContextVar("desktop_direct", default=None)
desktop_attachments = ContextVar("desktop_attachments", default=())
desktop_permission_mode: ContextVar[PermissionMode] = ContextVar("desktop_permission_mode", default="ask")
MODEL_FIELDS = {field.name for field in fields(ModelConnection)}


def _model_config(raw):
    if not isinstance(raw, dict) or not {"name", "endpoint", "model"} <= raw.keys():
        raise ValueError
    config = ModelConnection("", "", "")
    for key, value in raw.items():
        if key not in MODEL_FIELDS or (key in MODEL_CAPABILITIES and value is not None and type(value) is not bool
                                       or key not in MODEL_CAPABILITIES and type(value) is not type(getattr(config, key))):
            raise ValueError
        if isinstance(value, str):
            value.encode()
            value = value.strip()
        setattr(config, key, value)
    endpoint = httpx.URL(config.endpoint)
    if not (config.name and config.model and endpoint.host and endpoint.scheme in ("http", "https")
            and not endpoint.userinfo and not endpoint.query and not endpoint.fragment
            and config.protocol == "OpenAI Chat Completions"
            and 0 <= config.retries <= 5 and config.fallback != config.name
            and min(config.units, config.context_tokens) > 0 and config.max_rounds >= 0):
        raise ValueError
    for price in (config.input_price, config.output_price):
        if price:
            amount = Decimal(price)
            if not amount.is_finite() or amount < 0:
                raise ValueError
    return config


class DesktopSessionServer(LocalSessionServer):
    def __init__(self, store, token, dispatch, client, notice_floor=None):
        super().__init__(store, token, dispatch)
        self._client = client
        self.providers = Providers()
        self.workspace = DesktopWorkspace(store, self._runs)
        self.active_work = ActiveWork(store)
        self.notice_floor = store.desktop_notice_cursor() if notice_floor is None else notice_floor
        self.notice_changed = asyncio.Event()
        self.on_branch = self.workspace.register_branch
        self._connections = set()
        self._rollback_project = None

    async def poll_schedules(self, agent):
        await poll_schedules(self.store, self._runs, agent, providers=self.providers, workspace=self.workspace,
                             active_work=self.active_work,
                             blocked=lambda: self._rollback_project is not None,
                             steering=self.steering, finish_inputs=self._finish_inputs)

    def _finished_notice(self, task, status, elapsed):
        if title := completion_title(status, elapsed):
            self.store.event(task, None, "desktop_notification", {"title": title})

    def _notify(self, task):
        super()._notify(task)
        self.notice_changed.set()

    async def _subscribe(self, request, reader, writer):
        if request.get("notifications") is not True:
            return await super()._subscribe(request, reader, writer)
        after = request.get("last_seq")
        if after is None:
            after = self.notice_floor
        if type(after) is not int or not 0 <= after < 2**53:
            writer.write(b'{"ok":false,"error":"invalid_request"}\n')
            await writer.drain()
            return
        while not reader.at_eof():
            self.notice_changed.clear()
            cursor = self.store.desktop_notice_cursor()
            records = self.store.desktop_notice_events(after, cursor) if cursor > after else []
            notices = self._notification_payloads(records) if records and workbench_settings(self.store)["desktop_notifications"] else []
            writer.write(json.dumps({"ok": True, "cursor": cursor, "notices": notices}).encode() + b"\n")
            await writer.drain()
            after = cursor
            try:
                await asyncio.wait_for(self.notice_changed.wait(), 4)
                await asyncio.sleep(.15)
            except TimeoutError:
                pass

    def _notification_payloads(self, records):
        notices = []
        interrupted = set()
        for sequence, task, kind, data in records:
            if kind == "transport_approval_requested":
                pending = self._approvals.get(task)
                if not pending or pending[1].done() or data["approval_id"] != pending[0]["approval_id"]:
                    continue
                title, body = "LianCode 需要你的批准", approval_summary(data)
            else:
                if kind == "schedule_finished":
                    title = completion_title(data.get("status"), data.get("elapsed", 0))
                elif kind == "desktop_notification":
                    title = data["title"]
                else:
                    if task in interrupted:
                        continue
                    interrupted.add(task)
                    title = "任务执行中断"
                if not title or not (details := self.store.task_details(task)):
                    continue
                body = safe_text(details["title"])
            if not self.workspace.archived(task):
                notices.append({"seq": sequence, "task": task, "title": title, "body": body})
        return notices

    def _submission_busy(self, task, details):
        project = Path(details["project"]).resolve()
        if self._rollback_project and (project.is_relative_to(self._rollback_project)
                                       or self._rollback_project.is_relative_to(project)):
            return True
        for active in self._runs:
            active_project = Path(self.store.task_details(active)["project"]).resolve()
            if project.is_relative_to(active_project) or active_project.is_relative_to(project):
                return True
        return False

    async def _rollback(self, operation, task, run):
        if type(task) is not int or type(run) is not int or not 0 < run < 2**53 or not 0 < task < 2**53:
            return {"ok": False, "error": "invalid_request"}
        if not self.store.run_belongs_to_task(task, run) or not (details := self.store.task_details(task)):
            return {"ok": False, "error": "task_not_found"}
        project = Path(details["project"]).resolve()
        apply = operation == "rollback_apply"
        if self._submission_busy(task, details) or (apply and self._rollback_project):
            return {"ok": False, "error": "checkpoint_busy"}
        if apply:
            self._rollback_project = project
        worker = asyncio.create_task(asyncio.to_thread(rollback, self.store, project, run, apply=apply))
        try:
            files = await asyncio.shield(worker)
        except asyncio.CancelledError:
            await asyncio.gather(worker, return_exceptions=True)
            raise
        except (OSError, ValueError, BadZipFile) as error:
            return {"ok": False, "error": str(error)}
        finally:
            if apply:
                self._rollback_project = None
        if apply:
            self.store.add_message(task, {"role": "system", "content":
                "用户已还原过此会话中的工作区文件。此处之前的工具记录反映当时的状态，继续工作前请核对实际文件。"})
            self.store.event(task, run, "rollback_applied", {"run": run, "files": files})
        return {"ok": True, "files": files}

    def _submit_input(self, task, item):
        # This runs in a fresh Context, isolated from the previous submission.
        desktop_permission_mode.set(item.get("permission_mode", "ask"))
        return super()._submit_input(task, item)

    def _submission_hash(self, prompt, request):
        mode = desktop_permission_mode.get()
        attachments = desktop_attachments.get()
        if mode == "ask" and "direct" not in request and not attachments:
            return super()._submission_hash(prompt, request)
        fields = [prompt, desktop_direct.get()]
        if mode != "ask":
            fields.append(mode)
        if attachments:
            fields.append({"attachments": attachments})
        payload = json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()
        # Keep new permission modes distinct from existing UTF-8-only receipts.
        return sha256(payload if mode == "ask" else b"\xff" + payload).hexdigest()

    async def _connection(self, reader, writer):
        current = asyncio.current_task()
        self._connections.add(current)
        try:
            await super()._connection(reader, writer)
        finally:
            self._connections.remove(current)

    async def close(self):
        pending = [*self._connections, *self._runs.values()]
        for task in pending:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    async def _respond(self, request):
        try:
            return await self._respond_desktop(request)
        except json.JSONDecodeError:
            code, message, retryable = "invalid_local_data", "本地配置文件无法读取，请检查配置格式", False
        except sqlite3.Error as error:
            retryable = getattr(error, "sqlite_errorcode", 0) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            code, message = ("database_busy", "本地数据库正忙") if retryable else ("database_error", "无法读取或写入本地数据库")
        except PermissionError:
            code, message, retryable = "local_access_denied", "本地文件或目录访问被拒绝", False
        except OSError:
            code, message, retryable = "local_io_error", "本地文件读写失败", False
        except Exception:
            code, message, retryable = "bridge_internal", "本地服务处理请求时遇到异常", False
        return {"ok": False, "error": code, "code": code, "message": message, "retryable": retryable}

    async def _respond_desktop(self, request):
        operation = request.get("op")
        task = request.get("task")
        if type(task) is int and self.workspace.archived(task):
            return {"ok": False, "error": "task_not_found"}
        if operation == "doctor":
            if task is not None and (type(task) is not int or not (details := self.store.task_details(task))):
                return {"ok": False, "error": "task_not_found"}
            project = details["project"] if task is not None else self.store.settings("ui").get("current_project")
            after = self.store.last_message_id(task) if task is not None else 0
            checks = await inspect_environment(self.store, self.providers, self._client, project if project != FREE_PROJECT else None)
            report = {"id": uuid4().hex, "after_message_id": after, "checks": checks}
            persisted = task is not None and any(row["id"] == "sqlite" and row["status"] == "ok" for row in checks)
            if persisted:
                try:
                    self.store.event(task, None, "doctor_report", report)
                except sqlite3.Error:
                    persisted = False
            return {"ok": True, "report": report, "persisted": persisted}
        if operation == "background_work_stop":
            identifier = request.get("id")
            if type(task) is not int or not isinstance(identifier, str):
                return {"ok": False, "error": "invalid_request"}
            if not self.active_work.stop(task, identifier):
                return {"ok": False, "error": "background_work_inactive"}
            return {"ok": True}
        if operation in PREFERENCE_OPERATIONS:
            if operation == "snapshot_cleanup" and (self._runs or self._rollback_project):
                return {"ok": False, "error": "checkpoint_busy"}
            return await preferences(self.store, self._client, operation, request)
        if operation in FILE_OPERATIONS:
            project = request.get("project")
            if project == FREE_PROJECT:
                path = request.get("path")
                if (type(task) is not int or not (details := self.store.task_details(task))
                        or not self.workspace.context(details["project"], task)["free_conversation"]
                        or not isinstance(path, str) or Path(path).suffix.lower() not in OFFICE_SUFFIXES
                        or operation == "project_files"
                        or operation == "project_file_open" and request.get("editor") != "default"):
                    return {"ok": False, "error": "invalid_request"}
                project = details["project"]
            elif not isinstance(project, str) or project not in self.workspace.snapshot()["projects"]:
                return {"ok": False, "error": "project_not_found"}
            return await asyncio.to_thread(project_file_request, Path(project).resolve(), operation, request)
        if operation == "snapshot":
            snapshot = await super()._respond(request)
            if snapshot["ok"]:
                snapshot["budget"] = budget_for(self.store, task)
                snapshot["run_budget"] = run_budget(self.store)
                snapshot["compact_percent"] = workbench_settings(self.store)["compact_percent"]
                snapshot["background_work"] = self.active_work.snapshot(task)
            return snapshot
        if operation in ("rollback_preview", "rollback_apply"):
            return await self._rollback(operation, task, request.get("run"))
        if operation == "context_search":
            project, query = request.get("project"), request.get("query")
            if not isinstance(project, str) or not isinstance(query, str) or len(query) > 512:
                return {"ok": False, "error": "invalid_request"}
            workspace = self.workspace.snapshot()
            selected = type(task) is int and any(item["id"] == task and item["project"] == project
                                                  for item in workspace["tasks"])
            if project == FREE_PROJECT:
                root = None
            elif project in workspace["projects"] and Path(project).is_dir():
                root = Path(project).resolve()
            else:
                return {"ok": False, "error": "project_not_found"}
            return {"ok": True, "items": await asyncio.to_thread(context_choices, root, query, selected_task=selected)}
        if request.get("project") == FREE_PROJECT and (operation in EXTENSION_OPERATIONS or operation in DESKTOP_TOOLS_OPS):
            request = dict(request, project="")
        if operation in EXTENSION_OPERATIONS:
            return await respond_extensions(self.store, operation, request)
        if operation in DESKTOP_TOOLS_OPS:
            return desktop_tools_operation(self.store, operation, request, providers=self.providers)
        if operation in ("workspace", "provider_list"):
            try:
                self.providers.migrate_legacy(self.store.settings("models"), self.store.settings("ui").get("connection"))
            except keyring.errors.KeyringError:
                return {"ok": False, "error": "keyring_error"}
        if operation in PROVIDER_OPERATIONS:
            if operation == "provider_delete":
                identifier = request.get("id")
                if not isinstance(identifier, str):
                    return {"ok": False, "error": "invalid_request"}
                if self._runs:
                    return {"ok": False, "error": "task_busy"}
                prefix = f"provider:{identifier}:"
                aliases = self.providers.aliases()
                if any(aliases.get(name, name).startswith(prefix)
                       for name in self.store.settings("cron_connections").values()):
                    return {"ok": False, "error": "连接已绑定定时任务，请先调整任务的模型配置"}
            result = await self.providers.respond(operation, request)
            if result["ok"] and operation in ("provider_save", "provider_activate"):
                result["active_sessions"] = bool(self._runs)
            return result
        if operation == "workspace":
            return await asyncio.to_thread(self._workspace_snapshot)
        if operation == "list_tasks":
            return {"ok": True, "tasks": self.workspace.snapshot()["tasks"]}
        if operation in WORKSPACE_OPERATIONS:
            return self.workspace.respond(operation, request)
        if operation in ("save_model", "test_model"):
            return await self._model(operation, request)
        if operation == "set_task_model":
            if type(task) is not int or not 0 < task < 2**53 or self.store.task_details(task) is None:
                return {"ok": False, "error": "task_not_found"}
            if task in self._runs:
                return {"ok": False, "error": "task_busy"}
            name = request.get("model")
            if not self._has_model(name):
                return {"ok": False, "error": "model_not_found"}
            self.store.save("conversation_models", str(task), name)
            return {"ok": True}
        if operation in ("submit", "queue", "steer"):
            mode = request.get("permission_mode", "ask")
            if mode not in ("ask", "assist", "full"):
                return {"ok": False, "error": "invalid_request"}
            if operation != "submit":
                return self._request(request, input_permission=mode)
            name = request.get("model")
            if "model" in request and not self._has_model(name):
                return {"ok": False, "error": "model_not_found"}
            direct = None
            if "direct" in request:
                try:
                    direct = direct_tool(request["direct"])
                except ValueError:
                    return {"ok": False, "error": "invalid_request"}
            try:
                attachments = validate_attachments(request.get("attachments", []))
            except (ValueError, UnicodeError) as error:
                return {"ok": False, "error": str(error)}
            if attachments and direct:
                return {"ok": False, "error": "invalid_request"}
            if any(item["kind"] == "image" for item in attachments):
                saved = self.providers.connections(self.store.settings("models"))
                if not saved.get(name, {}).get("vision"):
                    return {"ok": False, "error": "vision_required"}
            selection = desktop_model.set(name)
            invocation = desktop_direct.set(direct)
            permission = desktop_permission_mode.set(mode)
            references = desktop_attachments.set(attachments)
            try:
                result = await super()._respond(request)
            finally:
                desktop_model.reset(selection)
                desktop_direct.reset(invocation)
                desktop_permission_mode.reset(permission)
                desktop_attachments.reset(references)
            if name is not None and result.get("ok") and not result.get("duplicate"):
                self.store.save("conversation_models", str(task), name)
            return result
        return await super()._respond(request)

    def _workspace_snapshot(self):
        ui = self.store.settings("ui")
        aliases = self.providers.aliases()
        catalog = self.providers.model_catalog()
        models = {model["name"]: model for model in self.providers.connections().values()}
        default = next((model["connection"] for group in catalog for model in group["models"] if model["is_default"]), None)
        current = ui.get("connection")
        return {
            "ok": True,
            **self.workspace.snapshot(),
            "models": list(models.values()),
            "model_catalog": catalog,
            "model_aliases": aliases,
            "current_model": default or aliases.get(current, current),
            "has_usable_model": bool(catalog),
            "conversation_models": self.store.settings("conversation_models"),
        }

    def _has_model(self, name):
        return isinstance(name, str) and name in self.providers.connections(self.store.settings("models"))

    async def _model(self, operation, request):
        secret, clear = request.get("secret", ""), request.get("clear_secret", False)
        if not isinstance(secret, str) or type(clear) is not bool:
            return {"ok": False, "error": "invalid_request"}
        try:
            config = _model_config(request.get("config"))
            secret = secret.strip()
            secret.encode("ascii")
        except (ValueError, InvalidOperation, httpx.InvalidURL):
            return {"ok": False, "error": "invalid_model"}
        try:
            saved = self.store.settings("models").get(config.name)
            if not clear and not secret:
                endpoint_changed = not saved or saved["endpoint"].rstrip("/") != config.endpoint.rstrip("/")
                if operation == "test_model" or endpoint_changed:
                    secret = keyring.get_password(KEYRING_SERVICE, config.name) or ""
                if endpoint_changed and secret:
                    return {"ok": False, "error": "model_secret_required"}
            if operation == "test_model":
                try:
                    async with asyncio.timeout(110):
                        message = await test_connection(self._client, config, "" if clear else secret)
                except TimeoutError:
                    message = "连接异常（请求超时），请检查网络与服务状态"
                return {"ok": True, "message": message}
            if config.fallback and not self._has_model(config.fallback):
                return {"ok": False, "error": "model_not_found"}
            if clear:
                if keyring.get_password(KEYRING_SERVICE, config.name):
                    keyring.delete_password(KEYRING_SERVICE, config.name)
            elif secret:
                keyring.set_password(KEYRING_SERVICE, config.name, secret)
        except keyring.errors.KeyringError:
            return {"ok": False, "error": "keyring_error"}
        model = asdict(config)
        self.store.save("models", config.name, model)
        self.store.save("ui", "connection", config.name)
        return {"ok": True, "model": model}
