from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTabWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)


STATES = {"pending": "待处理", "waiting": "等待", "idle": "空闲", "working": "执行中",
          "queued": "排队中", "running": "执行中", "in_progress": "进行中", "completed": "已完成",
          "failed": "失败", "cancelled": "已取消", "stopped": "已停止", "interrupted": "已中断",
          "approved": "已批准", "rejected": "已拒绝", "required": "需要计划", "optional": "按需",
          "active": "进行中", "inactive": "未设置", "impossible": "无法完成", "cleared": "已清除"}


def state(value):
    return STATES.get(value, value)


class RecordPage(QWidget):
    def __init__(self, columns, load, details, actions):
        super().__init__()
        self.load, self.details = load, details
        self.rows = []
        layout = QVBoxLayout(self)
        action_bar = QHBoxLayout()
        layout.addLayout(action_bar)
        for label, action in actions:
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, action=action: self.run(action))
            action_bar.addWidget(button)
        action_bar.addStretch()
        self.table = QTableWidget(0, len(columns))
        self.columns = columns
        self.table.setHorizontalHeaderLabels([title for title, _ in columns])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.currentCellChanged.connect(self.show_detail)
        layout.addWidget(self.table, 3)
        self.info = QPlainTextEdit(readOnly=True)
        self.info.setPlaceholderText("选择一条记录查看详情")
        layout.addWidget(self.info, 2)

    @property
    def selected(self):
        index = self.table.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def show_detail(self, *_):
        self.info.setPlainText(self.details(self.selected) if self.selected is not None else "")

    def refresh(self):
        rows = self.load()
        if rows == self.rows:
            return
        index = max(0, self.table.currentRow())
        self.rows = rows
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, (_, value) in enumerate(self.columns):
                self.table.setItem(i, j, QTableWidgetItem(str(value(row))))
        if rows:
            self.table.selectRow(min(index, len(rows) - 1))
        self.show_detail()

    def run(self, action):
        try:
            action(self.selected)
        except (ValueError, OSError, RuntimeError) as error:
            QMessageBox.warning(self, "任务与自动化", str(error))
        self.refresh()


