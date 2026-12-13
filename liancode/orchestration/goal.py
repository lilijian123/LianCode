import json
from dataclasses import dataclass
from time import time


@dataclass(frozen=True)
class GoalDecision:
    action: str
    reason: str = ""


class GoalController:
    def __init__(self, store, session, emit=lambda *_: None, max_blocks=4):
        self.store = store
        self.session = str(session)
        self.emit = emit
        self.max_blocks = max_blocks
        self.blocks = 0

    def status(self):
        state = self.store.settings("session_goals").get(self.session)
        if state is None:
            return {"status": "inactive"}
        if state["status"] == "active":
            state["elapsed_seconds"] = max(0, int(time() - state["started_at"]))
        return state

    def set(self, condition):
        if not condition.strip():
            raise ValueError("目标条件不能为空")
        self.blocks = 0
        state = {"condition": condition.strip(), "status": "active", "evaluations": 0,
                 "started_at": time(), "reason": ""}
        self.save(state)
        return state

    def clear(self):
        state = dict(self.status(), status="cleared", reason="已清除目标")
        self.blocks = 0
        self.save(state)
        return state

    def save(self, state):
        self.store.save("session_goals", self.session, state)
        self.emit("goal_status", state)

    async def after_turn(self, messages, evaluate, background_pending=False):
        state = self.status()
        if state["status"] != "active":
            return GoalDecision("allow")
        if background_pending:
            return GoalDecision("defer", "等待后台工作结果")
        state.pop("elapsed_seconds", None)
        state["evaluations"] += 1
        try:
            verdict = await evaluate(state["condition"], goal_messages(messages))
            ok, reason, impossible = verdict["ok"], verdict["reason"], verdict.get("impossible", False)
            if type(ok) is not bool or type(impossible) is not bool or not isinstance(reason, str) or (ok and impossible):
                raise ValueError("目标评估字段无效")
        except Exception as error:
            state["reason"] = f"目标评估失败：{error}"
            self.save(state)
            return GoalDecision("pause", "目标评估失败，请查看目标详情后重试。")
        state["reason"] = reason
        if ok or impossible:
            state["status"] = "completed" if ok else "impossible"
            self.save(state)
            return GoalDecision("complete" if ok else "impossible", reason)
        self.blocks += 1
        if self.blocks >= self.max_blocks:
            state["reason"] = f"已达到连续验证上限，目标保留。{reason}"
            self.save(state)
            return GoalDecision("pause", "已达到连续验证上限，请调整目标或补充信息后继续。")
        self.save(state)
        return GoalDecision("block", reason or "目标尚未达到，请继续验证")


def goal_messages(messages, budget=24000):
    selected = []
    for message in reversed(messages):
        encoded = json.dumps(message, ensure_ascii=False)
        if len(encoded) > budget:
            if not selected:
                head, tail = budget * 2 // 3, budget // 3
                selected.append({"role": message.get("role", "tool"),
                                 "content": encoded[:head] + "\n[省略长输出]\n" + encoded[-tail:]})
            break
        selected.append(message)
        budget -= len(encoded)
    return list(reversed(selected))
