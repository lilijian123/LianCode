from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal

from .classifier import classify_action


PermissionMode = Literal["ask", "assist", "full"]


def decide_action(
    matched_rules: Iterable[str], classification: str | None
) -> Literal["allowed", "blocked", "escalate"]:
    rules = set(matched_rules)
    if "deny" in rules or "allow" not in rules:
        return "blocked"
    if classification == "auto":
        return "escalate" if "ask" in rules else "allowed"
    if classification == "require-approval":
        return "escalate"
    return "blocked"


class PermissionDenied(Exception):
    pass


class ApprovalPrompt(str):
    def __new__(cls, text, preview=None):
        result = super().__new__(cls, text)
        result.preview = preview
        return result


class ReusableApprovalPrompt(ApprovalPrompt):
    """A string prompt that also allows an explicit request-scoped approval."""


class TestApprovalPrompt(ReusableApprovalPrompt):
    reuse_label = "允许并记住此测试命令"


class ApprovalChoice(Enum):
    REUSE = "reuse"


@dataclass(frozen=True)
class ApprovalFeedback:
    text: str

    def __bool__(self):
        return False


@dataclass(frozen=True)
class PermissionRule:
    effect: Literal["allow", "deny", "ask"]
    actor: str | None = None
    tool: str | None = None
    action: str | None = None
    resource: Path | None = None


class PermissionPolicy:
    def __init__(self, settings=()):
        self._load_settings = settings if callable(settings) else None
        self._set_rules(self._load_settings() if self._load_settings is not None else settings)

    def _set_rules(self, settings):
        self._settings = tuple(settings.items() if isinstance(settings, Mapping) else settings)
        self.rules = dict(self._settings)

    def refresh(self):
        if self._load_settings is not None:
            self._set_rules(self._load_settings())

    def asks_each_time(self, tool):
        return (tool, "ask") in self._settings

    def decide(
        self,
        *,
        actor: str,
        tool: str,
        action: str | None,
        resource: Path | None,
        classification: str | None,
        grants: Iterable[PermissionRule] = (),
    ) -> Literal["allowed", "blocked", "escalate"]:
        effects = [
            effect
            for name, effect in self._settings
            if name == tool and effect in ("allow", "deny", "ask")
        ]
        effects.extend(
            rule.effect
            for rule in grants
            if (rule.actor is None or rule.actor == actor)
            and (rule.tool is None or rule.tool == tool)
            and (rule.action is None or rule.action == action)
            and (
                rule.resource is None
                or (resource is not None and resource.is_relative_to(rule.resource))
            )
        )
        return decide_action(effects, classification)

    def check(self, name, arguments, requires_approval):
        if self.rules.get(name) == "deny":
            raise PermissionDenied("项目权限规则已拒绝此工具")
        if name == "run_command" and classify_action("command", command=arguments["command"]) == "never":
            raise PermissionDenied("磁盘级操作超出项目工具权限")
        return requires_approval or self.rules.get(name) == "ask"
