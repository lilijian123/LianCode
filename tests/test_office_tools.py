"""Exercise office artifacts via actual tool and permission boundaries, without Office installed."""

import asyncio
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

from docx import Document
from pptx import Presentation

from liancode.agent import Agent, ModelConnection
from liancode.agent.desktop_tools import desktop_tools_operation
from liancode.agent.project_files import project_file_request
from liancode.memory.attachments import resolve_attachments
from liancode.storage import Store
from liancode.tools import Tools
from liancode.tools.checkpoint import rollback


REPORT = {
    "path": "输出材料/项目周报.docx", "title": "项目周报",
    "sections": [
        {"heading": "本周进展", "paragraphs": ["核对了三份原稿。", "已确认交付日期。"]},
        {"heading": "待办事项", "bullets": ["周三复核 A & B", "周四确认 <草案>"],
         "table": [["工作", "状态"], ["排版", "已完成"], ["复核", "待确认"]]},
    ],
}
SLIDES = {
    "path": "输出材料/项目简报.pptx", "title": "项目简报", "subtitle": "本周工作与下周安排",
    "slides": [
        {"title": "完成三份原稿核对", "bullets": ["三份原稿均已核对", "保留了两条修改记录"], "notes": "请核对材料来源。"},
        {"title": "下周安排", "bullets": ["周三复核 A & B", "周四确认 <草案>"]},
    ],
}


class OfficeToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve() / "会议资料"
        self.project.mkdir()
        self.store = Store(self.project.parent / "data.db")
        self.task = self.store.new_task(str(self.project), "办公任务")
        self.approve = AsyncMock(return_value=True)
        self.capture = AsyncMock()
        self.events = []
        self.tools = Tools(self.project, self.approve, lambda *event: self.events.append(event),
                           self.store, before_change=self.capture)

    async def create(self, name, data):
        return await self.tools.invoke(name, data, return_outcome=True)

    def assert_safe_package(self, path):
        with ZipFile(path) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertIn("[Content_Types].xml", bundle.namelist())
            for name in bundle.namelist():
                self.assertNotIn("vbaproject", name.lower())
                if name.endswith(".rels"):
                    self.assertNotIn(b'TargetMode="External"', bundle.read(name))

    async def test_word_native_paragraphs_headings_lists_and_table(self):
        outcome = await self.create("create_docx", REPORT)
        self.assertEqual(outcome.status, "completed", outcome.output)
        path = self.project / REPORT["path"]
        self.capture.assert_awaited_once_with(path)
        preview = self.approve.await_args.args[0].preview
        self.assertEqual(preview["target"], str(path))
        self.assertEqual(preview["kind"], "office")
        self.assertIn("复核", preview["content"])
        self.assertIn("2 节", self.approve.await_args.args[0])
        self.assertNotIn("/dev/null", str(self.approve.await_args.args[0]))
        self.assert_safe_package(path)
        doc = Document(path)
        self.assertEqual(doc.core_properties.title, REPORT["title"])
        self.assertEqual([p.text for p in doc.paragraphs if p.style.name == "Heading 1"], ["本周进展", "待办事项"])
        self.assertIn("周四确认 <草案>", [p.text for p in doc.paragraphs if p.style.name == "List Bullet"])
        self.assertEqual([[c.text for c in r.cells] for r in doc.tables[0].rows], REPORT["sections"][1]["table"])

    async def test_powerpoint_native_text_includes_cover_notes_and_body(self):
        outcome = await self.create("create_pptx", SLIDES)
        self.assertEqual(outcome.status, "completed", outcome.output)
        path = self.project / SLIDES["path"]
        self.assert_safe_package(path)
        deck = Presentation(path)
        self.assertEqual(len(deck.slides), 3)
        self.assertAlmostEqual(deck.slide_width / deck.slide_height, 16 / 9, places=4)
        self.assertEqual(deck.slides[0].shapes.title.text, SLIDES["title"])
        self.assertEqual(deck.slides[1].notes_slide.notes_text_frame.text, "请核对材料来源。")
        self.assertIn("讲者备注：请核对材料来源", self.approve.await_args.args[0].preview["content"])
        self.assertIn("3 页（含封面）", self.approve.await_args.args[0])
        self.assertNotIn("slides", str(self.approve.await_args.args[0]))
        for slide, source in zip(list(deck.slides)[1:], SLIDES["slides"], strict=True):
            self.assertEqual(slide.shapes.title.text, source["title"])
            native = [shape.text for shape in slide.shapes if shape.has_text_frame]
            for point in source["bullets"]:
                self.assertIn(point, native)
            for shape in slide.shapes:
                self.assertLessEqual(shape.left + shape.width, deck.slide_width)
                self.assertLessEqual(shape.top + shape.height, deck.slide_height)

    async def test_editable_chart_roundtrip_includes_workbook_and_preview_values(self):
        data = {"label": "借出数量（本）", "categories": ["上周", "本周"], "values": [32, 38]}
        slide = {"title": "本周多借出六本书", "bullets": ["下周复核数字。"], "chart": data}
        args = dict(SLIDES, slides=[slide])
        outcome = await self.create("create_pptx", args)
        self.assertEqual(outcome.status, "completed", outcome.output)
        path = self.project / args["path"]
        deck = Presentation(path)
        chart, = [shape.chart for shape in deck.slides[1].shapes if shape.has_chart]
        self.assertEqual(chart.series[0].name, data["label"])
        self.assertEqual(list(chart.series[0].values), data["values"])
        self.assertIn("本周：38", self.approve.await_args.args[0].preview["content"])
        self.assert_safe_package(path)
        with ZipFile(path) as package:
            embedded, = [part for part in package.namelist() if part.endswith(".xlsx")]
            with ZipFile(BytesIO(package.read(embedded))) as workbook:
                sheet = workbook.read("xl/worksheets/sheet1.xml")
                self.assertIn(b"<v>38</v>", sheet)
                self.assertNotIn(b"<f>", sheet)
        preview = project_file_request(self.project, "project_file", {"path": args["path"]})
        self.assertIn("本周：38", preview["content"])
        self.assertIn("借出数量（本）", preview["content"])

    async def test_bad_chart_inputs_fail_before_approval(self):
        chart = {"label": "数量", "categories": ["上周", "本周"], "values": [32, 38]}
        for invalid in (dict(chart, categories=["=2+2", "本周"]), dict(chart, values=[32, 38, 40]),
                        dict(chart, values=[32, float("nan")]), dict(chart, label="https://example.invalid"),
                        dict(chart, categories=["本周", "本周"])):
            slide = dict(SLIDES["slides"][0], chart=invalid)
            outcome = await self.create("create_pptx", dict(SLIDES, slides=[slide]))
            self.assertEqual(outcome.status, "failed")
        self.approve.assert_not_awaited()

    async def test_relative_paths_only_correct_extensions_no_templates_or_overwrite(self):
        for path in ("../越界.docx", r"..\越界.docx", r"C:\test.docx", r"\\server\test.docx",
                     str(self.project / "绝对.docx"), ".harness/test.docx", ".git/test.docx",
                     "错误.pptx", "test.docm", "nul.docx", "test:extra.docx", "不可见\u202e.docx"):
            with self.subTest(path=path):
                result = await self.create("create_docx", dict(REPORT, path=path))
                self.assertEqual(result.status, "failed")
        for args in (dict(REPORT, template="template.docm"), dict(REPORT, sections=[{"heading": "无内容"}]),
                     dict(REPORT, sections=[{"heading": "表格", "table": [["甲", "乙"], ["丙"]]}]),
                     dict(REPORT, title="  "), dict(REPORT, title="输入\0标题")):
            self.assertEqual((await self.create("create_docx", args)).status, "failed")
        for item in ({"title": "空白", "bullets": ["   "]}, {"title": "超限", "bullets": ["重" * 600]},
                     {"title": "模板", "bullets": ["正文"], "image_url": "https://test.invalid/image"}):
            self.assertEqual((await self.create("create_pptx", dict(SLIDES, slides=[item]))).status, "failed")
        existing = self.project / "已有.docx"
        existing.write_bytes(b"existing")
        result = await self.create("create_docx", dict(REPORT, path=existing.name))
        self.assertEqual(result.status, "failed")
        self.assertIn("已存在", result.output)
        self.assertEqual(existing.read_bytes(), b"existing")
        self.approve.assert_not_awaited()
        self.capture.assert_not_awaited()

    async def test_preview_path_scope_is_the_same_for_tools_attachments_and_desktop(self):
        for name in [".harness", ".liancode", ".git"]:
            folder = self.project / name
            folder.mkdir(exist_ok=True)
            source = folder / "内部.docx"
            doc = Document()
            doc.add_paragraph("不作为办公素材")
            doc.save(source)
            path = source.relative_to(self.project).as_posix()
            result = await self.create("read_file", {"path": path})
            self.assertEqual(result.status, "failed")
            self.assertFalse(project_file_request(self.project, "project_file", {"path": path})["ok"])
            context, _ = await resolve_attachments(self.store, self.task, self.project,
                                                   [{"kind": "file", "name": path}], 6000)
            self.assertIn("无法读取引用", context)
            self.assertNotIn("不作为办公素材", context)

    async def test_approval_decision_and_project_deny_still_apply(self):
        self.approve.return_value = False
        self.assertEqual((await self.create("create_docx", REPORT)).status, "denied")
        self.assertFalse((self.project / "输出材料").exists())
        self.store.save(f"permissions:{self.project}", "create_pptx", "deny")
        self.assertEqual((await self.create("create_pptx", SLIDES)).status, "denied")
        self.approve.assert_awaited_once()
        self.capture.assert_not_awaited()
        for mode in ("assist", "full"):
            registry = Tools(self.project, self.approve, lambda *_: None, self.store, permission_mode=mode)
            denied = await registry.invoke("create_pptx", SLIDES, return_outcome=True)
            self.assertEqual(denied.status, "denied")
        self.assertFalse((self.project / SLIDES["path"]).exists())

    async def test_revalidate_during_approval_and_exclusive_write(self):
        target = self.project / REPORT["path"]

        async def concurrent_write(_):
            target.parent.mkdir()
            target.write_bytes(b"other application")
            return True

        self.approve.side_effect = concurrent_write
        result = await self.create("create_docx", REPORT)
        self.assertEqual(result.status, "failed")
        self.assertEqual(target.read_bytes(), b"other application")
        self.assertFalse((self.project / SLIDES["path"]).exists())

    async def test_catalog_permission_and_explicit_open_never_launch_on_generation(self):
        request = {"task": self.task, "name": "create_docx", "permission": "assist"}
        self.assertTrue(desktop_tools_operation(self.store, "tool_setting", request)["ok"])
        schema = desktop_tools_operation(self.store, "tool_catalog", {"task": self.task})["tools"]
        office = {row["name"]: row for row in schema if row["name"] in ("create_docx", "create_pptx")}
        self.assertEqual(len(office), 2)
        self.assertTrue(all(tool["approval"] for tool in office.values()))
        self.assertEqual(office["create_docx"]["permission"], "assist")
        with patch("liancode.agent.project_files._open_editor") as launch:
            result = await self.create("create_docx", REPORT)
            self.assertEqual(result.status, "completed", result.output)
            self.approve.assert_not_awaited()
            preview = project_file_request(self.project, "project_file", {"path": REPORT["path"]})
            self.assertTrue(preview["ok"], preview)
            self.assertEqual(preview["office"]["format"], "docx")
            self.assertEqual(preview["office"]["size"], (self.project / REPORT["path"]).stat().st_size)
            self.assertIn("本周进展", preview["content"])
            self.assertIn("排版 | 已完成", preview["content"])
            launch.assert_not_called()
            result = project_file_request(self.project, "project_file_open", {"path": REPORT["path"], "editor": "default"})
            self.assertTrue(result["ok"])
            launch.assert_called_once_with(self.project / REPORT["path"], "default")

    async def test_created_files_can_be_read_back_and_explicitly_attached_as_text(self):
        for name, data in (("create_docx", REPORT), ("create_pptx", SLIDES)):
            self.assertEqual((await self.create(name, data)).status, "completed")
            result = await self.create("read_file", {"path": data["path"]})
            self.assertEqual(result.status, "completed", result.output)
            self.assertIn("周四确认 <草案>", result.output)
            self.assertNotIn("请核对材料来源", result.output)
            refs = [{"kind": "file", "name": data["path"]}]
            content, images = await resolve_attachments(self.store, self.task, self.project, refs, 20_000)
            self.assertIn("周四确认 <草案>", content)
            self.assertNotIn("请核对材料来源", content)
            self.assertEqual(images, [])

    async def test_preview_respects_slide_order_and_hides_layout_markers_and_private_notes(self):
        self.assertEqual((await self.create("create_pptx", SLIDES)).status, "completed")
        path = self.project / SLIDES["path"]
        deck = Presentation(path)
        ids = deck.slides._sldIdLst
        ids.insert(0, ids[-1])
        deck.slides[1]._element.set("show", "0")
        hidden = deck.slides[2].shapes.add_textbox(0, 0, 10000, 10000)
        hidden.text = "不显示的文字"
        hidden._element.nvSpPr.cNvPr.set("hidden", "1")
        table = deck.slides[2].shapes.add_table(1, 2, 0, 0, 400000, 100000).table
        table.cell(0, 0).text = "工序"
        table.cell(0, 1).text = "审核"
        deck.save(path)
        result = project_file_request(self.project, "project_file", {"path": SLIDES["path"]})
        self.assertTrue(result["ok"], result)
        text = result["content"]
        self.assertLess(text.index("下周安排"), text.index("完成三份原稿核对"))
        self.assertNotIn("项目简报", text)
        self.assertNotIn("不显示的文字", text)
        self.assertNotIn("请核对材料来源", text)
        self.assertIn("工序 | 审核", text)
        self.assertNotRegex(text, r"(?m)^0?[1-3]$")

    async def test_office_cancel_while_rendering_does_not_write_a_late_file(self):
        started = asyncio.Event()

        async def wait_for_renderer(*_):
            started.set()
            await asyncio.Event().wait()

        with patch("liancode.tools.office.asyncio.to_thread", side_effect=wait_for_renderer):
            running = asyncio.create_task(self.create("create_docx", REPORT))
            await asyncio.wait_for(started.wait(), timeout=2)
            running.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await running
        self.assertFalse((self.project / REPORT["path"]).exists())
        self.assertEqual(self.events[-1][1]["status"], "cancelled")

    async def test_preview_rejects_invalid_packages_without_launching_anything(self):
        file = self.project / "缺失正文.docx"
        with ZipFile(file, "w") as bundle:
            bundle.writestr("unused.xml", "<unused/>")
        with patch("liancode.agent.project_files._open_editor") as launch:
            self.assertFalse(project_file_request(self.project, "project_file", {"path": file.name})["ok"])
            launch.assert_not_called()
            self.assertFalse(project_file_request(self.project, "project_file_open",
                                                  {"path": "../缺失正文.docx", "editor": "default"})["ok"])
            launch.assert_not_called()

    async def test_normal_agent_request_creates_both_reviewable_files_without_shell(self):
        agent = Agent(self.store, None)
        replies = [
            ({"role": "assistant", "content": "", "tool_calls": [
                {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(data)}}
                for name, data in [("create_docx", REPORT), ("create_pptx", SLIDES)]
            ]}, {}),
            ({"role": "assistant", "content": "已完成两份材料。"}, {}),
        ]
        agent.request = AsyncMock(side_effect=replies)
        status = await agent.run(self.task, str(self.project), ModelConnection("local", "https://test.invalid/v1", "test"),
                                 "", "根据材料制作周报和演示文稿", lambda *_: None, approve=self.approve,
                                 code_checkpoint=True)
        self.assertEqual(status, "已完成")
        self.assertEqual(self.approve.await_count, 2)
        self.assertEqual([entry["data"]["name"] for entry in self.store.events(self.task, "tool_finished")],
                         ["create_docx", "create_pptx"])
        review = self.store.events(self.task, "review")[-1]["data"]
        for output in (REPORT, SLIDES):
            self.assertIn(output["path"], review)
            self.assert_safe_package(self.project / output["path"])
        run = self.store.events(self.task, "round_checkpoint")[-1]["data"]["run"]
        changes = rollback(self.store, self.project, run, apply=False)
        self.assertEqual({row["path"] for row in changes}, {REPORT["path"], SLIDES["path"]})
        path = self.project / REPORT["path"]
        original = path.read_bytes()
        path.write_bytes(b"revised elsewhere")
        with self.assertRaisesRegex(ValueError, "有变动"):
            rollback(self.store, self.project, run, apply=True)
        self.assertTrue((self.project / SLIDES["path"]).is_file())
        path.write_bytes(original)
        rollback(self.store, self.project, run, apply=True)
        self.assertFalse(path.exists())
        self.assertFalse((self.project / SLIDES["path"]).exists())
