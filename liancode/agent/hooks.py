import json
import re
from collections import defaultdict
from inspect import isawaitable
from pathlib import Path


class Hooks:
    def __init__(self):
        self.callbacks = defaultdict(list)

    def on(self, name, callback):
        self.callbacks[name].append(callback)

    def load_config(self, path: Path, run_command) -> list[str]:
        """Register supported hooks in file order and return configuration diagnostics."""
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            return [f"{path}: {error}"]
        if not isinstance(config, dict) or not isinstance(config.get("hooks"), dict):
            return [f"{path}: expected a hooks object"]
        extra = config.keys() - {"hooks"}
        if extra:
            return [f"{path}: unsupported options: {', '.join(sorted(extra))}"]

        fields = {"SessionStart": "source", "PreToolUse": "name", "PostToolUse": "name", "SessionEnd": "reason"}
        diagnostics = []
        for event, groups in config["hooks"].items():
            if event not in fields:
                diagnostics.append(f"{event}: unsupported event")
                continue
            if not isinstance(groups, list):
                diagnostics.append(f"{event}: expected a list of matcher groups")
                continue
            for index, group in enumerate(groups):
                location = f"{event}[{index}]"
                if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                    diagnostics.append(f"{location}: expected a group with a hooks list")
                    continue
                extra = group.keys() - {"matcher", "hooks"}
                if extra:
                    diagnostics.append(f"{location}: unsupported options: {', '.join(sorted(extra))}")
                    continue
                matcher = group.get("matcher", "")
                if not isinstance(matcher, str):
                    diagnostics.append(f"{location}: matcher must be a string")
                    continue
                try:
                    pattern = None if matcher.strip() in ("", "*") else re.compile(matcher)
                except re.error as error:
                    diagnostics.append(f"{location}: invalid matcher: {error}")
                    continue
                for entry_index, entry in enumerate(group["hooks"]):
                    entry_location = f"{location}.hooks[{entry_index}]"
                    if not isinstance(entry, dict):
                        diagnostics.append(f"{entry_location}: expected a hook object")
                        continue
                    if entry.get("type") != "command":
                        diagnostics.append(f"{entry_location}: unsupported hook type {entry.get('type')!r}")
                        continue
                    extra = entry.keys() - {"type", "command"}
                    if extra:
                        diagnostics.append(f"{entry_location}: unsupported options: {', '.join(sorted(extra))}")
                        continue
                    command = entry.get("command")
                    if not isinstance(command, str) or not command.strip():
                        diagnostics.append(f"{entry_location}: command must be a non-empty string")
                        continue

                    def callback(value, command=command, pattern=pattern, field=fields[event], event=event):
                        if pattern is None:
                            return run_command(command, value, event)
                        candidate = value.get(field)
                        if isinstance(candidate, str) and pattern.fullmatch(candidate):
                            return run_command(command, value, event)

                    self.on(event, callback)
        return diagnostics

    async def dispatch(self, name, value):
        for callback in self.callbacks[name]:
            result = callback(value)
            if isawaitable(result):
                result = await result
            if result is not None:
                value = result
            if name == "PreToolUse" and isinstance(value, dict) and value.get("decision") == "deny":
                break
        return value
