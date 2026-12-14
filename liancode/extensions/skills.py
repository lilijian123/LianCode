import json
from dataclasses import dataclass

from yaml import YAMLError, safe_load

from ..tools import schema


SUPERPOWERS_VERSION = "7.0.1"
SUPERPOWERS_SKILLS = (
    "brainstorming", "dispatching-parallel-agents", "executing-plans", "finishing-a-development-branch",
    "receiving-code-review", "requesting-code-review", "subagent-driven-development", "systematic-debugging",
    "test-driven-development", "using-git-worktrees", "using-superpowers", "verification-before-completion",
    "writing-plans", "writing-skills",
)
ACTIVATION_FIELDS = {"triggers", "requires_tools"}
HEADER_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"} | ACTIVATION_FIELDS


@dataclass(frozen=True)
class SkillMetadata:
    name: str
    description: str
    source: str
    version: str | None = None
    triggers: tuple[str, ...] = ()
    requires_tools: tuple[str, ...] = ()


def _header(path):
    with path.open(encoding="utf-8-sig") as file:
        if file.readline() != "---\n":
            raise ValueError("缺少 YAML 头部")
        lines = []
        for line in file:
            if line.rstrip("\n") == "---":
                return safe_load("".join(lines))
            lines.append(line)
    raise ValueError("YAML 头部缺少结束分隔线")


def _string_list(fields, key):
    values = fields.get(key, [])
    if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError(f"{key} 必须是非空字符串的列表")
    return tuple(value.strip() for value in values)


class Skills:
    def __init__(self, store, project, *, tool_names=None, deferred_tool=None):
        self.deferred_tool = deferred_tool
        self.skills = {}
        self.metadata: dict[str, SkillMetadata] = {}
        self.diagnostics: list[str] = []
        self.tool_names = None if tool_names is None else frozenset(tool_names)
        project = project.resolve()
        self._load_superpowers(project)
        for source in (".liancode/skills", ".harness/skills"):
            for path in sorted((project / source).glob("*/SKILL.md")):
                self._index_file(path, project, source)
        for name, item in store.settings("skills").items():
            if item["enabled"]:
                self.skills[name] = (item["description"], item["body"])
                self.metadata[name] = SkillMetadata(name, item["description"], "database")

    def _load_superpowers(self, project):
        manifest = project / ".harness" / "skills.json"
        if not manifest.is_file():
            return
        try:
            config = json.loads(manifest.read_text(encoding="utf-8-sig"))
            if not isinstance(config, dict) or not isinstance(config.get("superpowers"), dict):
                raise ValueError("缺少 superpowers 配置")
            config = config["superpowers"]
            if config.get("version") != SUPERPOWERS_VERSION:
                raise ValueError(f"Superpowers 版本必须为 {SUPERPOWERS_VERSION}")
            if not isinstance(config.get("path"), str) or not config["path"].strip():
                raise ValueError("缺少 Superpowers 技能目录 path")
            base = (project / config["path"]).resolve()
            if not base.is_dir():
                raise ValueError(f"Superpowers 技能目录不存在 · {base}")
            overrides = config.get("skills", {})
            if not isinstance(overrides, dict):
                raise ValueError("Superpowers skills 必须是名称到技能元数据的映射")
            if unknown := overrides.keys() - set(SUPERPOWERS_SKILLS):
                raise ValueError(f"未知的 Superpowers 技能 · {', '.join(sorted(unknown))}")
        except (OSError, ValueError) as error:
            self.diagnostics.append(f"{manifest} · {error}")
            return

        for name in SUPERPOWERS_SKILLS:
            path = base / name / "SKILL.md"
            if path.is_file():
                self._index_file(path, base, "superpowers", SUPERPOWERS_VERSION, overrides.get(name, {}))

    def _index_file(self, path, root, source, version=None, overrides=None):
        try:
            if not path.resolve().is_relative_to(root):
                raise ValueError("技能文件位于配置目录外")
            fields = _header(path)
            if not isinstance(fields, dict):
                raise ValueError("YAML 头部必须是映射")
            if unknown := fields.keys() - HEADER_FIELDS:
                raise ValueError(f"未知的 YAML 字段 · {', '.join(sorted(map(str, unknown)))}")
            name = fields.get("name", path.parent.name)
            description = fields.get("description")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("name 必须是非空字符串")
            if not isinstance(description, str) or not description.strip():
                raise ValueError("description 必须是非空字符串")
            name, description = name.strip(), description.strip()
            if version is not None:
                if name != path.parent.name:
                    raise ValueError("Superpowers 技能名称必须与目录名一致")
                if not isinstance(overrides, dict) or overrides.keys() - ACTIVATION_FIELDS:
                    raise ValueError("Superpowers 技能清单仅支持 triggers 和 requires_tools")
                fields = fields | overrides
            triggers = _string_list(fields, "triggers")
            requires_tools = _string_list(fields, "requires_tools")
            if self.tool_names is not None and (unknown_tools := set(requires_tools) - self.tool_names):
                if self.deferred_tool:
                    unknown_tools = {name for name in unknown_tools if not self.deferred_tool(name)}
                if unknown_tools:
                    raise ValueError(f"未知工具 · {', '.join(sorted(unknown_tools))}")
        except (OSError, ValueError, YAMLError) as error:
            self.diagnostics.append(f"{path} · {error}")
            return

        self.skills[name] = (description, path)
        self.metadata[name] = SkillMetadata(name, description, source, version, triggers, requires_tools)

    def listing(self):
        return "\n".join(f"- {name} — {description}" for name, (description, _) in self.skills.items())

    def match(self, prompt: str, allowed_tools) -> tuple[SkillMetadata, frozenset[str]] | None:
        prompt = prompt.casefold()
        allowed = frozenset(allowed_tools)
        matches = []
        for skill in self.metadata.values():
            if not allowed.issuperset(skill.requires_tools):
                continue
            for trigger in skill.triggers:
                trigger = trigger.casefold()
                if trigger in prompt:
                    matches.append((-len(trigger), skill.name))
        if matches:
            skill = self.metadata[min(matches)[1]]
            return skill, allowed.intersection(skill.requires_tools)
        return None

    async def load(self, arguments):
        name = arguments["name"]
        if name not in self.skills:
            raise ValueError(f"Skill 不可用 · {name}")
        _, body = self.skills[name]
        if isinstance(body, str):
            return body
        with body.open(encoding="utf-8-sig") as source:
            return source.read(60_000)

    def register(self, registry):
        if self.skills:
            registry.add(schema("load_skill", "按名称加载 Skill 正文", {"name": "Skill 名称"}),
                         "Skill", False, self.load)
