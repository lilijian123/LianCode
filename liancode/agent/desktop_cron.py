import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
from time import monotonic

import keyring

from ..collaboration import CronScheduler
from ..collaboration.schedule import ScheduledRunStopped
from ..preferences import workbench_settings
from .model import KEYRING_SERVICE, ModelConnection
from .providers import open_http_client
from .runtime import Agent


async def run_due_schedule(store, runs, agent, *, providers=None, workspace=None, steering=None, finish_inputs=None,
                           active_work=None):
    if runs:
        return
    models = store.settings("models")
    if providers:
        models = providers.connections(models)
    connections = store.settings("cron_connections")
    for scope in store.settings("collaboration:cron"):
        task = store.task_details(scope)
        if not task or (workspace and workspace.archived(scope)) or not Path(task["project"]).is_dir():
            continue
        name = connections.get(scope) or (store.task_connection(scope) or {}).get("name")
        if name not in models:
            continue
        scheduler = CronScheduler(store, scope)
        if not scheduler.has_runnable_pending():
            continue
        config = ModelConnection(**models[name])
        task_id = task["id"]
        poller = asyncio.current_task()
        final_status = "失败"

        async def execute(payload):
            nonlocal final_status
            prompt = "计划任务 · " + payload
            context = workspace.context(task["project"], task_id) if workspace else {}
            provider_runtime = providers.runtime(config.name) if providers else None
            async with AsyncExitStack() as stack:
                backup = await providers.fallback_runtime(config, store, agent.client, stack) if providers else None
                if provider_runtime:
                    provider, connection, secret = provider_runtime
                    client = await stack.enter_async_context(open_http_client(provider["network_mode"], provider["proxy_url"]))
                    runner = Agent(store, client, agent.hooks, fallback=backup)
                else:
                    connection = config
                    secret = keyring.get_password(KEYRING_SERVICE, config.name) or ""
                    runner = Agent(store, agent.client, agent.hooks, fallback=backup) if backup else agent
                options = {"steer": steering(task_id)} if steering else {}
                if active_work:
                    options["active_work"] = active_work
                status = await runner.run(task_id, task["project"], connection, secret, prompt, lambda *_: None,
                                          unattended=True, **context, **options)
                final_status = status
            if status == "已停止":
                if poller.cancelling():
                    raise asyncio.CancelledError()
                raise ScheduledRunStopped()
            if status != "已完成":
                raise RuntimeError("计划任务执行失败，详情请查看原会话")
            return status

        started = monotonic()
        worker = asyncio.create_task(scheduler.tick(execute, retry_failed=False))
        runs[task_id] = worker
        try:
            await worker
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
        finally:
            runs.pop(task_id, None)
            store.event(task_id, None, "schedule_finished", {"title": task["title"], "status": final_status,
                                                              "elapsed": monotonic() - started})
            if finish_inputs:
                finish_inputs(task_id, final_status)
        return


async def poll_schedules(store, runs, agent, *, providers=None, workspace=None, blocked=lambda: False,
                         steering=None, finish_inputs=None, active_work=None):
    while True:
        await asyncio.sleep(15)
        if not blocked() and workbench_settings(store)["cron_enabled"]:
            await run_due_schedule(store, runs, agent, providers=providers, workspace=workspace,
                                   steering=steering, finish_inputs=finish_inputs, active_work=active_work)
