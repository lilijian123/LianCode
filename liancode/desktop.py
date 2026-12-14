if __name__ == "__main__":
    from .tauri_launcher import main

    raise SystemExit(main())

import asyncio
import json
import re
import threading
from contextlib import suppress
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from queue import Queue

import httpx
import keyring
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QActionGroup, QFont, QKeySequence, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QStackedWidget, QTabWidget,
    QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .agent import Agent, ModelConnection, test_connection
from .agent.capabilities import Capabilities
from .agent.model import KEYRING_SERVICE
from .collaboration import CronScheduler
from .collaboration.schedule import ScheduledRunStopped
from .extensions import discover, failure_detail, register_mcp
from .extensions.skills import Skills
from .memory.maintenance import register_memory_tools
from .memory.project import prepare_project_memory, read_project_memories
from .storage import Store
from .tools import Tools
from .tools.permissions import ApprovalChoice, ReusableApprovalPrompt
from .ui.automation import AutomationDialog
from .ui.connections import ConnectionDialog
from .ui.theme import THEMES, icon, stylesheet

def button(text, action, layout):
    widget = QPushButton(text)
    widget.clicked.connect(action)
    layout.addWidget(widget)
    return widget


class Background:
    def __init__(self):
        self.queue = Queue()
        self.loop = None
        self.running = None
        self.stop_requested = threading.Event()
        self.approval = None
        self.cancel_worker = None

    def start(self, job):
        self.stop_requested.clear()

        async def execute():
            self.loop = asyncio.get_running_loop()
            async with httpx.AsyncClient(timeout=60) as client:
                self.running = asyncio.create_task(job(client))
                if self.stop_requested.is_set():
                    self.loop.call_soon(self.running.cancel)
                try:
                    await self.running
                except asyncio.CancelledError:
                    pass
                except Exception as error:
                    self.queue.put(("error", str(error)))
                finally:
                    self.running = None
                    self.loop = None

        def worker():
            try:
                asyncio.run(execute())
            finally:
                self.queue.put(("done", None))

        threading.Thread(target=worker, daemon=True).start()

    def stop(self):
        if self.stop_requested.is_set():
            return
        self.stop_requested.set()
        loop, running = self.loop, self.running
        if loop and running:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(running.cancel)

    async def ask(self, request):
        self.approval = asyncio.get_running_loop().create_future()
        self.queue.put(("approval", request))
        try:
            return await self.approval
        finally:
            self.approval = None

    def approve(self, answer):
        def resolve():
            if self.approval and not self.approval.done():
                self.approval.set_result(answer)
        if loop := self.loop:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(resolve)

    def set_job_control(self, cancel):
        self.cancel_worker = cancel

    def cancel_job(self, key):
        loop, cancel = self.loop, self.cancel_worker
        if loop is None or cancel is None or loop.is_closed():
            return False
        request = cancel(key)
        try:
            asyncio.run_coroutine_threadsafe(request, loop)
        except RuntimeError:
            request.close()
            return False
        return True


