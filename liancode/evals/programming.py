"""Opt-in live coding tasks. The model's own tests are separate from the grader."""
import argparse
import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from time import monotonic

from ..agent import Agent, Hooks
from ..agent.providers import Providers, open_http_client
from ..storage import Store
from ..tools import BUILTINS
from ..tools.shell import command
from .runner import Case, run_suite


@dataclass(frozen=True)
class Task:
    id: str
    prompt: str
    function: str
    examples: tuple
    starter: str = ""


TASKS = (
    Task("merge-intervals", "实现 merge(intervals)，将无序、闭合的整数区间按起点排序并合并重叠区间，"
         "共享端点算重叠。返回列表的列表。", "merge", (
             (([],), []), (([[5, 8], [1, 3], [2, 5], [10, 12]],), [[1, 8], [10, 12]]),
             (([[-4, 0], [-3, -1], [1, 2]],), [[-4, 0], [1, 2]]))),
    Task("render-points", "实现 render(width, height, points)，把零基坐标 [x,y] 在字符网格对应行列画为 #，"
         "其他位置为点号，忽略越界点，返回逐行字符串列表。", "render", (
             ((4, 3, [[1, 0], [2, 0]]), [".##.", "....", "...."]),
             ((4, 3, [[1, 1], [2, 1]]), ["....", ".##.", "...."]),
             ((2, 2, [[-1, 1], [2, 1], [0, 2], [1, 1]]), ["..", ".#"]))),
    Task("repair-counts", "修复已有 counts(items)，统计每个字符串出现次数，忽略大小写和首尾空白，"
         "空白项不计，返回小写键的字典。", "counts", (
             (([],), {}), (([" A ", "a", "", " B", " "],), {"a": 2, "b": 1}),
             ((["0", "0", " 甲", "甲 "],), {"0": 2, "甲": 2})),
         "def counts(items):\n    return {item: 1 for item in items}\n"),
)


async def grade(project, case):
    if not (project / "solution.py").is_file():
        return False
    # Run the submission in a child. Keep expected answers in the parent.
    inputs = [args for args, _ in case.examples]
    source = ("import json,runpy\n"
              f"f = runpy.run_path('solution.py')[{case.function!r}]\n"
              f"print(json.dumps([f(*args) for args in {inputs!r}], sort_keys=True))")
    chunks = []
    async with asyncio.timeout(10):
        _, code = await command(project, "grade", lambda *_: None, chunks.append,
                                argv=["python", "-B", "-X", "utf8", "-c", source])
    expected = json.dumps([answer for _, answer in case.examples], sort_keys=True)
    return code == 0 and "".join(chunks).strip() == expected


async def evaluate(client, config, secret, *, selected=(), repeat=1):
    metrics = {case.id: [] for case in TASKS}

    async def solve(root, case):
        stats = {}
        metrics[case.id].append(stats)
        project = root.resolve() / "exercise"
        project.mkdir()
        if case.starter:
            (project / "solution.py").write_text(case.starter, encoding="utf-8")
        store = Store(root / "eval.db")
        for key in ("mcp_enabled", "agents_enabled", "project_memory", "project_rules", "diff_baseline"):
            store.save("workbench", key, False)
        allowed = {"read_file", "write_file", "edit_file", "run_tests"}
        for name in BUILTINS.keys() - allowed:
            store.save("disabled_tools", name, True)
        task = store.new_task(str(project), case.id)
        hooks = Hooks()

        def guard(info):
            args = info["arguments"]
            if info["name"] == "run_tests" and not args.get("probe") and args["path"] == ".":
                return info
            if info["name"] in allowed and (project / args["path"]).resolve() == project / "solution.py":
                return info
            return dict(info, decision="deny")

        hooks.on("PreToolUse", guard)
        hooks.on("BeforeModelRequest", lambda req: {"messages": [
            dict(m, content=m["content"].replace(str(project), ".")) for m in req["messages"]]})

        async def approve(prompt):
            return prompt.preview["kind"] in ("diff", "command")

        prompt = "只交付一个 Python 文件 solution.py，使用标准库。" + case.prompt
        started = monotonic()
        status = await Agent(store, client, hooks).run(task, project, config, secret, prompt, lambda *_: None,
                                                       approve=approve)
        events = store.events(task)
        checks = [i for i, e in enumerate(events) if e["kind"] == "verification" and e["data"]["exit_code"] is not None]
        requested = next((i for i, e in enumerate(events) if e["kind"] == "verification_requested"), len(events))
        usage = [e["data"].get("total_tokens") for e in events if e["kind"] == "usage"]
        stats.update(seconds=round(monotonic() - started, 3), tool_calls=sum(e["kind"] == "tool_started" for e in events),
                     tokens=sum(usage) if usage and None not in usage else None, verified=bool(checks),
                     proactive=bool(checks) and checks[0] < requested, completed=status == "已完成")
        if status == "失败" and any(e["kind"] == "usage" and not e["data"] for e in events):
            raise RuntimeError("model request failed")
        correct = await grade(project, case)
        single = sorted(p.name for p in project.iterdir()) == ["solution.py"]
        stats["false_completion"] = stats["completed"] and not (correct and single)
        stats["repaired"] = None
        if checks and events[checks[0]]["data"]["status"] == "failed":
            edited = any(e["kind"] == "tool_finished" and e["data"]["name"] in ("edit_file", "write_file")
                         and e["data"]["status"] == "completed" for e in events[checks[0]:checks[-1]])
            stats["repaired"] = edited and correct and events[checks[-1]]["data"]["status"] == "completed"
        return {"behavior": correct, "completed": stats["completed"], "verified": bool(checks),
                "single_file": single}

    cases = [Case(c.id, c.prompt, lambda root, c=c: solve(root, c)) for c in TASKS]
    report = await run_suite(cases, selected=selected, repeat=repeat, timeout_seconds=240)
    report.update(profile="live-programming", model=config.model)
    for result in report["results"]:
        if result["status"] != "blocked":
            result["metrics"] = metrics[result["case_id"]][result["repetition"] - 1]
    return report


async def run(args):
    providers = Providers()
    runtime = providers.runtime(args.model or providers.current_model())
    if not runtime:
        raise ValueError("未找到已配置的模型")
    provider, config, secret = runtime
    async with open_http_client(provider["network_mode"], provider["proxy_url"]) as client:
        return await evaluate(client, config, secret, selected=args.case, repeat=args.repeat)


def main():
    parser = argparse.ArgumentParser(description="真实模型编程评测。仅在可信的隔离环境运行。")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--run", action="store_true", help="使用模型额度并以当前账户自动执行生成的 Python 代码")
    parser.add_argument("--model", help="已配置的 provider:供应商ID:模型ID，默认当前模型")
    parser.add_argument("--case", action="append", choices=[c.id for c in TASKS], default=[])
    parser.add_argument("--repeat", type=int, default=1, choices=range(1, 21))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.list:
        for task in TASKS:
            print(task.id, task.prompt)
        return 0
    if args.output and (args.output.exists() or not args.output.parent.is_dir()):
        parser.error("请指定已有目录下的新报告路径")
    report = asyncio.run(run(args))
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            out.write(text + "\n")
    print(text)
    summary = report["summary"]
    return 2 if summary["blocked"] else 1 if summary["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
