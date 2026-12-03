"""Desktop operations on the authenticated local session connection."""

import asyncio
import json
from contextvars import ContextVar
from dataclasses import asdict, fields
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile

import httpx
import keyring

from ..tools.permissions import PermissionMode
from ..tools.checkpoint import rollback
from .model import KEYRING_SERVICE, ModelConnection, test_connection
from .desktop_cron import poll_schedules
from .desktop_extensions import EXTENSION_OPERATIONS, respond_extensions
from .desktop_tools import DESKTOP_TOOLS_OPS, desktop_tools_operation, direct_tool
from .desktop_workspace import FREE_PROJECT, WORKSPACE_OPERATIONS, DesktopWorkspace
from .providers import PROVIDER_OPERATIONS, Providers
from .transport import LocalSessionServer


# An accepted submit spawns a task that inherits these request values.
desktop_model = ContextVar("desktop_model", default=None)
desktop_direct = ContextVar("desktop_direct", default=None)
desktop_permission_mode: ContextVar[PermissionMode] = ContextVar("desktop_permission_mode", default="ask")
MODEL_FIELDS = {field.name for field in fields(ModelConnection)}


def _model_config(raw):
    if not isinstance(raw, dict) or not {"name", "endpoint", "model"} <= raw.keys():
        raise ValueError
    config = ModelConnection("", "", "")
    for key, value in raw.items():
        if key not in MODEL_FIELDS or type(value) is not type(getattr(config, key)):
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
            and min(config.units, config.context_tokens, config.max_rounds) > 0):
        raise ValueError
    for price in (config.input_price, config.output_price):
        if price:
            amount = Decimal(price)
            if not amount.is_finite() or amount < 0:
                raise ValueError
    return config


class DesktopSessionServer(LocalSessionServer):
    def __init__(self, store, token, dispatch, client):
        super().__init__(store, token, dispatch)
        self._client = client
        self.providers = Providers()
        self.workspace = DesktopWorkspace(store, self._runs)
        self._connections = set()
        self._rollback_project = None

    async def poll_schedules(self, agent):
        await poll_schedules(self.store, self._runs, agent, providers=self.providers, workspace=self.workspace,
                             blocked=lambda: self._rollback_project is not None)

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

    def _submission_hash(self, prompt, request):
        mode = desktop_permission_mode.get()
        if mode == "ask" and "direct" not in request:
            return super()._submission_hash(prompt, request)
        fields = [prompt, desktop_direct.get()]
        if mode != "ask":
            fields.append(mode)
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
        operation = request.get("op")
        task = request.get("task")
        if type(task) is int and self.workspace.archived(task):
            return {"ok": False, "error": "task_not_found"}
        if operation in ("rollback_preview", "rollback_apply"):
            return await self._rollback(operation, task, request.get("run"))
        if request.get("project") == FREE_PROJECT and (operation in EXTENSION_OPERATIONS or operation in DESKTOP_TOOLS_OPS):
            request = dict(request, project="")
        if operation in EXTENSION_OPERATIONS:
            return await respond_extensions(self.store, operation, request)
        if operation in DESKTOP_TOOLS_OPS:
            return desktop_tools_operation(self.store, operation, request, providers=self.providers)
        if operation in PROVIDER_OPERATIONS:
            result = await self.providers.respond(operation, request)
            if result["ok"] and operation in ("provider_save", "provider_activate"):
                result["active_sessions"] = bool(self._runs)
            return result
        if operation == "workspace":
            ui = self.store.settings("ui")
            models = self.store.settings("models")
            models.update(self.providers.connections())
            return {
                "ok": True,
                **self.workspace.snapshot(),
                "models": [{key: value for key, value in model.items() if key in MODEL_FIELDS}
                           for model in models.values()],
                "current_model": self.providers.current_model() or ui.get("connection"),
                "conversation_models": self.store.settings("conversation_models"),
            }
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
        if operation == "submit":
            mode = request.get("permission_mode", "ask")
            if mode not in ("ask", "assist", "full"):
                return {"ok": False, "error": "invalid_request"}
            name = request.get("model")
            if "model" in request and not self._has_model(name):
                return {"ok": False, "error": "model_not_found"}
            direct = None
            if "direct" in request:
                try:
                    direct = direct_tool(request["direct"])
                except ValueError:
                    return {"ok": False, "error": "invalid_request"}
            selection = desktop_model.set(name)
            invocation = desktop_direct.set(direct)
            permission = desktop_permission_mode.set(mode)
            try:
                result = await super()._respond(request)
            finally:
                desktop_model.reset(selection)
                desktop_direct.reset(invocation)
                desktop_permission_mode.reset(permission)
            if name is not None and result.get("ok") and not result.get("duplicate"):
                self.store.save("conversation_models", str(task), name)
            return result
        return await super()._respond(request)

    def _has_model(self, name):
        return isinstance(name, str) and (
            name in self.store.settings("models") or name in self.providers.connections()
        )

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