class AutomationDialog(QDialog):
    def __init__(self, desktop, capabilities):
        super().__init__(desktop)
        self.desktop, self.caps = desktop, capabilities
        self.setWindowTitle("任务与自动化")
        self.resize(870, 590)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        footer = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        footer.rejected.connect(self.reject)
        layout.addWidget(footer)
        self.tabs.currentChanged.connect(self.refresh)

        planning, collab = self.caps.planning, self.caps.collaboration
        status = lambda field: lambda row: state(row.get(field, ""))
        self.page("待办", [("内容", lambda r: r["content"]), ("状态", status("status"))],
                  lambda: [dict(row, index=i) for i, row in enumerate(planning.todo_items())],
                  lambda r: r["content"], [("添加", self.add_todo), ("设为进行中", lambda r: self.todo_state(r, "in_progress")),
                  ("完成", lambda r: self.todo_state(r, "completed")), ("移除", lambda r: self.todo_state(r, None))])
        self.page("项目任务", [("任务", lambda r: r["subject"]), ("状态", status("status")),
                  ("负责人", lambda r: r["owner"] or "—"), ("等待依赖", lambda r: len(r["waiting_for"]))],
                  planning.list, lambda r: f"{r['description']}\n\n任务 ID · {r['id']}\n"
                  + "\n".join(f"等待 · {planning.get(key)['subject']}" for key in r["waiting_for"]),
                  [("新建", self.create_task), ("添加依赖", self.add_dependency),
                   ("领取", lambda r: planning.claim(self.need(r)["id"])),
                   ("完成", lambda r: planning.complete(self.need(r)["id"]))])
        self.page("后台任务", [("名称", lambda r: r["label"]), ("状态", status("status"))],
                  collab.jobs.list, lambda r: r["result"], [("取消所选任务", self.cancel_background)])
        self.page("计划", [("名称", lambda r: r["label"]), ("Cron", lambda r: r["expression"]),
                  ("状态", status("status")), ("错过", lambda r: r["missed"])],
                  collab.cron.list, lambda r: f"{r['payload']}\n\n{r.get('detail', '')}",
                  [("新建计划", self.create_schedule), ("移除计划", lambda r: collab.cron.remove(self.need(r)["id"]))])
        self.page("队友", [("名称", lambda r: r["name"]), ("状态", status("status")), ("计划", status("plan"))],
                  collab.team.list, lambda r: r["role"] + "\n\n" + "\n".join(
                      item["detail"] for item in r["history"][-6:]),
                  [("创建队友", self.create_team), ("发消息", self.send_team),
                   ("请求退出", lambda r: collab.team.request("lead", self.need(r)["name"], "shutdown", "请完成清理并退出")),
                   ("推进团队", self.continue_team)])
        self.page("计划审批", [("提交者", lambda r: r["sender"]), ("状态", status("status"))],
                  collab.team.pending_requests, lambda r: r["text"],
                  [("批准计划", lambda r: self.respond_plan(r, True)), ("拒绝计划", lambda r: self.respond_plan(r, False))])
        self.page("工作树", [("任务", lambda r: planning.get(r["task"])["subject"]), ("分支", lambda r: r["branch"])],
                  collab.worktrees.list, self.worktree_details,
                  [("创建工作树", self.create_worktree), ("清理工作树", lambda r: self.direct(
                      "清理任务工作树", "worktree_remove", {"task_id": self.need(r)["task"]}))])
        self.page("工作流", [("运行", lambda r: r["workflow"]), ("状态", status("status"))],
                  self.workflow_runs, lambda r: r.get("error") or str(r.get("result", "")),
                  [("运行工作流", self.run_workflow), ("恢复所选运行", self.resume_workflow)])
        self.page("目标", [("完成条件", lambda r: r.get("condition", "暂无目标")), ("状态", status("status")),
                  ("评估次数", lambda r: r.get("evaluations", 0))], lambda: [self.caps.goal.status()],
                  lambda r: r.get("reason", ""), [("设置并执行", self.set_goal), ("清除目标", lambda _: self.caps.goal.clear())])
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(800)
        self.refresh()

    def page(self, title, columns, load, details, actions):
        page = RecordPage(columns, load, details, actions)
        self.tabs.addTab(page, title)

    def refresh(self, *_):
        if self.tabs.currentWidget() is not None:
            self.tabs.currentWidget().refresh()

    @staticmethod
    def need(row):
        if row is None:
            raise ValueError("请先选择一条记录")
        return row

    def form(self, title, fields, option=None):
        dialog = QDialog(self, windowTitle=title)
        layout = QFormLayout(dialog)
        widgets = []
        for label, multiline in fields:
            widget = QPlainTextEdit() if multiline else QLineEdit()
            widgets.append(widget)
            layout.addRow(label, widget)
        flag = QCheckBox(option) if option else None
        if flag:
            flag.setChecked(True)
            layout.addRow(flag)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        values = tuple((item.toPlainText() if isinstance(item, QPlainTextEdit) else item.text()).strip()
                       for item in widgets)
        return (*values, flag.isChecked()) if flag else values

    def add_todo(self, _):
        value, ok = QInputDialog.getText(self, "添加待办", "待办内容")
        if ok and value.strip():
            self.caps.planning.todo_write([*self.caps.planning.todo_items(), {"content": value, "status": "pending"}])

    def todo_state(self, row, value):
        index = self.need(row)["index"]
        items = self.caps.planning.todo_items()
        if value is None:
            items.pop(index)
        else:
            if value == "in_progress":
                for item in items:
                    if item["status"] == "in_progress":
                        item["status"] = "pending"
            items[index]["status"] = value
        self.caps.planning.todo_write(items)

    def create_task(self, _):
        if data := self.form("新建项目任务", [("标题", False), ("说明", True)]):
            self.caps.planning.create(*data)

    def add_dependency(self, row):
        task_id = self.need(row)["id"]
        options = {f"{item['subject']} · {item['id'][-8:]}": item["id"]
                   for item in self.caps.planning.list() if item["id"] != task_id}
        if not options:
            raise ValueError("项目中没有其他任务可设为前置依赖")
        choice, ok = QInputDialog.getItem(self, "添加前置任务", "前置任务", list(options), editable=False)
        if ok:
            self.caps.planning.update(task_id, [options[choice]])

    def cancel_background(self, row):
        if not self.desktop.background.cancel_job(self.need(row)["id"]):
            raise ValueError("当前没有可取消的执行")

    def create_schedule(self, _):
        connection = self.desktop.connections.currentText()
        if not connection:
            raise ValueError("请先选择用于执行计划的模型连接")
        data = self.form("新建计划", [("名称", False), ("五字段 Cron", False), ("到期执行内容", True)], "只执行一次")
        if data:
            name, expression, prompt, once = data
            self.caps.collaboration.cron.add(name, expression, prompt, one_shot=once)
            self.desktop.store.save("cron_connections", str(self.desktop.task), connection)

    def create_team(self, _):
        data = self.form("创建队友", [("名称", False), ("职责", True)], "执行任务前提交计划")
        if data:
            self.caps.collaboration.team.spawn(*data)

    def send_team(self, row):
        name = self.need(row)["name"]
        message, ok = QInputDialog.getMultiLineText(self, f"发消息给 {name}", "内容")
        if ok:
            self.caps.collaboration.team.send("lead", name, message)

    def respond_plan(self, row, accepted):
        choice = self.need(row)
        if accepted:
            if QMessageBox.question(self, "批准队友计划", choice["text"]) != QMessageBox.StandardButton.Yes:
                return
            reason = "用户批准"
        else:
            reason, ok = QInputDialog.getText(self, "拒绝队友计划", "原因")
            if not ok:
                return
        self.caps.collaboration.team.respond("lead", choice["id"], accepted, reason)
        if accepted and not self.desktop.active and self.desktop.connections.currentText():
            self.direct(f"执行已批准的队友计划 · {choice['sender']}")

    def continue_team(self, row):
        if row and row["status"] == "interrupted":
            self.direct(f"恢复队友 · {row['name']}", "team_poll", {"name": row["name"]})
            return
        self.direct("处理队友信箱并推进当前已就绪的项目任务")

    def worktree_details(self, row):
        diffs = [event["data"]["diff"] for event in self.desktop.store.events(self.desktop.task, "team_review")
                 if event["data"]["path"] == row["path"]]
        return row["path"] + ("\n\n" + diffs[-1] if diffs else "")

    def create_worktree(self, _):
        options = {f"{item['subject']} · {item['id'][-8:]}": item["id"]
                   for item in self.caps.planning.list() if item["status"] == "pending"}
        if not options:
            raise ValueError("请先创建一项待领取的项目任务")
        choice, ok = QInputDialog.getItem(self, "创建工作树", "绑定任务", list(options), editable=False)
        if ok:
            self.direct("创建任务工作树", "worktree_create", {"task_id": options[choice]})

    def workflow_runs(self):
        return list(reversed(list(self.desktop.store.settings(self.caps.workflow.category).values())))

    def run_workflow(self, _):
        workflow, ok = QInputDialog.getItem(self, "运行工作流", "工作流", list(self.caps.workflow.workflows), editable=False)
        if ok:
            value, accepted = QInputDialog.getMultiLineText(self, "运行工作流", "输入材料")
            if accepted:
                key = "changes" if workflow == "review-changes" else "input"
                self.direct(f"运行工作流 · {workflow}", "workflow_run", {"name": workflow, "args": {key: value}})

    def resume_workflow(self, row):
        run = self.need(row)
        self.direct(f"恢复工作流 · {run['workflow']}", "workflow_run",
                    {"name": run["workflow"], "resume_from_run_id": run["run_id"]})

    def set_goal(self, _):
        value, ok = QInputDialog.getMultiLineText(self, "设置目标", "可验证的完成条件")
        if ok and value.strip():
            self.direct("/goal\n" + value.strip())

    def direct(self, prompt, tool=None, arguments=None):
        if self.desktop.active:
            raise ValueError("当前有任务正在执行")
        if not self.desktop.connections.currentText():
            raise ValueError("请先选择模型连接")
        self.accept()
        options = {"direct": (tool, arguments)} if tool else {}
        self.desktop.run_prompt(prompt, **options)