class Desktop(QMainWindow):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.background = Background()
        self.active = False
        self.closing = False
        self.project = ""
        self.selected_task = None
        self.drafts = {}
        self.running_task = None
        self.running_project = ""
        self.live_base = []
        self.live_prompt = ""
        self.live_text = ""
        self.pending_approval = None
        self.setWindowTitle("LianCode")
        self.resize(1240, 820)
        self.setMinimumSize(770, 580)
        self.themed_icons = []
        self.create_menus()
        root = QWidget()
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        rail = QWidget(objectName="rail")
        rail.setFixedWidth(60)
        layout.addWidget(rail)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(8, 17, 8, 14)
        rail_layout.setSpacing(9)
        self.workspace_button = self.rail_action("工作台", "workspace", lambda: self.tabs.setCurrentIndex(0), rail_layout)
        self.memory_button = self.rail_action("项目记忆", "memory", self.edit_memory, rail_layout)
        self.tool_button = self.rail_action("工具目录", "tools", self.tool_catalog, rail_layout)
        self.automation_button = self.rail_action("任务与自动化", "automation", self.open_automation, rail_layout)
        self.extensions = self.rail_action("扩展配置", "extensions", self.configure_extension, rail_layout)
        rail_layout.addStretch()
        self.theme_button = self.rail_action("切换明暗主题", "theme", self.toggle_theme, rail_layout)

        split = QSplitter()
        layout.addWidget(split, 1)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(1)
        sidebar = QWidget(objectName="sidebar")
        sidebar.setMinimumWidth(172)
        sidebar.setMaximumWidth(340)
        split.addWidget(sidebar)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(17, 16, 17, 17)
        side.setSpacing(9)
        side.addWidget(QLabel("LianCode", objectName="brand"))
        self.task_button = button("新建对话", self.new_task, side)
        self.task_button.setObjectName("newConversation")
        self.task_button.setProperty("quiet", True)
        self.themed_icons.append((self.task_button, "add"))
        project_header = QHBoxLayout()
        side.addLayout(project_header)
        project_header.addWidget(QLabel("项目", objectName="sectionTitle"), 1)
        self.project_button = button("添加项目", self.open_project, project_header)
        self.project_button.setProperty("quiet", True)
        self.themed_icons.append((self.project_button, "folder"))
        self.navigation = QTreeWidget(objectName="projectTree")
        self.navigation.setHeaderHidden(True)
        self.navigation.setAnimated(False)
        self.navigation.setIndentation(15)
        self.navigation.setAccessibleName("项目与对话")
        self.navigation.setIconSize(self.workspace_button.iconSize())
        self.navigation.currentItemChanged.connect(self.select_navigation)
        self.navigation.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.navigation.customContextMenuRequested.connect(self.navigation_menu)
        side.addWidget(self.navigation, 1)

        pane = QWidget(objectName="workspace")
        split.addWidget(pane)
        split.setSizes([245, 935])
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        work = QVBoxLayout(pane)
        work.setContentsMargins(30, 18, 30, 17)
        work.setSpacing(11)
        header = QVBoxLayout()
        header.setSpacing(3)
        work.addLayout(header)
        self.project_label = QLabel("请选择本地项目")
        self.project_label.setProperty("pathLabel", True)
        self.project_label.setMinimumWidth(1)
        header.addWidget(self.project_label)
        self.task_title = QLabel("工作台", objectName="taskTitle")
        self.task_title.setMinimumWidth(1)
        header.addWidget(self.task_title)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        work.addWidget(self.tabs, 1)
        self.conversation = QStackedWidget()
        self.tabs.addTab(self.conversation, "对话")
        self.chat = QPlainTextEdit(readOnly=True, objectName="chat")
        self.chat.document().setDocumentMargin(15)
        self.conversation.addWidget(self.chat)
        welcome = QWidget()
        welcome_layout = QVBoxLayout(welcome)
        welcome_layout.setContentsMargins(20, 0, 20, 24)
        welcome_layout.addStretch(4)
        self.welcome_title = QLabel(objectName="welcomeTitle")
        self.welcome_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        welcome_layout.addWidget(self.welcome_title)
        self.welcome_text = QLabel(wordWrap=True)
        self.welcome_text.setProperty("muted", True)
        self.welcome_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        welcome_layout.addWidget(self.welcome_text)
        welcome_layout.addStretch(5)
        self.conversation.addWidget(welcome)
        self.activity = self.add_view("执行记录")
        review_tab = QWidget()
        diff_layout = QVBoxLayout(review_tab)
        self.diff_files = QComboBox()
        diff_layout.addWidget(self.diff_files)
        self.review = QPlainTextEdit()
        self.review.setReadOnly(True)
        diff_layout.addWidget(self.review)
        self.diff_files.currentIndexChanged.connect(self.pick_diff)
        self.tabs.addTab(review_tab, "文件差异")
        self.checks = self.add_view("检查结果")
        self.status = QLabel("就绪")
        self.status.setWordWrap(True)
        self.usage = QLabel()
        self.usage.setProperty("muted", True)
        self.usage.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        info = QHBoxLayout()
        work.addLayout(info)
        info.addWidget(self.status, 1)
        info.addWidget(self.usage)
        self.return_running = button("查看运行中的对话", self.open_running, info)
        self.return_running.hide()
        self.approval_panel = QWidget(objectName="approval")
        approval = QHBoxLayout(self.approval_panel)
        self.approval_text = QPlainTextEdit()
        self.approval_text.setObjectName("approvalText")
        self.approval_text.setAccessibleName("待审批操作")
        self.approval_text.setReadOnly(True)
        self.approval_text.setFixedHeight(94)
        approval.addWidget(self.approval_text, 1)
        button("批准本次", lambda: self.answer(True), approval)
        self.approve_same_file = button("本轮批准此文件的同类操作", lambda: self.answer(ApprovalChoice.REUSE), approval)
        button("拒绝", lambda: self.answer(False), approval)
        work.addWidget(self.approval_panel)
        self.approval_panel.hide()
        composer = QWidget(objectName="composer")
        work.addWidget(composer)
        compose = QVBoxLayout(composer)
        compose.setContentsMargins(12, 9, 12, 10)
        compose.setSpacing(6)
        self.prompt = QPlainTextEdit()
        self.prompt.setObjectName("prompt")
        self.prompt.setAccessibleName("对话输入")
        self.prompt.setPlaceholderText("描述你希望 LianCode 做什么")
        self.prompt.setFixedHeight(78)
        compose.addWidget(self.prompt)
        actions = QHBoxLayout()
        compose.addLayout(actions)
        self.instructions = button("可用指令", self.insert_instruction, actions)
        self.results_button = button("工具结果", self.tool_results, actions)
        actions.addStretch()
        self.connections = QComboBox()
        self.connections.setMinimumContentsLength(10)
        self.connections.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.connections.setPlaceholderText("选择模型")
        self.connections.setAccessibleName("选择模型连接")
        self.connections.currentTextChanged.connect(self.choose_connection)
        actions.addWidget(self.connections)
        self.configure_model = button("添加模型", lambda: self.edit_connection(False), actions)
        self.send = button("发送", self.submit, actions)
        self.send.setObjectName("sendButton")
        self.send.setShortcut(QKeySequence("Ctrl+Return"))
        self.send.setToolTip("发送（Ctrl+Enter）")
        self.stop = button("停止", self.background.stop, actions)
        self.themed_icons.extend([(self.send, "send"), (self.stop, "stop")])
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.drain)
        self.timer.start(35)
        self.scheduler_timer = QTimer(self)
        self.scheduler_timer.timeout.connect(self.run_due_schedule)
        self.scheduler_timer.start(15000)
        settings = store.settings("ui")
        self.set_theme(settings.get("theme", "system"), persist=False)
        QApplication.styleHints().colorSchemeChanged.connect(self.system_theme_changed)
        self.reload_connections(settings.get("connection", ""))
        previous_project = settings.get("current_project")
        if previous_project and Path(previous_project).is_dir():
            self.set_project(previous_project)
        self.load_task()

    def create_menus(self):
        file_menu = self.menuBar().addMenu("文件")
        self.open_action = file_menu.addAction("打开目录", self.open_project, QKeySequence("Ctrl+O"))
        self.recent_button = file_menu.addAction("最近项目", self.recent)
        self.new_task_action = file_menu.addAction("新建对话", self.new_task, QKeySequence("Ctrl+N"))
        file_menu.addSeparator()
        file_menu.addAction("退出", self.close, QKeySequence.StandardKey.Quit)
        view = self.menuBar().addMenu("视图")
        self.theme_actions = QActionGroup(self)
        for theme, label in {"system": "跟随系统", "light": "浅色", "dark": "深色"}.items():
            action = view.addAction(label, lambda checked=False, theme=theme: self.set_theme(theme))
            action.setCheckable(True)
            action.setData(theme)
            self.theme_actions.addAction(action)
        models = self.menuBar().addMenu("模型")
        self.add_model = models.addAction("新增连接", lambda: self.edit_connection(False))
        self.edit_model = models.addAction("编辑连接", lambda: self.edit_connection(True))
        self.test_model = models.addAction("测试连接", self.check_connection)
        execution = self.menuBar().addMenu("执行")
        self.automation_action = execution.addAction("任务与自动化", self.open_automation)
        self.catalog_action = execution.addAction("工具目录", self.tool_catalog)

    def rail_action(self, label, symbol, callback, layout):
        widget = QToolButton(objectName="railButton")
        widget.setFixedSize(42, 40)
        widget.setAccessibleName(label)
        widget.setToolTip(label)
        widget.clicked.connect(callback)
        self.themed_icons.append((widget, symbol))
        layout.addWidget(widget)
        return widget

    def set_theme(self, mode, persist=True):
        self.theme_mode = mode if mode in ("system", *THEMES) else "system"
        self.resolved_theme = self.theme_mode
        if self.theme_mode == "system":
            self.resolved_theme = "dark" if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark else "light"
        if persist:
            self.store.save("ui", "theme", self.theme_mode)
        color = THEMES[self.resolved_theme]
        self.setStyleSheet(stylesheet(self.resolved_theme))
        for widget, symbol in self.themed_icons:
            if widget is self.send:
                widget.setIcon(icon(symbol, color["on_accent"]))
            else:
                widget.setIcon(icon(symbol, color["muted"]))
        for action in self.theme_actions.actions():
            action.setChecked(action.data() == self.theme_mode)
        self.theme_button.setToolTip("切换到深色" if self.resolved_theme == "light" else "切换到浅色")
        self.refresh_navigation()

    def toggle_theme(self):
        self.set_theme("dark" if self.resolved_theme == "light" else "light")

    def system_theme_changed(self):
        if self.theme_mode == "system":
            self.set_theme("system", persist=False)

    def add_view(self, title):
        widget = QPlainTextEdit()
        widget.setReadOnly(True)
        self.tabs.addTab(widget, title)
        return widget

    def choose_connection(self, name):
        if name:
            self.store.save("ui", "connection", name)
        self.update_controls()

    def reload_connections(self, selected=""):
        self.connections.blockSignals(True)
        self.connections.clear()
        self.connections.addItems(self.store.settings("models"))
        if self.connections.count():
            index = self.connections.findText(selected)
            self.connections.setCurrentIndex(max(0, index))
        self.connections.blockSignals(False)
        self.choose_connection(self.connections.currentText())

    def edit_connection(self, existing):
        name = self.connections.currentText()
        models = self.store.settings("models")
        config = ModelConnection(**models[name]) if existing else None
        dialog = ConnectionDialog(
            self, config, runner=Background(),
            load_secret=lambda name: keyring.get_password(KEYRING_SERVICE, name),
            existing_names=models,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        config = dialog.config
        try:
            if dialog.clear_secret.isChecked():
                if keyring.get_password(KEYRING_SERVICE, config.name):
                    keyring.delete_password(KEYRING_SERVICE, config.name)
            elif secret := dialog.secret.text().strip():
                keyring.set_password(KEYRING_SERVICE, config.name, secret)
        except keyring.errors.KeyringError:
            QMessageBox.warning(self, "模型连接", "无法访问系统凭据库。请检查凭据库后重新保存。")
            return
        self.store.save("models", config.name, asdict(config))
        self.reload_connections(config.name)

    def check_connection(self):
        config = self.config()
        self.status.setText("正在测试模型连接")

        async def job(client):
            secret = keyring.get_password(KEYRING_SERVICE, config.name) or ""
            result = await test_connection(client, config, secret)
            self.background.queue.put(("connection", result))

        self.start(job)

    def config(self):
        return ModelConnection(**self.store.settings("models")[self.connections.currentText()])

    def open_project(self):
        directory = QFileDialog.getExistingDirectory(self, "选择本地项目", self.project)
        if directory:
            self.set_project(directory)

    def recent(self):
        paths = list(dict.fromkeys([*self.store.settings("ui").get("projects", []), *self.store.projects()]))
        directory, accepted = QInputDialog.getItem(self, "最近项目", "项目目录", paths, editable=False)
        if accepted and Path(directory).is_dir():
            self.set_project(directory)
        elif accepted:
            QMessageBox.warning(self, "最近项目", "项目目录已移动或删除。")

    def refresh_navigation(self):
        tree = self.navigation
        expanded = {item.data(0, Qt.ItemDataRole.UserRole)[0]: item.isExpanded()
                    for row in range(tree.topLevelItemCount()) if (item := tree.topLevelItem(row))}
        saved = self.store.settings("ui").get("projects", [])
        paths = dict.fromkeys([*saved, *self.store.projects()])
        color = THEMES[self.resolved_theme]
        tree.blockSignals(True)
        tree.clear()
        for path in paths:
            item = QTreeWidgetItem(tree, [Path(path).name or path])
            item.setIcon(0, icon("folder", color["muted"]))
            item.setData(0, Qt.ItemDataRole.UserRole, (path, None))
            item.setToolTip(0, path)
            current = item
            for row in self.store.tasks(path):
                selected = row["id"] == self.task
                running = row["id"] == self.running_task
                child = QTreeWidgetItem(item, [row["title"] + ("  •" if running else "")])
                child.setData(0, Qt.ItemDataRole.UserRole, (path, row["id"]))
                child.setIcon(0, icon("chat", color["accent"] if running else color["muted"]))
                child.setToolTip(0, row["title"])
                if selected:
                    current = child
            item.setExpanded(expanded.get(path, path == self.project) or (path == self.project and current is not item))
            if path == self.project:
                tree.setCurrentItem(current)
        tree.blockSignals(False)

    def select_navigation(self, item, _previous):
        if item is None:
            return
        directory, task = item.data(0, Qt.ItemDataRole.UserRole)
        if not Path(directory).is_dir():
            QMessageBox.warning(self, "项目不可用", "项目目录已移动或删除。")
            self.refresh_navigation()
            return
        if task is None:
            self.set_project(directory)
        else:
            self.open_conversation(directory, task)

    def navigation_menu(self, position):
        item = self.navigation.itemAt(position)
        if not item:
            return
        path, task = item.data(0, Qt.ItemDataRole.UserRole)
        if not Path(path).is_dir():
            return
        menu = QMenu(self)
        if task is None:
            menu.addAction("在此项目新建对话", lambda: self.open_conversation(path, None))
        else:
            menu.addAction("重命名对话", lambda: self.rename_conversation(task))
        menu.exec(self.navigation.viewport().mapToGlobal(position))

    def rename_conversation(self, task):
        row = self.store.task_details(task)
        if not row:
            return
        title, accepted = QInputDialog.getText(self, "重命名对话", "对话名称", text=row["title"])
        if accepted and title.strip():
            self.store.rename_task(task, title.strip())
            self.refresh_navigation()
            if self.task == task:
                self.load_task()

    def set_project(self, directory):
        path = str(Path(directory).resolve())
        rows = self.store.tasks(path)
        remembered = self.store.settings("selected_conversations")
        task = remembered.get(path, rows[0]["id"] if rows else None)
        if task is not None and not any(row["id"] == task for row in rows):
            task = rows[0]["id"] if rows else None
        self.open_conversation(path, task)

    def open_conversation(self, directory, task):
        if self.project:
            self.drafts[(self.project, self.task)] = self.prompt.toPlainText()
        self.project = str(Path(directory).resolve())
        self.selected_task = task
        previous = self.store.settings("ui").get("projects", [])
        if self.project not in previous:
            self.store.save("ui", "projects", [*previous, self.project])
        self.store.save("ui", "current_project", self.project)
        self.store.save("selected_conversations", self.project, task)
        self.prompt.setPlainText(self.drafts.get((self.project, task), ""))
        self.refresh_navigation()
        self.load_task()

    def new_task(self):
        if not self.project:
            self.open_project()
        if self.project:
            self.open_conversation(self.project, None)
            self.prompt.setFocus()

    def open_running(self):
        if self.running_task:
            self.open_conversation(self.running_project, self.running_task)

    def configure_extension(self):
        choices = {"Skill": "skills", "MCP 连接": "mcp", "子代理": "agents"}
        kind, accepted = QInputDialog.getItem(self, "扩展配置", "类型", list(choices), editable=False)
        if not accepted:
            return
        category = choices[kind]
        entries = self.store.settings(category)
        items = ["＋ 新建", *entries]
        name, accepted = QInputDialog.getItem(self, kind, "选择配置", items, editable=False)
        if not accepted:
            return
        record = entries.get(name, {})
        dialog = QDialog(self)
        dialog.setWindowTitle(kind)
        dialog.resize(550, 330)
        form = QFormLayout(dialog)
        name_field = QLineEdit(name if record else "")
        name_field.setReadOnly(bool(record))
        name_field.setPlaceholderText("字母、数字、下划线或连字符，最多 30 个字符")
        form.addRow("名称", name_field)
        enabled = QCheckBox("启用")
        enabled.setChecked(record.get("enabled", True))
        form.addRow(enabled)
        sections = {
            "skills": (("description", "用途"), ("body", "Markdown 指令正文")),
            "agents": (("role", "职责与指令"),),
            "mcp": (("endpoint", "Streamable HTTP 端点"),),
        }
        fields = {}
        for key, label in sections[category]:
            field = QPlainTextEdit(record.get(key, "")) if key in ("body", "role") else QLineEdit(record.get(key, ""))
            form.addRow(label, field)
            fields[key] = field

        selected_tools = QListWidget()
        if category == "agents":
            for entry in self.tool_entries():
                selected_tools.addItem(entry["name"])
            selected_tools.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
            for row in range(selected_tools.count()):
                item = selected_tools.item(row)
                item.setSelected(item.text() in record.get("tools", []))
            form.addRow("允许使用的工具", selected_tools)
        if category == "mcp":
            available = QPlainTextEdit()
            available.setReadOnly(True)
            available.setPlainText("\n".join(tool["name"] for tool in record.get("tools", [])) or "保存后可测试并获取工具")
            form.addRow("已发现工具", available)
        actions = QHBoxLayout()
        form.addRow(actions)

        def save_entry():
            new_name = name_field.text().strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", new_name) or (not record and new_name in entries):
                QMessageBox.warning(dialog, kind, "请输入有效且未被使用的名称。")
                return
            data = {key: (field.toPlainText() if isinstance(field, QPlainTextEdit) else field.text()).strip()
                    for key, field in fields.items()}
            if not all(data.values()):
                QMessageBox.warning(dialog, kind, "请填写配置内容。")
                return
            if category == "mcp":
                try:
                    url = httpx.URL(data["endpoint"])
                    if url.scheme not in ("http", "https") or not url.host or url.userinfo or url.fragment:
                        raise ValueError
                except (ValueError, httpx.InvalidURL):
                    QMessageBox.warning(dialog, kind, "请输入有效的 HTTP(S) 服务端地址。")
                    return
                data["tools"] = record.get("tools", []) if data["endpoint"] == record.get("endpoint") else []
            if category == "agents":
                data["tools"] = [item.text() for item in selected_tools.selectedItems()]
            data["enabled"] = enabled.isChecked()
            self.store.save(category, new_name, data)
            dialog.accept()

        button("保存", save_entry, actions)
        if category == "mcp" and record:
            def check_mcp():
                dialog.accept()
                self.status.setText(f"正在测试 MCP · {name}")

                async def job(_client):
                    try:
                        tools = await discover(record["endpoint"])
                    except Exception as error:
                        self.background.queue.put(("error", f"MCP 连接失败 · {name} · {failure_detail(error)}"))
                    else:
                        self.store.save(category, name, dict(record, tools=tools))
                        details = "、".join(tool["name"] for tool in tools) or "无工具"
                        self.background.queue.put(("connection", f"MCP 连接成功 · {name} · {details}"))

                self.start(job)
            button("测试已保存的连接", check_mcp, actions)
        if record:
            def delete_entry():
                self.store.delete(category, name)
                dialog.accept()
            button("删除", delete_entry, actions)
        button("取消", dialog.reject, actions)
        dialog.exec()

    def insert_instruction(self):
        commands = {"/goal · 设置可验证的完成条件": "/goal ",
                    "/goal status · 查看当前目标": "/goal status",
                    "/goal clear · 清除当前目标": "/goal clear",
                    "/compact · 压缩旧会话内容": "/compact"}
        if self.project:
            for name, (description, _) in Skills(self.store, Path(self.project)).skills.items():
                commands[f"/skill {name} · {description}"] = f"/skill {name}"
        for name, agent in self.store.settings("agents").items():
            if agent["enabled"]:
                commands[f"/agent {name} · {agent['role'].splitlines()[0]}"] = f"/agent {name}"
        if not commands:
            QMessageBox.information(self, "可用指令", "在扩展配置中启用 Skill 或子代理后可选用指令。")
            return
        choice, accepted = QInputDialog.getItem(self, "可用指令", "选择后可在输入区编辑", list(commands), editable=False)
        if accepted:
            prior = self.prompt.toPlainText()
            if prior.startswith(("/agent ", "/skill ", "/goal", "/compact")):
                prior = prior.partition("\n")[2]
            self.prompt.setPlainText(commands[choice] + "\n" + prior)
            self.prompt.moveCursor(QTextCursor.MoveOperation.End)
            self.prompt.setFocus()

    def tool_entries(self):
        project = Path(self.project)
        registry = Tools(project, None, lambda *_: None, self.store)
        register_mcp(registry, self.store)
        if self.task:
            Skills(self.store, project).register(registry)
            register_memory_tools(registry, self.store, project, "")
            Capabilities(Agent(self.store, None), self.task, project, None, "", registry,
                         lambda *_: None, None, recover=False).register()
        return registry.catalog()

    def open_automation(self):
        if not self.task:
            return
        project = Path(self.project)
        agent = Agent(self.store, None)
        tools = Tools(project, None, lambda *_: None, self.store)
        caps = Capabilities(agent, self.task, project, None, "", tools, lambda *_: None, None, recover=False)
        AutomationDialog(self, caps).exec()

    def tool_catalog(self):
        entries = {entry["name"]: entry for entry in self.tool_entries()}
        selected, accepted = QInputDialog.getItem(self, "工具目录", "选择工具", list(entries), editable=False)
        if not accepted:
            return
        tool = entries[selected]
        dialog = QDialog(self)
        dialog.setWindowTitle(selected)
        dialog.resize(610, 400)
        layout = QVBoxLayout(dialog)
        caption = QLabel(f"{tool['source']} · {'逐次审批' if tool['approval'] else '按项目规则'} · {tool['description']}")
        caption.setWordWrap(True)
        layout.addWidget(caption)
        disabled = self.store.settings("disabled_tools")
        enabled = QCheckBox("启用此工具")
        enabled.setChecked(selected not in disabled)
        layout.addWidget(enabled)
        category = f"permissions:{self.project}"
        remote = tool["source"].startswith("MCP/")
        ask = ("项目权限 · 允许并每次询问", "allow") if remote else ("项目权限 · 每次询问", "ask")
        permissions = QComboBox()
        for label, rule in (("项目权限 · 默认", ""), ask, ("项目权限 · 拒绝", "deny")):
            permissions.addItem(label, rule)
        permissions.setCurrentIndex(max(0, permissions.findData(self.store.settings(category).get(selected, ""))))
        permissions.setEnabled(bool(self.project))
        layout.addWidget(permissions)
        spec = QPlainTextEdit(json.dumps(tool["parameters"], ensure_ascii=False, indent=2))
        spec.setReadOnly(True)
        layout.addWidget(spec)
        arguments = QPlainTextEdit(json.dumps(
            {key: "" for key in tool["parameters"].get("required", [])}, ensure_ascii=False, indent=2))
        arguments.setPlaceholderText("输入调用参数 JSON")
        layout.addWidget(arguments)
        actions = QHBoxLayout()
        layout.addLayout(actions)

        def change_state(value):
            if value:
                self.store.delete("disabled_tools", selected)
            else:
                self.store.save("disabled_tools", selected, True)
            update_invoke()

        def change_permission():
            rule = permissions.currentData()
            if rule:
                self.store.save(category, selected, rule)
            else:
                self.store.delete(category, selected)
            update_invoke()

        def update_invoke():
            rule = permissions.currentData()
            go.setEnabled(enabled.isChecked() and bool(self.task) and bool(self.connections.currentText())
                          and (rule == "allow" if remote else rule != "deny"))

        def invoke():
            try:
                data = json.loads(arguments.toPlainText())
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                QMessageBox.warning(dialog, "调用工具", "参数必须是 JSON 对象。")
                return
            dialog.accept()
            self.run_prompt(f"直接调用工具 {selected}\n{json.dumps(data, ensure_ascii=False)}", direct=(selected, data))

        go = button("在当前任务调用", invoke, actions)
        update_invoke()
        enabled.toggled.connect(change_state)
        permissions.currentIndexChanged.connect(change_permission)
        button("关闭", dialog.accept, actions)
        dialog.exec()

    def tool_results(self):
        records = self.store.events(self.task, "tool_finished")
        if not records:
            QMessageBox.information(self, "工具结果", "当前任务还没有工具执行结果。")
            return
        options = {}
        for event in reversed(records):
            data = event["data"]
            label = f"#{event['run']} · {data['name']} · {data['status']} · {data['id']}"
            options[label] = data
        choice, accepted = QInputDialog.getItem(self, "工具结果", "执行记录", list(options), editable=False)
        if accepted:
            data = options[choice]
            dialog = QDialog(self)
            dialog.setWindowTitle(data["name"])
            dialog.resize(770, 510)
            layout = QVBoxLayout(dialog)
            layout.addWidget(QLabel(f"{data['status']} · {data['duration_ms']} ms · {data['id']}"))
            output = QPlainTextEdit(data["output"])
            output.setReadOnly(True)
            layout.addWidget(output)
            button("关闭", dialog.accept, layout)
            dialog.exec()

    def edit_memory(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("项目记忆")
        dialog.resize(650, 470)
        layout = QVBoxLayout(dialog)
        search = QLineEdit()
        search.setPlaceholderText("按关键词检索当前项目记忆")
        layout.addWidget(search)
        entries = QListWidget()
        layout.addWidget(entries)
        title = QLineEdit()
        title.setPlaceholderText("标题")
        layout.addWidget(title)
        text = QPlainTextEdit()
        text.setPlaceholderText("写入可跨任务使用的项目约定")
        layout.addWidget(text)
        enabled = QCheckBox("在 Agent 上下文中启用")
        enabled.setChecked(True)
        layout.addWidget(enabled)
        pinned = QCheckBox("固定到项目上下文")
        layout.addWidget(pinned)
        source = QLabel()
        source.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(source)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        records = []

        def refresh():
            entries.clear()
            entries.addItem("＋ 新建记忆")
            query = search.text().strip()
            rows = read_project_memories(self.store, self.project, query, listing=True)
            records[:] = rows
            entries.addItems([("★ " if row["pinned"] else "") + row["title"]
                              + ("" if row["enabled"] else "（停用）")
                              + (" · 项目文件（只读）" if row["read_only"] else " · SQLite") for row in rows])
            entries.setCurrentRow(0)

        def select(row):
            value = records[row - 1] if row > 0 else {
                "title": "", "body": "", "enabled": True, "pinned": False, "source": "手动",
            }
            title.setText(value["title"])
            text.setPlainText(value["body"])
            enabled.setChecked(bool(value["enabled"]))
            pinned.setChecked(bool(value["pinned"]))
            readonly = value.get("read_only", False)
            title.setReadOnly(readonly)
            text.setReadOnly(readonly)
            for widget in (enabled, pinned, save_button):
                widget.setEnabled(not readonly)
            delete_button.setEnabled(row > 0 and not readonly)
            source.setText("项目文件 · 只读" if readonly else f"SQLite · {value['source']}")

        def save():
            if content := text.toPlainText().strip():
                row = entries.currentRow()
                if row > 0 and records[row - 1]["read_only"]:
                    return
                key = records[row - 1]["id"] if row > 0 else None
                try:
                    note = prepare_project_memory("preference", title.text(), content)
                except ValueError as error:
                    QMessageBox.warning(dialog, "项目记忆", str(error))
                    return
                self.store.save_memory(self.project, key, note["title"], note["body"],
                                       enabled.isChecked(), pinned.isChecked())
                refresh()

        def delete():
            if entries.currentRow() > 0 and not records[entries.currentRow() - 1]["read_only"]:
                self.store.delete_memory(self.project, records[entries.currentRow() - 1]["id"])
                refresh()

        entries.currentRowChanged.connect(select)
        search.textChanged.connect(refresh)
        save_button = button("保存", save, actions)
        delete_button = button("删除", delete, actions)
        button("关闭", dialog.accept, actions)
        refresh()
        dialog.exec()

    @property
    def task(self):
        return self.selected_task

    def load_task(self):
        for view in (self.chat, self.activity, self.review, self.checks):
            view.clear()
        self.diff_files.clear()
        self.approval_panel.hide()
        task = self.store.task_details(self.task) if self.task else None
        self.project_label.setText(Path(self.project).name if self.project else "")
        self.project_label.setToolTip(self.project)
        self.project_label.setVisible(bool(self.project))
        title = task["title"] if task else ("新对话" if self.project else "工作台")
        self.task_title.setText(title if len(title) < 40 else title[:37] + "…")
        self.task_title.setToolTip(title)
        self.tabs.setCurrentIndex(0)
        self.tabs.tabBar().setVisible(task is not None)
        self.conversation.setCurrentIndex(0 if task else 1)
        self.welcome_title.setText("这个项目接下来做什么？" if self.project else "从本地项目开始")
        self.welcome_text.setText("描述一个改动、排查一个问题，或先了解代码。" if self.project
                                  else "从左侧添加一个项目，然后发送第一条消息。")
        self.status.setText("就绪" if task else "")
        if task:
            running = self.task == self.running_task
            messages = self.live_base if running else self.store.messages(self.task)
            for message in messages:
                label = {"user": "你", "assistant": "LianCode"}.get(message["role"])
                if label and message.get("content"):
                    self.append_message(label, message["content"])
            if running:
                self.append_message("你", self.live_prompt)
                self.append_message("LianCode", self.live_text)
            for event in self.store.events(self.task):
                self.show_event(event["kind"], event["data"])
            if running and self.pending_approval:
                self.show_event("approval", self.pending_approval)
        if not self.checks.toPlainText():
            self.checks.setPlainText("未运行检查")
        self.refresh_usage()
        self.update_controls()

    def refresh_usage(self):
        events = self.store.events(self.task, "usage") if self.task else []
        if not self.task:
            self.usage.clear()
            return
        if not events:
            self.usage.setText("Token 未记录 · 费用无法估算")
            return
        data = [event["data"] for event in events]
        counts = []
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            known = [row[key] for row in data if row.get(key) is not None]
            counts.append((str(sum(known)) + ("（部分）" if len(known) < len(data) else "")) if known else "未报告")
        totals = {}
        for row in data:
            if "cost" in row:
                totals[row["currency"]] = totals.get(row["currency"], Decimal(0)) + Decimal(row["cost"])
        fees = " / ".join(f"{value:.8f}".rstrip("0").rstrip(".") + f" {currency}" for currency, value in totals.items())
        if any("cost" not in row for row in data):
            fees = fees + "（部分无法估算）" if fees else "无法估算"
        self.usage.setText(f"输入 {counts[0]} · 输出 {counts[1]} · 合计 {counts[2]} Token · 估算 {fees}")

    def update_controls(self):
        config = bool(self.connections.currentText())
        for widget in (self.connections, self.add_model):
            widget.setEnabled(not self.active)
        self.return_running.setVisible(self.running_task is not None and self.task != self.running_task)
        self.return_running.setText("查看待审批对话" if self.pending_approval else "查看运行中的对话")
        self.connections.setVisible(config)
        self.configure_model.setVisible(not config)
        self.configure_model.setEnabled(not self.active)
        self.memory_button.setEnabled(bool(self.project) and not self.active)
        self.edit_model.setEnabled(config and not self.active)
        self.test_model.setEnabled(config and not self.active)
        self.send.setEnabled(bool(self.project) and config and not self.active)
        self.instructions.setEnabled(bool(self.project) and not self.active)
        self.extensions.setEnabled(not self.active)
        self.tool_button.setEnabled(not self.active)
        self.catalog_action.setEnabled(not self.active)
        self.results_button.setEnabled(bool(self.task))
        self.automation_action.setEnabled(bool(self.task))
        self.automation_button.setEnabled(bool(self.task))
        self.stop.setEnabled(self.active)

    def start(self, job):
        self.active = True
        self.update_controls()
        self.background.start(job)

    def submit(self):
        prompt = self.prompt.toPlainText().strip()
        if prompt and self.project and self.connections.currentText() and not self.active:
            self.prompt.clear()
            self.run_prompt(prompt)

    def run_prompt(self, prompt, **options):
        if self.task is None:
            title = " ".join(prompt.split())
            title = title[:30] + ("…" if len(title) > 30 else "")
            self.open_conversation(self.project, self.store.new_task(self.project, title))
        task, project, config = self.task, self.project, self.config()
        self.running_task, self.running_project = task, project
        self.live_base = self.store.messages(task)
        self.live_prompt, self.live_text = prompt, ""
        self.pending_approval = self.live_error = None
        self.refresh_navigation()
        self.tabs.setCurrentIndex(0)
        self.append_message("你", prompt)
        self.append_message("LianCode", "")

        async def job(client):
            secret = keyring.get_password(KEYRING_SERVICE, config.name) or ""
            await Agent(self.store, client).run(task, project, config, secret, prompt,
                                               lambda kind, data: self.background.queue.put((kind, data)),
                                               approve=self.background.ask, job_control=self.background.set_job_control,
                                               **options)
        self.start(job)

    def run_due_schedule(self):
        if self.active or self.closing:
            return
        connections = self.store.settings("models")
        scheduled_connections = self.store.settings("cron_connections")
        for task_id in self.store.settings("collaboration:cron"):
            task = self.store.task_details(task_id)
            saved = self.store.task_connection(task_id)
            if not task or not Path(task["project"]).is_dir():
                continue
            model_name = scheduled_connections.get(task_id) or (saved or {}).get("name")
            current = connections.get(model_name)
            if current is None:
                continue
            scheduler = CronScheduler(self.store, task_id)
            if not scheduler.has_runnable_pending():
                continue
            config = ModelConnection(**current)
            self.status.setText(f"运行计划 · {task['title']}")
            async def job(client):
                secret = keyring.get_password(KEYRING_SERVICE, config.name) or ""

                async def run(payload):
                    status = await Agent(self.store, client).run(
                        task["id"], task["project"], config, secret, "计划任务 · " + payload,
                        lambda *_: None, unattended=True,
                    )
                    if status == "已停止":
                        if self.closing:
                            raise asyncio.CancelledError()
                        raise ScheduledRunStopped()
                    if status != "已完成":
                        raise RuntimeError("计划任务执行失败，详情请查看原会话")
                    return status

                try:
                    await scheduler.tick(run, retry_failed=False)
                finally:
                    self.background.queue.put(("schedule_finished", {"task": task["id"], "title": task["title"]}))

            self.start(job)
            break

    def append_message(self, label, message):
        cursor = QTextCursor(self.chat.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        normal = QTextCharFormat()
        heading = QTextCharFormat()
        heading.setFontWeight(QFont.Weight.DemiBold)
        if not self.chat.document().isEmpty():
            cursor.insertText("\n\n", normal)
        cursor.insertText(label, heading)
        cursor.insertText("\n" + message, normal)
        self.chat.setTextCursor(cursor)

    def answer(self, value):
        self.pending_approval = None
        self.approval_panel.hide()
        self.background.approve(value)

    def show_event(self, kind, data):
        if kind == "run_started":
            self.activity.appendPlainText(f"执行 #{data['run']} · {data['connection']} · {data['model']}")
            self.diff_files.clear()
            self.checks.setPlainText("未运行检查")
        elif kind == "state":
            self.status.setText(" · ".join(filter(None, (data["status"], data["detail"]))))
            self.activity.appendPlainText(self.status.text())
            if data["status"] != "等待审批":
                self.approval_panel.hide()
        elif kind == "tool":
            self.activity.appendPlainText(f"{data['name']} · {data['summary']}")
        elif kind == "tool_started":
            self.activity.appendPlainText(f"{data['name']} · {data['source']} · 已开始")
        elif kind == "tool_permission" and data.get("approval") == "reused":
            self.activity.appendPlainText(f"{data['name']} · {data['resource']} · 使用本轮授权")
        elif kind == "tool_finished":
            excerpt = data["output"][:300].strip()
            self.activity.appendPlainText(f"{data['name']} · {data['status']} · {data['duration_ms']} ms\n{excerpt}")
        elif kind == "compaction":
            self.activity.appendPlainText(data["status"])
        elif kind == "model_retry":
            self.activity.appendPlainText(f"模型请求重试 · {data['reason']}")
        elif kind == "hook_error":
            self.activity.appendPlainText(f"扩展回调失败 · {data['hook']} · {data['name']} · {data['error']}")
        elif kind == "memory":
            self.activity.appendPlainText("载入项目记忆 · " + ", ".join(map(str, data["ids"])))
        elif kind.startswith(("workflow_", "background_", "goal_", "team_")) or kind == "memory_candidates":
            labels = {"workflow_started": "工作流开始", "workflow_progress": "工作流进度",
                      "workflow_finished": "工作流结束", "workflow_config": "工作流配置",
                      "background_result": "后台任务结果", "background_wait": "等待后台任务",
                      "goal_status": "目标状态", "memory_candidates": "长期记忆候选",
                      "team_review": "队友改动", "team_result": "队友结果"}
            summary = next((data[key] for key in ("detail", "result", "reason", "label", "error", "path")
                            if data.get(key)), "")
            self.activity.appendPlainText(f"{labels.get(kind, kind)} · {data.get('status', '')} · {str(summary)[:250]}")
        elif kind == "schedule_finished":
            if self.task == data["task"]:
                self.load_task()
                self.status.setText(f"计划运行结束 · {data['title']}")
        elif kind == "review":
            self.diff_files.clear()
            sections = re.split(r"(?m)^(?=(?:新增|删除|修改|无法读取) )", data)
            sections = [section for section in sections if section]
            for section in sections:
                self.diff_files.addItem(section.splitlines()[0], section.rstrip())
            self.pick_diff()
        elif kind == "check":
            if self.checks.toPlainText() == "未运行检查":
                self.checks.clear()
            self.checks.appendPlainText(data)
        elif kind == "text":
            self.chat.moveCursor(QTextCursor.MoveOperation.End)
            self.chat.insertPlainText(data)
            self.chat.ensureCursorVisible()
        elif kind == "approval":
            self.approval_text.setPlainText(data)
            self.approve_same_file.setVisible(isinstance(data, ReusableApprovalPrompt))
            self.approval_panel.show()
        elif kind in ("connection", "error"):
            self.status.setText(data)
        elif kind in ("approval_requested", "approval_decision"):
            self.activity.appendPlainText(str(data))

    def pick_diff(self):
        self.review.setPlainText(self.diff_files.currentData() or "")

    def drain(self):
        while not self.background.queue.empty():
            kind, data = self.background.queue.get_nowait()
            if kind == "done":
                self.active = False
                self.approval_panel.hide()
                completed = self.running_task
                self.running_task = None
                self.pending_approval = None
                if completed:
                    self.refresh_navigation()
                    if self.task == completed:
                        self.load_task()
                        if self.live_error:
                            self.status.setText(self.live_error)
                    self.live_base.clear()
                    self.live_text = self.live_prompt = ""
                else:
                    self.refresh_usage()
                self.update_controls()
                if self.closing:
                    self.close()
            elif self.running_task is not None:
                if kind == "text":
                    self.live_text += data
                elif kind == "approval":
                    self.pending_approval = data
                    self.update_controls()
                elif kind == "error":
                    self.live_error = data
                if self.task == self.running_task:
                    self.show_event(kind, data)
            else:
                self.show_event(kind, data)

    def closeEvent(self, event):
        self.scheduler_timer.stop()
        if self.active:
            self.closing = True
            self.background.stop()
            event.ignore()
        else:
            event.accept()


from .tauri_launcher import main
