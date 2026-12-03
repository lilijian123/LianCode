import asyncio
from time import time
from uuid import uuid4

from .records import Records, stamp


LEASE_SECONDS = 300
TASK_TOOLS = frozenset({
    "list_files", "find_files", "search", "read_file", "edit_file", "write_file", "run_command",
    "git_status", "git_diff", "git_log", "search_memory", "team_report", "team_finish",
})


class Teams:
    """Persistent teammates and explicit mailbox control, scoped to a session."""

    def __init__(self, store, scope, planning=None, *, clock=time):
        self.records = Records(store, scope, "team")
        self.runners = set()
        self.planning = planning
        self.clock = clock

    def spawn(self, name, role, require_plan=True):
        if not name.strip() or not role.strip() or name == "lead":
            raise ValueError("队友需要名称和角色，lead 保留给主代理")
        with self.records.change() as data:
            roster = data.setdefault("members", {})
            if name in roster:
                raise ValueError(f"队友已存在：{name}")
            member = {"name": name, "role": role, "status": "idle", "task": None, "version": 0,
                      "require_plan": require_plan, "plan": "required" if require_plan else "optional", "history": []}
            roster[name] = member
            return member

    def list(self):
        return list(self.records.load().get("members", {}).values())

    def recover(self, *, expire_claims=False):
        interrupted = 0
        with self.records.change() as data:
            for member in data.get("members", {}).values():
                if member["status"] == "working" and member["name"] not in self.runners:
                    member["status"] = "interrupted"
                    interrupted += 1
                    if expire_claims:
                        claim = data.get("claims", {}).get(member["task"], {})
                        if claim.get("status") in ("claimed", "in_progress") and "expires_at" in claim:
                            claim["expires_at"] = min(claim["expires_at"], self.clock())
        return interrupted

    def pending_requests(self, recipient="lead"):
        return [request for request in self.records.load().get("requests", {}).values()
                if request["recipient"] == recipient and request["status"] == "pending"]

    def has_work(self, member, tasks):
        if member["status"] in ("stopped", "interrupted"):
            return False
        if any(note["recipient"] == member["name"] and not note["read"]
               for note in self.records.load().get("mail", [])):
            return True
        if member["task"] is not None:
            return member["plan"] != "pending"
        return any(task["status"] == "pending" and not task["owner"] and not task["waiting_for"] for task in tasks)

    @staticmethod
    def _member(data, name):
        member = data.get("members", {}).get(name)
        if member is None:
            raise ValueError(f"队友不存在：{name}")
        return member

    def _message(self, data, sender, recipient, kind, text, **fields):
        for name in (sender, recipient):
            if name != "lead":
                self._member(data, name)
        mail = {"id": uuid4().hex, "sender": sender, "recipient": recipient, "kind": kind, "text": text,
                "created": stamp(), "read": False, **fields}
        data.setdefault("mail", []).append(mail)
        return mail

    def send(self, sender, recipient, text):
        if not text.strip():
            raise ValueError("消息不能为空")
        with self.records.change() as data:
            return self._message(data, sender, recipient, "message", text)

    def inbox(self, name, mark_read=True):
        with self.records.change() as data:
            if name != "lead":
                self._member(data, name)
            messages = [mail for mail in data.get("mail", []) if mail["recipient"] == name and not mail["read"]]
            if mark_read:
                for mail in messages:
                    mail["read"] = True
            return messages

    def request(self, sender, recipient, kind, text):
        if not text.strip():
            raise ValueError("请求需要说明内容")
        with self.records.change() as data:
            if kind == "shutdown" and sender == "lead" and recipient != "lead":
                member = self._member(data, recipient)
                if member["status"] == "stopped":
                    raise ValueError("队友已关闭")
            elif kind == "plan" and recipient == "lead" and sender != "lead":
                member = self._member(data, sender)
                if member["status"] == "stopped":
                    raise ValueError("队友已关闭")
                claim = data.get("claims", {}).get(member["task"], {})
                if "version" in claim:
                    if claim["status"] != "claimed" or self.clock() >= claim["expires_at"]:
                        raise ValueError("队友任务租约已失效")
                    claim["awaiting_plan"] = True
                member["plan"] = "pending"
            else:
                raise ValueError("计划审批由队友向主代理发起，关闭请求由主代理向队友发起")
            requests = data.setdefault("requests", {})
            if any(row["kind"] == kind and row["sender"] == sender and row["recipient"] == recipient
                   and row["status"] == "pending" and row["version"] == member["version"] for row in requests.values()):
                raise ValueError("已有待处理的同类请求")
            key = uuid4().hex
            request = {"id": key, "sender": sender, "recipient": recipient, "kind": kind, "text": text,
                       "status": "pending", "task": member["task"], "version": member["version"]}
            requests[key] = request
            self._message(data, sender, recipient, f"{kind}_request", text, request_id=key)
            return request

    def respond(self, actor, key, accept, reason=""):
        with self.records.change(with_db=True) as (data, db):
            request = data.get("requests", {}).get(key)
            if not request or request["recipient"] != actor or request["status"] != "pending":
                raise ValueError("请求不存在、已处理或不属于当前答复者")
            kind = request["kind"]
            member = self._member(data, request["sender"] if kind == "plan" else actor)
            if kind == "plan" and member["version"] != request["version"]:
                request["status"] = "expired"
                return request
            status = "approved" if accept else "rejected"
            request.update(status=status, reason=reason)
            if kind == "plan":
                member["plan"] = status
            elif accept:
                if member["task"] is not None:
                    task_id = member["task"]
                    claims = data.get("claims", {})
                    claim = claims.get(task_id, {})
                    if "version" in claim:
                        if actor in self.runners or claim["status"] != "claimed":
                            raise ValueError("任务仍在运行，等待队友结束后关闭")
                        with self.planning.change(task_id, db) as (_, task):
                            task.update(status="blocked", blocked_reason="队友已按协议关闭")
                        claim["status"] = "blocked"
                    else:
                        if self.planning:
                            self.planning.release(task_id, actor, db=db)
                        claims.pop(task_id, None)
                member.update(status="stopped", task=None, version=member["version"] + 1)
            self._message(data, actor, request["sender"], f"{kind}_response", reason, request_id=key, accepted=accept)
            return request

    def may_mutate(self, name, *, lease_version=None):
        data = self.records.load()
        member = self._member(data, name)
        claim = data.get("claims", {}).get(member["task"], {})
        if lease_version is not None and member["version"] != lease_version:
            return False
        if "version" in claim and (claim["owner"] != name or claim["version"] != member["version"]
                                   or claim["status"] != "in_progress" or self.clock() >= claim["expires_at"]):
            return False
        return member["status"] == "working" and member["task"] is not None and (
            not member["require_plan"] or member["plan"] == "approved"
        )

    def task_tools(self, name, entries, *, lease_version=None):
        permitted = (self.may_mutate(name) if lease_version is None
                     else self.may_mutate(name, lease_version=lease_version))
        return {key for key in TASK_TOOLS.intersection(entries) if permitted or not entries[key].approval}

    def claim(self, name, tasks):
        with self.records.change(with_db=True) as (data, db):
            member = self._member(data, name)
            if member["status"] != "idle" or member["task"] is not None:
                return None
            claims = data.setdefault("claims", {})
            done = {str(task["id"]) for task in tasks if task["status"] in ("done", "completed")}
            done.update(key for key, row in claims.items() if row["status"] == "completed")
            for task in tasks:
                key = str(task["id"])
                dependencies = {str(item) for item in task.get("depends_on", task.get("blocked_by", ()))}
                if task["status"] not in ("pending", "ready") or task.get("owner") or key in claims or not dependencies <= done:
                    continue
                if self.planning:
                    try:
                        task = self.planning.claim(key, name, db=db)
                    except ValueError:
                        continue
                claims[key] = {"owner": name, "status": "claimed"}
                member.update(task=key, version=member["version"] + 1, status="working",
                              plan="required" if member["require_plan"] else "optional")
                return task
            return None

    def claim_ready(self, name):
        if self.planning is None:
            return None
        with self.records.change(with_db=True) as (data, db):
            member = self._member(data, name)
            if member["status"] != "idle" or member["task"] is not None:
                return None
            tasks = self.planning.ready(db=db)
            if not tasks:
                return None
            key = tasks[0]["id"]
            self.planning.claim_ready(key, name, db=db)
            version = max(row["version"] for row in data["members"].values()) + 1
            expires_at = self.clock() + LEASE_SECONDS
            data.setdefault("claims", {})[key] = {
                "owner": name, "status": "claimed", "version": version, "expires_at": expires_at,
            }
            member.update(task=key, version=version, status="working",
                          plan="required" if member["require_plan"] else "optional")
            return {"task_id": key, "lease_version": version, "expires_at": expires_at}

    async def start_claimed(self, name, task_id, lease_version, worktrees):
        task_id = str(task_id)
        if (self.planning is None or worktrees.records.scope != self.records.scope
                or worktrees.records.store.path.resolve() != self.records.store.path.resolve()):
            raise ValueError("工作树与团队不在同一任务范围")

        def require_claim(data):
            member = self._member(data, name)
            claim = data.get("claims", {}).get(task_id, {})
            if (member["task"] != task_id or member["status"] != "working" or member["version"] != lease_version
                    or claim.get("status") != "claimed" or claim.get("owner") != name
                    or claim.get("version") != lease_version or "expires_at" not in claim
                    or self.clock() >= claim["expires_at"]):
                raise ValueError("任务租约版本不匹配或已过期")
            return claim

        require_claim(self.records.load())
        binding = worktrees.binding_for(task_id)
        if not binding or binding["task"] != task_id:
            raise ValueError("任务工作树与租约绑定不一致")
        reused = (binding["owner"], binding["lease_version"]) != (name, lease_version)
        if reused:
            if (binding["lease_version"] is None
                    or self.planning.get(task_id).get("recovered_lease") != binding["lease_version"]):
                raise ValueError("任务工作树与租约绑定不一致")
            await worktrees.verify_recoverable(binding)
        else:
            await worktrees.verify_populated(binding)

        with self.records.change(with_db=True) as (data, db):
            claim = require_claim(data)
            if worktrees.binding_for(task_id, db=db) != binding:
                raise ValueError("任务工作树绑定已变更")
            if reused:
                task = self.planning.read_task(db, task_id)
                if (task.get("recovered_lease") != binding["lease_version"]
                        or task["assigned_worktree"] != binding["path"]):
                    raise ValueError("任务工作树恢复记录已变更")
                worktrees.rebind(task_id, name, lease_version, db=db)
            task = self.planning.start_claim(task_id, binding["path"], name, db=db)
            claim["status"] = "in_progress"
            return task

    def heartbeat(self, name, task_id, lease_version):
        with self.records.change() as data:
            claim = data.get("claims", {}).get(task_id)
            now = self.clock()
            if (not claim or claim["owner"] != name or claim["status"] not in ("claimed", "in_progress")
                    or claim.get("version") != lease_version or "expires_at" not in claim
                    or now >= claim["expires_at"]):
                return False
            claim["expires_at"] = now + LEASE_SECONDS
            return True

    def resume_plan(self, name, task_id, lease_version):
        with self.records.change() as data:
            member = self._member(data, name)
            claim = data.get("claims", {}).get(task_id, {})
            if (member["task"] != task_id or member["plan"] not in ("approved", "rejected")
                    or (claim.get("owner"), claim.get("version")) != (name, lease_version)
                    or claim["status"] != "claimed" or not claim.get("awaiting_plan")
                    or self.clock() >= claim["expires_at"]):
                return False
            del claim["awaiting_plan"]
            return True

    def expired_claims(self):
        claims = self.records.load().get("claims", {})
        now = self.clock()
        return [
            {"task_id": key, "owner": claim["owner"], "lease_version": claim["version"], "expires_at": claim["expires_at"]}
            for key, claim in claims.items()
            if claim["status"] in ("claimed", "in_progress") and "expires_at" in claim and now >= claim["expires_at"]
        ]

    def report_claim(self, name, task_id, lease_version, detail, *, success):
        with self.records.change(with_db=True) as (data, db):
            member = self._member(data, name)
            claim = data.get("claims", {}).get(task_id, {})
            if (member["task"] != task_id or member["version"] != lease_version
                    or (claim.get("owner"), claim.get("version")) != (name, lease_version)
                    or claim["status"] not in ("claimed", "in_progress")):
                raise ValueError("任务租约版本不匹配")
            if success:
                if self.clock() >= claim["expires_at"] or (member["require_plan"] and member["plan"] != "approved"):
                    raise ValueError("任务租约已过期或计划尚未批准")
                self.planning.submit_review(task_id, detail, name, db=db)
                status = "review"
            else:
                with self.planning.change(task_id, db) as (_, task):
                    if (task["status"], task["owner"]) != (claim["status"], name):
                        raise ValueError("任务状态与队友租约不一致")
                    task.update(status="blocked", blocked_reason=detail)
                status = "blocked"
            claim["status"] = status
            result = {"task": task_id, "detail": detail, "success": success, "status": status,
                      "lease_version": lease_version, "time": stamp()}
            member["history"].append(result)
            member.update(status="idle", task=None, version=lease_version + 1)
            self._message(data, name, "lead", "result", detail, task=task_id, success=success)
            return result

    def resolve_review(self, task_id, lease_version, accept):
        with self.records.change(with_db=True) as (data, db):
            claim = data.get("claims", {}).get(task_id, {})
            if claim.get("status") != "review" or claim.get("version") != lease_version:
                raise ValueError("任务验收租约不匹配")
            task = self.planning.finish_review(task_id, accept, claim["owner"], db=db)
            claim["status"] = task["status"]
            return task

    async def recover_expired(self, name, task_id, lease_version, worktrees, *, execution_ended=False):
        """Fence an expired lease. Only the host may attest that its executor and children exited."""
        task_id = str(task_id)
        if (self.planning is None or worktrees.records.scope != self.records.scope
                or worktrees.records.store.path.resolve() != self.records.store.path.resolve()):
            raise ValueError("工作树与团队不在同一任务范围")

        def require_expired(data):
            member = self._member(data, name)
            claim = data.get("claims", {}).get(task_id, {})
            if (member["task"] != task_id or member["version"] != lease_version
                    or (claim.get("owner"), claim.get("version")) != (name, lease_version)
                    or claim.get("status") not in ("claimed", "in_progress")
                    or "expires_at" not in claim or self.clock() < claim["expires_at"]):
                raise ValueError("没有匹配的过期任务租约")
            return member, claim

        require_expired(self.records.load())
        binding = worktrees.binding_for(task_id)
        reason = None
        if execution_ended is not True or name in self.runners:
            reason = "execution_not_ended"
        elif not binding or (binding["task"], binding["owner"], binding["lease_version"]) != (task_id, name, lease_version):
            reason = "worktree_unsafe"
        else:
            try:
                await worktrees.verify_recoverable(binding)
            except (OSError, ValueError):
                reason = "worktree_unsafe"

        with self.records.change(with_db=True) as (data, db):
            member, claim = require_expired(data)
            if name in self.runners:
                reason = "execution_not_ended"
            elif worktrees.binding_for(task_id, db=db) != binding:
                reason = "worktree_unsafe"
            with self.planning.change(task_id, db) as (_, task):
                if (task["status"], task["owner"]) != (claim["status"], name):
                    raise ValueError("任务状态与过期租约不一致")
                if reason is None:
                    reason = self._recovery_checkpoint_reason(db, task, binding, claim)
                if reason:
                    task.update(status="blocked", recovery_blocked_reason=reason)
                    claim["status"] = "blocked"
                    member["status"] = "interrupted"
                else:
                    task.update(status="pending", owner=None, assigned_worktree=binding["path"],
                                recovered_lease=lease_version)
                    del data["claims"][task_id]
                    member["status"] = "idle"
                member.update(task=None, version=member["version"] + 1,
                              plan="required" if member["require_plan"] else "optional")
            return task

    def _recovery_checkpoint_reason(self, db, task, binding, claim):
        from ..agent.recovery import recovery_activity_reason

        task_id = task["id"]
        checkpoint = self.records.store.harness_checkpoint(task_id, db=db)
        if checkpoint is None:
            return "checkpoint_missing"
        lease = checkpoint.get("lease") or {}
        if (checkpoint["task"] != task_id or checkpoint["worktree"] != binding
                or (lease.get("task_id"), lease.get("owner"), lease.get("lease_version"))
                != (task_id, claim["owner"], claim["version"])
                or not any(node["id"] == task_id and node["status"] == task["status"]
                           and node["assigned_worktree"] == task["assigned_worktree"] for node in checkpoint["dag"])
                or task["assigned_worktree"] not in (None, binding["path"])):
            return "checkpoint_mismatch"
        return recovery_activity_reason(self.records.store, task_id, checkpoint, db=db)

    def finish(self, name, detail, success=True, *, lease_version=None):
        with self.records.change(with_db=True) as (data, db):
            member = self._member(data, name)
            if member["status"] != "working":
                raise ValueError("当前队友不在工作状态")
            key = member["task"]
            claims = data.get("claims", {})
            claim = claims.get(key, {})
            expires_at = claim.get("expires_at")
            if ((lease_version is not None or expires_at is not None) and lease_version != claim.get("version")
                    or expires_at is not None and self.clock() >= expires_at):
                raise ValueError("任务租约版本不匹配或已过期")
            if key is not None:
                if claim.get("owner") != name:
                    raise ValueError("当前队友不持有任务")
                if success:
                    if member["require_plan"] and member["plan"] != "approved":
                        raise ValueError("队友任务需要先审批计划")
                    if self.planning:
                        self.planning.complete(key, name, db=db)
                    claim["status"] = "completed"
                else:
                    if self.planning:
                        self.planning.release(key, name, db=db)
                    claims.pop(key)
            result = {"task": key, "detail": detail, "success": success, "time": stamp()}
            member["history"].append(result)
            member.update(status="idle", task=None, version=member["version"] + 1,
                          plan="required" if member["require_plan"] else "optional")
            self._message(data, name, "lead", "result", detail, task=key, success=success)
            self._message(data, name, "lead", "idle_notification", "队友已空闲")
            return result

    async def run_idle(self, name, tasks, runner):
        """Run one assignment or inbox turn using the host's model runner."""
        data = self.records.load()
        member = self._member(data, name)
        claim = data.get("claims", {}).get(member["task"], {})
        if member["status"] == "stopped" or name in self.runners or "version" in claim:
            return None
        mailbox = sorted(self.inbox(name, mark_read=False), key=lambda item: item["kind"] == "message")
        if member["task"] is not None:
            assignment = next((task for task in tasks if str(task["id"]) == member["task"]), None)
        else:
            assignment = None if mailbox else self.claim(name, tasks)
        if not mailbox and assignment is None:
            return None
        if mailbox or member["task"] is not None:
            with self.records.change() as data:
                self._member(data, name)["status"] = "working"
        self.runners.add(name)
        try:
            result = await runner(self._member(self.records.load(), name), assignment, mailbox)
        except asyncio.CancelledError:
            if self._member(self.records.load(), name)["status"] != "stopped":
                self.finish(name, "队友运行已取消", success=False)
            raise
        except Exception as error:
            if self._member(self.records.load(), name)["status"] == "stopped":
                raise
            return self.finish(name, str(error), success=False)
        finally:
            self.runners.discard(name)
        if mailbox:
            seen = {mail["id"] for mail in mailbox}
            with self.records.change() as data:
                for mail in data.get("mail", []):
                    if mail["id"] in seen:
                        mail["read"] = True
        member = self._member(self.records.load(), name)
        if member["status"] == "stopped":
            return {"task": None, "detail": "队友已按协议关闭", "success": True}
        if member["task"] is not None and member["require_plan"] and member["plan"] != "approved":
            with self.records.change() as data:
                member = self._member(data, name)
                result = {"task": member["task"], "detail": str(result), "status": "waiting_plan", "time": stamp()}
                member["history"].append(result)
                member["status"] = "idle"
                self._message(data, name, "lead", "result", result["detail"], task=member["task"])
                self._message(data, name, "lead", "idle_notification", "等待任务计划审批")
                return result
        if isinstance(result, dict):
            return self.finish(name, result["detail"], success=result["success"])
        return self.finish(name, str(result))
