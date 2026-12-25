import json
from pathlib import Path
import tempfile
import unittest

import httpx

from liancode.agent import ModelConnection
from liancode.evals.programming import TASKS, evaluate, grade


PROGRAMS = [
    "def merge(intervals):\n"
    "    out = []\n"
    "    for a, b in sorted(intervals):\n"
    "        if out and out[-1][1] >= a: out[-1][1] = max(b, out[-1][1])\n"
    "        else: out.append([a,b])\n"
    "    return out",
    "def render(width,height,points):\n"
    "    return [''.join('#' if [x,y] in points else '.' for x in range(width)) for y in range(height)]",
    "from collections import Counter\ndef counts(items):\n"
    "    return Counter(s.strip().lower() for s in items if s.strip())",
]


class ProgrammingEvals(unittest.IsolatedAsyncioTestCase):
    async def test_graders_accept_reference_behavior_and_reject_wrong_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            for case, source in zip(TASKS, PROGRAMS, strict=True):
                (project / "solution.py").write_text(source, encoding="utf-8")
                self.assertTrue(await grade(project, case), case.id)
            (project / "solution.py").write_text(PROGRAMS[1].replace("[x,y]", "[x,0]"))
            self.assertFalse(await grade(project, TASKS[1]))

    async def test_hidden_checks_reject_wrong_behavior_in_all_tasks(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            for case in TASKS:
                (project / "solution.py").write_text(f"def {case.function}(*args): return None")
                self.assertFalse(await grade(project, case))

    async def test_end_to_end_agent_and_external_grade_are_independent(self):
        def respond(request):
            frame = json.loads(request.content)
            self.assertNotIn("sentinel-key", str(frame))
            calls = [
                ("write_file", {"path": "solution.py", "text": "def double(n): return 2*n"}),
                ("run_tests", {"path": "solution.py", "probe": {
                    "code": "from solution import double\nprint(double(3))", "expected": "6"}}),
            ]
            delta = {"content": "完成"} if frame["messages"][-1]["role"] == "tool" else {
                "tool_calls": [{"id": str(i), "index": i, "function": {"name": name, "arguments": json.dumps(args)}}
                               for i, (name, args) in enumerate(calls)]}
            body = {"choices": [{"delta": delta}], "usage": {"prompt_tokens": 100, "completion_tokens": 5}}
            return httpx.Response(200, text=f"data: {json.dumps(body)}\n\ndata: [DONE]\n\n")

        config = ModelConnection("fixture", "https://example.invalid/v1", "fixture")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            report = await evaluate(client, config, "sentinel-key", selected=[TASKS[0].id])
        result, = report["results"]
        self.assertEqual(result["status"], "fail")
        self.assertTrue(result["metrics"]["false_completion"])
        self.assertTrue(result["metrics"]["verified"])
        self.assertEqual(result["metrics"]["tool_calls"], 2)
        self.assertEqual(result["metrics"]["tokens"], 210)
        self.assertNotIn("sentinel-key", str(report))
        self.assertNotIn("def double", str(report))

    async def test_discovery_before_edit_and_self_correction_in_all_three_tasks(self):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            idx = next(i for i, c in enumerate(TASKS) if c.prompt in messages[1]["content"])
            observation, expected = [
                ("merge([[2,3],[1,2]])", "[[1, 3]]"),
                ("render(1,2,[[0,1]])", "['.', '#']"),
                ("counts(['a',' A ']).get('a')", "2"),
            ][idx]
            def check(value):
                return ("run_tests", {"path": "solution.py", "probe": {
                    "code": f"from solution import *\nprint({observation})", "expected": value}})
            actions = [("run_tests", {}), ("write_file", {"path": "solution.py", "text": PROGRAMS[idx]}),
                       check("incorrect prediction"), check(expected)]
            step = sum(m["role"] == "tool" for m in messages)
            delta = {"content": "done"}
            if step < len(actions):
                name, args = actions[step]
                delta = {"tool_calls": [{"index": 0, "id": str(step), "function": {
                    "name": name, "arguments": json.dumps(args)}}]}
            return httpx.Response(200, text='data: ' + json.dumps({"choices": [{"delta": delta}]}) + '\n\ndata: [DONE]\n\n')

        config = ModelConnection("fixture", "https://example.invalid/v1", "fixture")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            report = await evaluate(client, config, "")
        self.assertEqual(report["summary"]["passed"], 3, report)
        for row in report["results"]:
            self.assertFalse(row["metrics"]["repaired"])  # The probe changed, the program did not.
