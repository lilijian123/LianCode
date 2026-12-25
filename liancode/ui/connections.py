from decimal import Decimal, InvalidOperation

import httpx
from keyring.errors import KeyringError
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFormLayout, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget,
)

from ..agent import ModelConnection, test_connection


PROVIDERS = (
    ("OpenAI", "官方 API", "https://api.openai.com/v1"),
    ("DeepSeek", "官方 API", "https://api.deepseek.com"),
    ("Ollama", "本机模型", "http://localhost:11434/v1"),
    ("自定义", "代理或其他兼容服务", ""),
)


class ConnectionDialog(QDialog):
    def __init__(self, parent, config=None, *, runner=None, load_secret=None, existing_names=()):
        super().__init__(parent)
        self.original = config
        self.runner = runner
        self.load_secret = load_secret
        self.existing_names = set(existing_names)
        self.selection = None
        self.testing = False
        self.setWindowTitle("编辑模型连接" if config else "新增模型连接")
        self.resize(560, 400)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        self.title = QLabel(objectName="taskTitle")
        layout.addWidget(self.title)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)

        picker = QWidget()
        picker_layout = QVBoxLayout(picker)
        picker_layout.setContentsMargins(0, 0, 0, 0)
        grid = QGridLayout()
        grid.setSpacing(10)
        picker_layout.addLayout(grid)
        for index, (name, description, _) in enumerate(PROVIDERS):
            card = QPushButton(f"{name}\n{description}", objectName="providerCard")
            card.setMinimumHeight(64)
            card.clicked.connect(lambda checked=False, index=index: self.choose(index))
            grid.addWidget(card, index // 2, index % 2)
        picker_layout.addStretch()
        self.stack.addWidget(picker)

        form_page = QWidget()
        form_layout = QVBoxLayout(form_page)
        form_layout.setContentsMargins(0, 0, 0, 0)
        self.provider = QLabel(objectName="sectionTitle")
        form_layout.addWidget(self.provider)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        form_layout.addLayout(form)
        self.fields = {}
        defaults = config or ModelConnection("", "", "")
        for key, label in (("name", "连接名称"), ("endpoint", "API 端点"), ("model", "模型 ID")):
            form.addRow(label, self.field(defaults, key))
        self.fields["name"].setReadOnly(config is not None)
        self.fields["endpoint"].setPlaceholderText("https://example.com/v1")
        self.fields["model"].setPlaceholderText("填入供应商提供的模型 ID")

        secret_row = QWidget()
        secret_layout = QHBoxLayout(secret_row)
        secret_layout.setContentsMargins(0, 0, 0, 0)
        self.secret = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.secret.textChanged.connect(self.clear_notice)
        self.secret.setPlaceholderText("留空保留已保存的密钥" if config else "本机服务无需认证时可留空")
        secret_layout.addWidget(self.secret, 1)
        show_secret = QPushButton("显示")
        show_secret.setCheckable(True)
        def reveal(checked):
            self.secret.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
            show_secret.setText("隐藏" if checked else "显示")

        show_secret.toggled.connect(reveal)
        secret_layout.addWidget(show_secret)
        form.addRow("API 密钥", secret_row)
        self.clear_secret = QCheckBox("移除已保存的密钥")
        self.clear_secret.setVisible(config is not None)
        self.clear_secret.toggled.connect(self.secret.setDisabled)
        self.clear_secret.toggled.connect(self.clear_notice)
        form.addRow("", self.clear_secret)

        more = QPushButton("高级设置 ▸")
        more.setProperty("quiet", True)
        more.setCheckable(True)
        form_layout.addWidget(more, alignment=Qt.AlignmentFlag.AlignLeft)
        advanced = QWidget()
        advanced_form = QFormLayout(advanced)
        advanced_form.setContentsMargins(0, 0, 0, 0)
        for key, label in (
            ("context_tokens", "上下文 Token 预算"), ("max_rounds", "定时任务轮数上限（0 使用默认值）"),
            ("input_price", "输入单价"), ("output_price", "输出单价"),
            ("units", "单价对应 Token 数"), ("currency", "币种"),
        ):
            advanced_form.addRow(label, self.field(defaults, key))
        form_layout.addWidget(advanced)
        advanced.hide()
        more.toggled.connect(advanced.setVisible)
        more.toggled.connect(lambda opened: more.setText("高级设置 ▾" if opened else "高级设置 ▸"))
        form_layout.addStretch()
        self.stack.addWidget(form_page)

        self.notice = QLabel(wordWrap=True)
        self.notice.setProperty("muted", True)
        layout.addWidget(self.notice)
        footer = QHBoxLayout()
        self.back = QPushButton("返回预设")
        self.back.clicked.connect(lambda: self.show_page(0))
        footer.addWidget(self.back)
        footer.addStretch()
        self.test_button = QPushButton("测试连接")
        self.test_button.clicked.connect(self.start_test)
        footer.addWidget(self.test_button)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.save_button = QPushButton("保存连接", objectName="sendButton")
        self.save_button.clicked.connect(self.save)
        footer.addWidget(self.save_button)
        layout.addLayout(footer)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.finish_test)
        self.show_page(1 if config else 0)

    def field(self, config, key):
        result = QLineEdit(str(getattr(config, key)))
        result.textChanged.connect(self.clear_notice)
        self.fields[key] = result
        return result

    def clear_notice(self, *_):
        if hasattr(self, "notice") and not self.testing:
            self.notice.clear()

    def show_page(self, index):
        self.stack.setCurrentIndex(index)
        self.notice.clear()
        self.back.setVisible(index == 1 and self.original is None)
        self.test_button.setVisible(index == 1 and self.runner is not None)
        self.save_button.setVisible(index == 1)
        self.title.setText("编辑模型连接" if self.original else ("配置连接" if index else "选择模型供应商"))
        if self.original:
            self.provider.setText(self.original.protocol)

    def choose(self, index):
        name, _, endpoint = PROVIDERS[index]
        if index != self.selection:
            defaults = ModelConnection("", "", "")
            for key, field in self.fields.items():
                field.setText(str(getattr(defaults, key)))
            self.fields["name"].setText(name if endpoint else "")
            self.fields["endpoint"].setText(endpoint)
            self.secret.clear()
            self.selection = index
        self.provider.setText(f"{name}  ·  OpenAI Chat Completions")
        self.show_page(1)
        self.fields["model" if endpoint else "name"].setFocus()

    def read_config(self):
        values = {key: field.text().strip() for key, field in self.fields.items()}
        try:
            endpoint = httpx.URL(values["endpoint"])
            if not (values["name"] and values["model"] and endpoint.host and endpoint.scheme in ("http", "https")
                    and not endpoint.userinfo and not endpoint.query and not endpoint.fragment):
                raise ValueError
            for key in ("input_price", "output_price"):
                if values[key]:
                    price = Decimal(values[key])
                    if not price.is_finite() or price < 0:
                        raise ValueError
            for key in ("units", "context_tokens", "max_rounds"):
                values[key] = int(values[key])
                if values[key] < (0 if key == "max_rounds" else 1):
                    raise ValueError
        except (ValueError, InvalidOperation, httpx.InvalidURL):
            self.notice.setText("请检查连接名称、HTTP(S) 端点、模型 ID 和高级设置。")
            return None
        return ModelConnection(**values, **({"protocol": self.original.protocol} if self.original else {}))

    def save(self):
        if config := self.read_config():
            if self.original is None and config.name in self.existing_names:
                self.notice.setText("该连接名称已存在，请换一个名称。")
                self.fields["name"].setFocus()
                return
            self.config = config
            self.accept()

    def start_test(self):
        if self.runner is None or self.testing or (config := self.read_config()) is None:
            return
        secret = "" if self.clear_secret.isChecked() else self.secret.text().strip()
        if not secret and self.original and not self.clear_secret.isChecked() and self.load_secret:
            try:
                secret = self.load_secret(self.original.name) or ""
            except KeyringError:
                self.notice.setText("无法读取系统凭据，请重新输入 API 密钥。")
                return
        self.testing = True
        self.stack.setEnabled(False)
        for button in (self.back, self.test_button, self.save_button):
            button.setEnabled(False)
        self.notice.setText("正在测试连接…")

        async def job(client):
            self.runner.queue.put(("result", await test_connection(client, config, secret)))

        self.runner.start(job)
        self.timer.start(35)

    def finish_test(self):
        while not self.runner.queue.empty():
            kind, message = self.runner.queue.get_nowait()
            if kind in ("result", "error"):
                self.notice.setText(message)
            elif kind == "done":
                self.testing = False
                self.timer.stop()
                self.stack.setEnabled(True)
                for button in (self.back, self.test_button, self.save_button):
                    button.setEnabled(True)

    def done(self, result):
        if self.testing:
            self.timer.stop()
            self.runner.stop()
        super().done(result)
