import json

from ..collaboration import BackgroundJobs, Teams


def _uncertain_batches(query, task_id=None):
    return query("""
        SELECT task,run,json_extract(body, '$[0].tool_calls[' || (json_array_length(body) - 1) || '].id')
        FROM tool_batches WHERE (? IS NULL OR task=?)
        AND json_array_length(body, '$[0].tool_calls') >= json_array_length(body)
    """, (task_id, task_id))


def interrupt_for_recovery(store):
    """Record ambiguous calls before startup cleanup empties the tool journal."""
    for task_id, run, call_id in _uncertain_batches(store._query):
        store.event(task_id, run, "recovery_uncertain_tool", {"call_id": call_id})
    store.interrupt_unfinished()


def recover_desktop_work(store):
    """Reconcile persisted workers before desktop clients reconnect."""
    for scope in store.settings("collaboration:jobs"):
        if recovered := BackgroundJobs(store, scope).recover():
            store.event(scope, None, "sidecar_work_interrupted", {"status": "已中断", "jobs": recovered})
    for scope in store.settings("collaboration:team"):
        if interrupted := Teams(store, scope).recover(expire_claims=True):
            store.event(scope, None, "sidecar_work_interrupted", {"status": "已中断", "teammates": interrupted})


def recovery_activity_reason(store, task_id, checkpoint, *, db=None):
    query = store._query if db is None else db.execute
    if checkpoint["unknown_batches"] or list(_uncertain_batches(query, task_id)):
        return "unknown_tool_effects"
    for kind, body in query("SELECT kind,body FROM events WHERE task=? AND id>? ORDER BY id",
                            (task_id, checkpoint["event_seq"])):
        if kind == "recovery_uncertain_tool":
            return "unknown_tool_effects"
        if kind != "state" or json.loads(body)["status"] != "已中断":
            return "checkpoint_stale"
    # Legacy startup also flushes the journal, but leaves this synthetic result in history.
    if list(query("""
        SELECT 1 FROM messages WHERE task=? AND json_extract(body, '$.role')='tool'
        AND json_extract(body, '$.content')='上次执行中断，无法确认此工具是否已产生效果。请先检查当前状态，再决定是否重新执行。'
        LIMIT 1
    """, (task_id,))):
        return "unknown_tool_effects"
    return None


async def recover_expired_leases(team, worktrees, *, execution_has_ended=None):
    """Recover each expired lease using host evidence about the previous executor."""
    results = []
    for lease in team.expired_claims():
        ended = execution_has_ended is not None and execution_has_ended(lease) is True
        results.append(await team.recover_expired(lease["owner"], lease["task_id"], lease["lease_version"],
                                                  worktrees, execution_ended=ended))
    return results
