import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import httpx

from liancode.agent import Agent, ModelConnection
from liancode.collaboration import Teams, Worktrees
from liancode.memory import SessionContext, project_context
from liancode.memory.context import context_measurement, supervised_context
from liancode.orchestration import Planning
from liancode.storage import Store
from liancode.tools import Tools, WorkspaceReview, schema


class RuntimeV2Test(unittest.IsolatedAsyncioTestCase):
    def test_context_breakdown_counts_memory_summary_and_tool_data(self):
        memory = "数据库使用 PostgreSQL"
        rules = supervised_context("项目规则", "", memory, [], [])
        messages = [
            {"role": "system", "content": rules + "\n\n本任务以前的会话摘要\n此前已配置数据库"},
            {"role": "user", "content": "检查数据库"},
            {"role": "assistant", "content": "我来检查", "tool_calls": [{"id": "db", "function": {"name": "inspect"}}]},
            {"role": "tool", "tool_call_id": "db", "content": "数据库运行正常"},
        ]
        report = context_measurement(messages, [{"name": "inspect"}], rules, memory, 1000, 75)
        parts = report["breakdown"]
        self.assertEqual(report["compact_percent"], 75)
        self.assertTrue(all(row["tokens"] > 0 for row in parts.values()))
        self.assertEqual(report["input_tokens"], 1000 - parts["remaining"]["tokens"])
        self.assertAlmostEqual(sum(row["percent"] for row in parts.values()), 100)
        self.assertGreater(parts["tool_outputs"]["tokens"], parts["memory"]["tokens"])
        overflow = context_measurement(messages, [], rules, memory, 20, 75)["breakdown"]
        self.assertEqual(overflow["remaining"], {"tokens": 0, "percent": 0})
        self.assertAlmostEqual(sum(row["percent"] for row in overflow.values()), 100)

    async def test_compaction_checkpoints_fixed_state_before_a_failed_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            db = project / "db"
            store = Store(db)
            task = store.new_task(str(project), "长会话")
            planning = Planning(store, project, task)
            node = planning.create("保留固定任务", acceptance_criteria=["检查审批状态"])["id"]
            team = Teams(store, task, planning)
            team.spawn("reviewer", "reviewer")
            claim = team.claim_ready("reviewer")
            binding = Worktrees(store, task, project).bind(
                node, "worker", owner="reviewer", lease_version=claim["lease_version"],
                base_commit="abc123", branch="worker",
            )
            planning.start_claim(node, binding["path"], "reviewer")
            decision = team.request("reviewer", "lead", "plan", "等待确认计划")
            mirror = project / ".harness" / "checkpoints" / f"{task}.json"
            for index in range(12):
                store.add_messages(task, [{"role": "user", "content": f"第 {index} 轮 " + "旧内容 " * 40},
                                          {"role": "assistant", "content": "旧回复 " * 40}])
            checked = []
            seen = []

            def respond(request):
                messages = json.loads(request.content)["messages"]
                if "会话压缩" in messages[0]["content"]:
                    reopened = Store(db)
                    checked.append((reopened.harness_checkpoint(task), reopened.checkpoint(task),
                                    mirror.read_text(encoding="utf-8") if mirror.exists() else "null",
                                    messages[1]["content"]))
                    return httpx.Response(400, json={"error": {"message": "摘要请求失败"}})
                seen.append(messages)
                return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"继续"}}]}\n\ndata: [DONE]\n\n')

            config = ModelConnection("a", "https://test.invalid/v1", "model", context_tokens=2000)
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                result = await Agent(store, client).run(task, project, config, "", "继续原任务", lambda *_: None)

            (snapshot, summary, mirror_content, source), = checked
            self.assertIsNotNone(snapshot)
            self.assertEqual(snapshot, json.loads(mirror_content))
            self.assertIsNone(summary)
            self.assertEqual(snapshot["dag"], [{
                "id": node, "title": "保留固定任务", "dependencies": [],
                "acceptance_criteria": ["检查审批状态"], "assigned_worktree": binding["path"],
                "status": "in_progress",
            }])
            self.assertEqual(snapshot["decisions"], [decision])
            self.assertEqual(snapshot["worktree"], {node: binding})
            self.assertEqual(snapshot["lease"][node]["version"], claim["lease_version"])
            self.assertEqual(snapshot["lease"][node]["expires_at"], claim["expires_at"])
            self.assertNotIn("保留固定任务", source)
            self.assertNotIn("等待确认计划", source)
            self.assertEqual(result, "已完成")
            self.assertIsNone(store.checkpoint(task))
            self.assertEqual(store.harness_checkpoint(task)["commit_seq"], 1)
            self.assertIn("保留固定任务", seen[0][0]["content"])
            self.assertIn("等待确认计划", seen[0][0]["content"])
            self.assertEqual(seen[0][-1], {"role": "user", "content": "继续原任务"})
            self.assertEqual(len(store.messages(task)), 26)

    async def test_compaction_skips_summary_when_checkpoint_mirror_cannot_be_written(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "db")
            task = store.new_task(str(project), "长会话")
            mirror = project / ".harness" / "checkpoints" / f"{task}.json"
            mirror.mkdir(parents=True)
            store.add_messages(task, [{"role": "user", "content": "旧消息 " * 600},
                                      {"role": "assistant", "content": "旧回复 " * 600}])
            seen = []

            def respond(request):
                seen.append(request)
                return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"继续"}}]}\n\ndata: [DONE]\n\n')

            config = ModelConnection("a", "https://test.invalid/v1", "model", context_tokens=2000)
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                result = await Agent(store, client).run(task, project, config, "", "继续原任务", lambda *_: None)

            self.assertEqual(result, "失败")
            self.assertFalse(seen)
            self.assertIsNone(store.checkpoint(task))
            self.assertEqual(store.harness_checkpoint(task)["commit_seq"], 1)

    async def test_empty_forced_compaction_does_not_write_a_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "db")
            task = store.new_task(str(project), "新会话")
            config = ModelConnection("a", "https://test.invalid/v1", "model")
            seen = []
            async with httpx.AsyncClient(transport=httpx.MockTransport(seen.append)) as client:
                result = await Agent(store, client).run(task, project, config, "", "/compact", lambda *_: None)

            self.assertEqual(result, "已完成")
            self.assertFalse(seen)
            self.assertIsNone(store.harness_checkpoint(task))
            self.assertEqual(store.events(task, "compact_result")[-1]["data"]["outcome"], "empty")
            report = store.events(task, "context_window")[-1]["data"]
            self.assertEqual(report["purpose"], "compaction")
            self.assertEqual(report["compact_percent"], 80)
            self.assertEqual(sum(row["tokens"] for row in report["breakdown"].values()), config.context_tokens)

    async def test_manual_compaction_reports_failure_and_success(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "db")
            task = store.new_task(str(project), "手动压缩")
            store.add_messages(task, [{"role": "user", "content": "保留需求"}, {"role": "assistant", "content": "已有决定"}])
            config = ModelConnection("a", "https://test.invalid/v1", "model")
            responses = iter([httpx.Response(401), httpx.Response(200, text=
                'data: {"choices":[{"delta":{"content":"已整理历史"}}]}\n\ndata: [DONE]\n\n')])
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: next(responses))) as client:
                await Agent(store, client).run(task, project, config, "", "/compact", lambda *_: None)
                self.assertIsNone(store.checkpoint(task))
                self.assertIn("失败", store.messages(task)[-1]["content"])
                await Agent(store, client).run(task, project, config, "", "/compact", lambda *_: None)
                self.assertIsNotNone(store.checkpoint(task))
            self.assertEqual([row["data"]["outcome"] for row in store.events(task, "compact_result")],
                             ["failed", "saved"])
            self.assertGreater(store.events(task, "compact_result")[-1]["data"]["saved_tokens"], 0)

    async def test_supervised_context_stays_ordered_and_refreshes_after_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "db")
            task = store.new_task(str(project), "测试固定上下文")
            (project / "AGENTS.md").write_text("PROJECT_INSTRUCTIONS", encoding="utf-8")
            skill = project / ".harness" / "skills" / "inspect" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("---\nname: inspect\ndescription: INDEX_ENTRY\n---\nSKILL_BODY", encoding="utf-8")
            store.save_memory(str(project), None, "schema", "RETRIEVED_MEMORY", True, True)
            planning = Planning(store, project, task)
            prerequisite = planning.create("SCHEMA_PREREQUISITE", acceptance_criteria=["VERIFY_SCHEMA"])["id"]
            successor = planning.create("SCHEMA_SUCCESSOR")["id"]
            planning.update(successor, [prerequisite])
            planning.claim(prerequisite)
            team = Teams(store, task, planning)
            team.spawn("reviewer", "reviewer")
            decision = team.request("reviewer", "lead", "plan", "UNRESOLVED_TEAM_DECISION")["id"]

            for index in range(20):
                store.add_messages(task, [{"role": "user", "content": f"OLD_DIALOGUE_{index} " + "history " * 100},
                                          {"role": "assistant", "content": "history response " * 100}])

            seen = []
            compaction_inputs = []

            def respond(request):
                messages = json.loads(request.content)["messages"]
                if "会话压缩" in messages[0]["content"]:
                    compaction_inputs.append(messages[1]["content"])
                    delta = {"content": "HISTORICAL_SUMMARY"}
                elif any(message["content"] == prompt for message in messages if message["role"] == "user"):
                    seen.append(messages)
                    calls = [
                        ("task_complete", {"task_id": prerequisite}),
                        ("team_plan_respond", {"key": decision, "accept": False}),
                    ]
                    delta = {"tool_calls": [
                        {"index": index, "id": f"tool_{index}", "function": {
                            "name": name, "arguments": json.dumps(arguments),
                        }} for index, (name, arguments) in enumerate(calls)
                    ]} if len(seen) == 1 else {"content": "完成"}
                else:
                    delta = {"content": "完成审核"}
                return httpx.Response(200, text="data: " + json.dumps({
                    "choices": [{"delta": delta}],
                }) + "\n\ndata: [DONE]\n\n")

            async def approve(_):
                return True

            config = ModelConnection("a", "https://test.invalid/v1", "model", context_tokens=14_500)
            prompt = "检查 schema"
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                agent = Agent(store, client)
                self.assertEqual(await agent.run(task, project, config, "", prompt, lambda *_: None,
                                                 approve=approve), "已完成")

            self.assertGreaterEqual(len(seen), 2)
            first, second = seen[:2]
            first_system, second_system = first[0]["content"], second[0]["content"]
            labels = ["PROJECT_INSTRUCTIONS", "INDEX_ENTRY", "RETRIEVED_MEMORY", "SCHEMA_PREREQUISITE",
                      "UNRESOLVED_TEAM_DECISION", "HISTORICAL_SUMMARY"]
            positions = [first_system.find(label) for label in labels]
            self.assertTrue(all(position >= 0 for position in positions), first_system)
            self.assertEqual(positions, sorted(positions))
            self.assertNotIn("SKILL_BODY", first_system)
            first_dag = {node["id"]: node for node in json.loads(first_system.split("当前 DAG\n")[1].splitlines()[0])}
            second_dag = {node["id"]: node for node in json.loads(second_system.split("当前 DAG\n")[1].splitlines()[0])}
            self.assertEqual(first_dag[prerequisite]["status"], "in_progress")
            self.assertEqual(first_dag[successor]["status"], "pending")
            self.assertEqual(second_dag[prerequisite]["status"], "done")
            self.assertEqual(second_dag[prerequisite]["acceptance_criteria"], ["VERIFY_SCHEMA"])
            self.assertEqual(second_dag[successor]["status"], "ready")
            self.assertEqual(second_dag[successor]["dependencies"], [prerequisite])
            self.assertNotIn("UNRESOLVED_TEAM_DECISION", second_system)
            self.assertTrue(compaction_inputs)
            self.assertNotIn("UNRESOLVED_TEAM_DECISION", "\n".join(compaction_inputs))
            self.assertNotIn("SCHEMA_PREREQUISITE", "\n".join(compaction_inputs))
            self.assertEqual(second[-4], {"role": "user", "content": prompt})
            self.assertEqual([message["role"] for message in second[-3:]], ["assistant", "tool", "tool"])

    async def test_compaction_survives_restart_and_retains_raw_messages(self):
        seen = []

        def respond(request):
            messages = json.loads(request.content)["messages"]
            seen.append(messages)
            answer = "决定使用 PostgreSQL" if "会话压缩" in messages[0]["content"] else "继续实施"
            return httpx.Response(200, text="data: " + json.dumps({
                "choices": [{"delta": {"content": answer}}]
            }) + "\n\ndata: [DONE]\n\n")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "store.sqlite"
            project = str(Path(directory).resolve())
            store = Store(path)
            task = store.new_task(project, "长会话")
            for index in range(16):
                store.add_messages(task, [{"role": "user", "content": f"第 {index} 轮 " + "工程决定 " * 24},
                                          {"role": "assistant", "content": "数据库 PostgreSQL " * 24}])
            config = ModelConnection("a", "https://test.invalid/v1", "model", context_tokens=2400)
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                await Agent(store, client).run(task, project, config, "", "开始执行", lambda *_: None)
                reopened = Store(path)
                self.assertIsNotNone(reopened.checkpoint(task))
                await Agent(reopened, client).run(task, project, config, "", "继续执行", lambda *_: None)
            self.assertIn("决定使用 PostgreSQL", seen[-1][0]["content"])
            self.assertEqual(len(reopened.messages(task)), 36)
            self.assertTrue(any(row["data"].get("purpose") == "compaction" for row in store.events(task, "usage")))

    async def test_migrates_legacy_notes_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.sqlite"
            connection = sqlite3.connect(path)
            with connection:
                connection.execute("CREATE TABLE settings(category TEXT,name TEXT,body TEXT,PRIMARY KEY(category,name))")
                connection.execute("INSERT INTO settings VALUES(?,?,?)",
                                   ("memory:p", "1", json.dumps({"text": "使用单测", "enabled": True})))
            connection.close()
            Store(path)
            rows = Store(path).search_memory("p", "单测")
            self.assertEqual([(row["title"], row["source"]) for row in rows], [("使用单测", "旧版记忆")])

    async def test_compaction_in_active_turn_keeps_original_goal(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "store.sqlite")
            task = store.new_task(directory, "长工具链")
            user = {"role": "user", "content": "迁移用户表并保留历史 ID"}
            key = store.add_message(task, user)
            for index in range(8):
                call_id = str(index)
                store.add_messages(task, [
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": call_id, "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
                    ]},
                    {"role": "tool", "tool_call_id": call_id, "content": "source output " * 120},
                ])
            session = SessionContext(store, task, key, user)

            async def summarize(_previous, records):
                self.assertTrue(any(row["content"] == user["content"] for row in records))
                return user["content"]

            await session.prepare("规则", [], 1800, summarize, lambda *_: None)
            self.assertGreater(store.checkpoint(task)[0], key)

    async def test_compaction_advances_past_large_tool_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "store.sqlite")
            task = store.new_task(directory, "大工具批次")
            user = {"role": "user", "content": "执行重构"}
            key = store.add_message(task, user)
            calls = [{"id": str(index), "type": "function", "function": {
                "name": "read_file", "arguments": "{}",
            }} for index in range(35)]
            store.add_messages(task, [{"role": "assistant", "content": "", "tool_calls": calls},
                                      *[{"role": "tool", "tool_call_id": call["id"], "content": "大量输出" * 700}
                                        for call in calls]])
            end = store.message_records(task)[-1][0]
            store.add_message(task, {"role": "assistant", "content": "继续重构"})
            session = SessionContext(store, task, key, user)

            async def summarize(_previous, records):
                self.assertTrue(any("read_file" in record["content"] for record in records))
                return "已读取重构涉及的文件"

            await session.prepare("规则", [], 32768, summarize, lambda *_: None)
            self.assertGreaterEqual(store.checkpoint(task)[0], end)

    async def test_memory_search_ranks_and_isolates_projects(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "db")
            relevant = store.save_memory("p", None, "数据库迁移", "运行 Alembic 管理数据库迁移", True, False)
            store.save_memory("p", None, "界面", "使用浅色主题", True, False)
            store.save_memory("p", None, "旧版本", "数据库迁移命令", False, False)
            store.save_memory("q", None, "数据库迁移", "另一个项目", True, False)
            self.assertEqual([row["id"] for row in store.search_memory("p", "如何执行数据库迁移")], [relevant])

    async def test_approved_project_memory_survives_restart_and_is_isolated(self):
        async def approve(_):
            return True

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            (project / "AGENTS.md").write_text("项目构建约定", encoding="utf-8")
            store = Store(root / "db")
            store.save_memory(str(project), None, "旧约定", "老记录继续可用", True, True)
            tools = Tools(project, approve, lambda *_: None, store)
            result = await tools.invoke("suggest_memory", {
                "kind": "decision", "title": "数据库迁移", "text": "发布前运行 Alembic",
            })
            self.assertIn("已保存项目记忆", result)
            path, = (project / ".harness" / "memory").glob("*.json")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {
                "kind": "decision", "title": "数据库迁移", "body": "发布前运行 Alembic",
            })

            reopened = Store(root / "db")
            rules, _ = project_context(reopened, project, "如何做数据库迁移", 32000)
            self.assertTrue(rules.startswith("项目 AGENTS.md\n项目构建约定"))
            self.assertIn("老记录继续可用", rules)
            self.assertIn("发布前运行 Alembic", rules)
            unrelated, _ = project_context(reopened, project, "前端", 32000)
            self.assertNotIn("Alembic", unrelated)
            other, _ = project_context(reopened, root, "数据库迁移", 32000)
            self.assertNotIn("Alembic", other)
            self.assertIn("发布前运行 Alembic", await Tools(project, None, lambda *_: None, reopened).invoke(
                "search_memory", {"query": "Alembic"},
            ))

    async def test_project_memory_blocks_credentials_before_approval_and_requires_approval(self):
        previews = []

        async def deny(preview):
            previews.append(preview)
            return False

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            store = Store(project / "db")
            tools = Tools(project, deny, lambda *_: None, store)
            for credential in ('OPENAI_API_KEY="dev-value"', '"authorization": "Bearer value"',
                               "ghp_0123456789abcdefghijklmnopqrstuvwxyz"):
                with self.subTest(credential=credential):
                    result = await tools.invoke("suggest_memory", {"text": credential})
                    self.assertIn("凭据", result)
                    self.assertNotIn(credential, result)
            self.assertFalse(previews)
            result = await tools.invoke("suggest_memory", {"text": "在发布前检查迁移"})
            self.assertIn("拒绝", result)
            self.assertEqual(len(previews), 1)
            self.assertFalse((project / ".harness" / "memory").exists())
            self.assertFalse(store.memories(str(project)))

    async def test_precise_edit_checks_duplicate_and_has_auditable_output(self):
        events = []
        approved = []

        async def approve(preview):
            approved.append(preview)
            return True

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            path = project / "code.txt"
            path.write_text("line one\nline two\nline two\n", encoding="utf-8")
            tools = Tools(project, approve, lambda kind, event: events.append((kind, event)))
            report = await tools.invoke("edit_file", {"path": "code.txt", "old_text": "line two", "new_text": "changed"})
            self.assertIn("匹配", report)
            self.assertFalse(approved)
            await tools.invoke("edit_file", {"path": "code.txt", "old_text": "line one", "new_text": "changed"})
            self.assertIn("+changed", approved[0])
            self.assertIn("changed", path.read_text(encoding="utf-8"))
            self.assertEqual([data["status"] for kind, data in events if kind == "tool_finished"], ["failed", "completed"])

    async def test_paging_and_output_audit(self):
        events = []
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            (project / "sample.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
            workspace = WorkspaceReview(project)
            tools = Tools(project, None, lambda kind, event: events.append((kind, event)),
                          before_change=workspace.capture)
            text = await tools.invoke("read_file", {"path": "sample.txt", "start_line": 2, "max_lines": 1})
            self.assertEqual(text, "2: two\n[下一页 start_line=3]")
            self.assertFalse(workspace.targets)
            self.assertFalse(workspace.whole)

            async def render(_):
                return "test output" * 3000

            tools.add(schema("report", "Report", {}), "测试", False, render)
            preview = await tools.invoke("report", {}, call_id="provider-call")
            result = events[-1][1]
            self.assertEqual(result["call_id"], "provider-call")
            self.assertIn(result["id"], preview)
            self.assertEqual(len(result["output"]), 33000)
            self.assertLess(len(preview), len(result["output"]))

    async def test_edit_keeps_mixed_line_endings_outside_replacement(self):
        async def approve(_):
            return True

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            path = project / "mixed.txt"
            path.write_bytes(b"first\r\nsecond\r\nthird\nlast\r\n")
            tools = Tools(project, approve, lambda *_: None)
            await tools.invoke("edit_file", {"path": "mixed.txt", "old_text": "second\nthird", "new_text": "changed"})
            self.assertEqual(path.read_bytes(), b"first\r\nchanged\nlast\r\n")
