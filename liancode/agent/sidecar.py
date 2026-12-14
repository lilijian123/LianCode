"""Console entry point for the local Ink session server and desktop bridge."""

import argparse
import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path

import keyring

from .desktop_bridge import DesktopSessionServer, desktop_attachments, desktop_direct, desktop_model, desktop_permission_mode
from .desktop_workspace import DesktopWorkspace
from .model import KEYRING_SERVICE, ModelConnection
from .providers import Providers, open_http_client
from .recovery import interrupt_for_recovery, recover_desktop_work
from .runtime import Agent
from ..memory.attachments import resolve_attachments
from .transport import LocalSessionServer, SessionWriterActive, exclusive_session_writer
from ..storage import Store


async def _serve(store, token, port, model, desktop=False, notice_floor=None):
    # The caller holds the database writer lock. Windows shell children belong to kill-on-close jobs.
    cooperating_writer = os.name == "nt"

    def execution_has_ended(expired):
        checkpoint = store.harness_checkpoint(expired["task_id"])
        lease = (checkpoint or {}).get("lease") or {}
        return (lease.get("executor") == "local_session_writer"
                and lease.get("owner") == expired["owner"]
                and lease.get("lease_version") == expired["lease_version"])

    providers = Providers()
    async with open_http_client() as client:
        agent = Agent(store, client)

        async def dispatch(task, prompt, emit, approve):
            project = store.task_details(task)["project"]
            if desktop:
                models = store.settings("models")
                aliases = providers.aliases()
                selected = desktop_model.get() or model
                if not selected:
                    available = providers.connections(models)
                    remembered = store.settings("conversation_models").get(str(task))
                    previous = (store.task_connection(task) or {}).get("name")
                    selected = remembered if remembered in available else previous if previous in available else None
                selected = selected or providers.current_model()
                legacy = selected or store.settings("ui").get("connection")
                saved = models.get(legacy) if legacy not in aliases else None
            else:
                selected = model or store.settings("conversation_models").get(str(task))
                saved = store.settings("models").get(selected) or store.task_connection(task)
            try:
                provider_runtime = providers.runtime(selected or (saved or {}).get("name"))
                if provider_runtime:
                    provider, config, secret = provider_runtime
                elif saved:
                    config = ModelConnection(**saved)
                    secret = keyring.get_password(KEYRING_SERVICE, config.name) or ""
            except keyring.errors.KeyringError:
                emit("transport_error", "无法读取系统凭据库")
                return "失败"
            if not (provider_runtime or saved) or not Path(project).is_dir():
                emit("transport_error", "请检查项目目录和已保存的模型连接")
                return "失败"

            def relay(kind, value):
                if kind == "text":
                    emit(kind, value)

            async def run(runner):
                workspace_context = workspace.context(project, task)
                references = desktop_attachments.get()
                if workspace_context.get("free_conversation") and any(
                    item["kind"] in ("file", "directory", "diff") for item in references
                ):
                    emit("transport_error", "自由对话可使用拖入的附件和本对话的终端输出。项目引用需要先选择项目。")
                    return "失败"
                if any(item["kind"] == "image" for item in references) and not config.vision:
                    emit("transport_error", "当前模型未启用视觉，不支持图片")
                    return "失败"
                referenced_text, images = await resolve_attachments(store, task, Path(project).resolve(), references,
                                                                     config.context_tokens) if references else ("", ())
                return await runner.run(task, project, config, secret, prompt, relay, approve=approve,
                                        direct=desktop_direct.get() if desktop else None,
                                        permission_mode=desktop_permission_mode.get(),
                                        coordinator=True, cooperating_writer=cooperating_writer,
                                        code_checkpoint=desktop,
                                        active_work=bridge.active_work if bridge else None,
                                        steer=service.steering(task),
                                        referenced_text=referenced_text, images=images,
                                        execution_has_ended=execution_has_ended if cooperating_writer else None,
                                        **workspace_context)

            async with AsyncExitStack() as stack:
                backup = await providers.fallback_runtime(config, store, client, stack)
                primary = (await stack.enter_async_context(open_http_client(provider["network_mode"], provider["proxy_url"]))
                           if provider_runtime else client)
                return await run(Agent(store, primary, fallback=backup))

        bridge = DesktopSessionServer(store, token, dispatch, client, notice_floor) if desktop else None
        if bridge:
            providers = bridge.providers
            providers.migrate_legacy(store.settings("models"), store.settings("ui").get("connection"))
        service = bridge or LocalSessionServer(store, token, dispatch)
        workspace = bridge.workspace if bridge else DesktopWorkspace(store, service._runs)
        service.on_branch = workspace.register_branch
        for task in store.settings("session_inputs"):
            service._finish_inputs(int(task), "已中断")
        server = await service.start(port)
        async with server:
            host, bound_port = server.sockets[0].getsockname()
            ready = {"host": host, "port": bound_port}
            if desktop:
                ready["status"] = "ready"
            print(json.dumps(ready), flush=True)
            if bridge:
                schedules = asyncio.create_task(bridge.poll_schedules(agent))
                try:
                    await asyncio.to_thread(sys.stdin.buffer.read)
                finally:
                    server.close()
                    schedules.cancel()
                    await asyncio.gather(schedules, return_exceptions=True)
                    await bridge.close()
            else:
                await server.serve_forever()


def main():
    # Windows may pipe the packaged CLI's Chinese help to a legacy code page.
    for output in (sys.stdout, sys.stderr):
        if hasattr(output, "reconfigure"):
            output.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="LianCode 本机会话服务")
    parser.add_argument("--store", required=True, type=Path, help="LianCode 的 SQLite 数据库")
    parser.add_argument("--port", type=int, default=0, help="回环端口，默认由系统分配")
    parser.add_argument("--model", help="桌面端已保存的模型连接名称，默认沿用任务最近一次连接")
    parser.add_argument("--list-tasks", action="store_true", help="列出数据库中的任务 ID")
    parser.add_argument("--desktop-bridge", action="store_true", help="启用桌面工作台操作，标准输入管道关闭时退出")
    args = parser.parse_args()
    if not args.desktop_bridge and not args.store.is_file():
        parser.error("--store 必须指向已有的 LianCode 数据库")
    token = os.environ.pop("LIANCODE_SESSION_TOKEN", "")
    if not args.list_tasks and (not token or not token.isascii()):
        parser.error("请设置非空 ASCII 环境变量 LIANCODE_SESSION_TOKEN")
    if not 0 <= args.port <= 65535:
        parser.error("--port 必须在 0 到 65535 之间")
    try:
        with exclusive_session_writer(args.store):
            store = Store(args.store)
            if args.list_tasks:
                print(json.dumps(store.task_catalog()))
                return
            if args.model and args.model not in store.settings("models"):
                parser.error("--model 必须是已保存的模型连接名称")
            notice_floor = store.desktop_notice_cursor() if args.desktop_bridge else None
            interrupt_for_recovery(store)
            if args.desktop_bridge:
                recover_desktop_work(store)
            store.interrupt_transport_submissions()
            asyncio.run(_serve(store, token, args.port, args.model, args.desktop_bridge, notice_floor))
    except SessionWriterActive:
        if args.desktop_bridge:
            print(json.dumps({"status": "error", "code": "database_in_use",
                              "message": "已有 LianCode 进程正在使用该数据库"}, ensure_ascii=True), flush=True)
        parser.error("已有 LianCode 进程正在使用该数据库")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
