import unittest
from pathlib import Path

from liancode.tools.classifier import classify_action
from liancode.tools.permissions import PermissionPolicy, PermissionRule, decide_action


class ActionClassificationTest(unittest.TestCase):
    def test_read_is_automatic(self):
        self.assertEqual(classify_action("read"), "auto")

    def test_write_requires_approval(self):
        self.assertEqual(classify_action("write"), "require-approval")

    def test_command_requires_approval(self):
        self.assertEqual(classify_action("command", command="git status"), "require-approval")

    def test_disk_operations_are_never_allowed(self):
        for command in ("format ", "diskpart", "mkfs ", "echo done; DISKPART.EXE"):
            with self.subTest(command=command):
                self.assertEqual(classify_action("command", command=command), "never")

    def test_unknown_actions_remain_unclassified_and_blocked(self):
        for action in (None, "unknown"):
            with self.subTest(action=action):
                classification = classify_action(action)
                self.assertIsNone(classification)
                self.assertEqual(decide_action(("allow",), classification), "blocked")


class PermissionDecisionTest(unittest.TestCase):
    def test_deny_overrides_allow_in_either_order(self):
        for rules in (("allow", "deny"), ("deny", "allow")):
            with self.subTest(rules=rules):
                self.assertEqual(decide_action(iter(rules), "auto"), "blocked")

    def test_never_blocks_with_allow(self):
        self.assertEqual(decide_action(("allow",), "never"), "blocked")

    def test_missing_allow_blocks_auto(self):
        self.assertEqual(decide_action((), "auto"), "blocked")

    def test_missing_classification_blocks_with_allow(self):
        self.assertEqual(decide_action(("allow",), None), "blocked")

    def test_unknown_classification_blocks_with_allow(self):
        self.assertEqual(decide_action(("allow",), "unknown"), "blocked")

    def test_auto_allows_with_allow(self):
        self.assertEqual(decide_action(iter(("allow",)), "auto"), "allowed")

    def test_require_approval_escalates_with_allow(self):
        self.assertEqual(decide_action(("allow",), "require-approval"), "escalate")


class ScopedPermissionTest(unittest.TestCase):
    def setUp(self):
        self.scope = Path.cwd() / "docs"
        self.intent = {
            "actor": "agent",
            "tool": "read_file",
            "action": "read",
            "resource": self.scope / "chapter" / "notes.md",
            "classification": "auto",
        }

    def test_allow_requires_each_scope_to_match(self):
        policy = PermissionPolicy()
        grant = PermissionRule("allow", "agent", "read_file", "read", self.scope)
        self.assertEqual(policy.decide(**self.intent, grants=(grant,)), "allowed")
        root_intent = self.intent | {"resource": self.scope}
        self.assertEqual(policy.decide(**root_intent, grants=(grant,)), "allowed")
        for different_scope in (
            {"actor": "other"},
            {"tool": "list_files"},
            {"action": "write"},
            {"resource": self.scope.with_name("docs-other") / "notes.md"},
            {"resource": None},
        ):
            with self.subTest(different_scope=different_scope):
                intent = self.intent | different_scope
                self.assertEqual(policy.decide(**intent, grants=(grant,)), "blocked")

    def test_overlapping_deny_wins_in_either_order(self):
        allow = PermissionRule("allow", resource=self.scope)
        deny = PermissionRule("deny", resource=self.scope / "chapter")
        policy = PermissionPolicy()
        for grants in ((allow, deny), (deny, allow)):
            with self.subTest(grants=grants):
                self.assertEqual(policy.decide(**self.intent, grants=iter(grants)), "blocked")
                other_file = self.intent | {"resource": self.scope / "notes.md"}
                self.assertEqual(policy.decide(**other_file, grants=grants), "allowed")

    def test_repeated_legacy_rules_and_grants_combine(self):
        settings = (("read_file", "deny"), ("read_file", "allow"))
        allow = PermissionRule("allow", actor="agent")
        policy = PermissionPolicy(iter(settings))
        self.assertEqual(policy.decide(**self.intent, grants=(allow,)), "blocked")
        self.assertEqual(PermissionPolicy({"read_file": "allow"}).decide(**self.intent), "allowed")

    def test_ask_tightens_automatic_action_when_explicitly_allowed(self):
        policy = PermissionPolicy({"read_file": "ask"})
        allow = PermissionRule("allow", actor="agent")
        self.assertEqual(policy.decide(**self.intent), "blocked")
        self.assertEqual(policy.decide(**self.intent, grants=(allow,)), "escalate")
        never = self.intent | {"classification": "never"}
        self.assertEqual(policy.decide(**never, grants=(allow,)), "blocked")
