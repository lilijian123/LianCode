import os
import time
import unittest
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication, QPushButton

from liancode.agent import ModelConnection
from liancode.desktop import Background
from liancode.ui.connections import ConnectionDialog


class ConnectionDialogTest(unittest.TestCase):
    def test_preset_and_custom_form(self):
        app = QApplication.instance() or QApplication([])
        dialog = ConnectionDialog(None, existing_names={"已有连接"})
        dialog.show()
        app.processEvents()
        cards = dialog.findChildren(QPushButton, "providerCard")
        self.assertEqual(len(cards), 4)
        cards[1].click()
        self.assertEqual(dialog.fields["endpoint"].text(), "https://api.deepseek.com")
        dialog.secret.setText("draft-secret")
        dialog.back.click()
        cards[3].click()
        self.assertEqual(dialog.fields["endpoint"].text(), "")
        self.assertEqual(dialog.secret.text(), "")
        dialog.save_button.click()
        self.assertIn("请检查", dialog.notice.text())
        for key, value in {"name": "Gateway", "endpoint": "https://gateway.example/v1", "model": "example"}.items():
            dialog.fields[key].setText(value)
        dialog.fields["name"].setText("已有连接")
        dialog.save_button.click()
        self.assertIn("已存在", dialog.notice.text())
        self.assertTrue(dialog.isVisible())
        dialog.fields["name"].setText("Gateway")
        dialog.save_button.click()
        self.assertEqual(dialog.config.name, "Gateway")
        self.assertEqual(dialog.config.context_tokens, 32768)
        dialog.close()

    def test_connection_can_be_tested_before_saving(self):
        app = QApplication.instance() or QApplication([])
        config = ModelConnection("Private", "https://example.com/v1", "test")
        dialog = ConnectionDialog(None, config, runner=Background(), load_secret=lambda _: "stored-key")
        observed = []

        async def check(client, config, key):
            observed.append((config.model, key))
            return "连接成功"

        dialog.fields["model"].setText("draft-model")
        with patch("liancode.ui.connections.test_connection", check):
            dialog.test_button.click()
            until = time.monotonic() + 5
            while dialog.testing and time.monotonic() < until:
                app.processEvents()
                time.sleep(0.02)
        self.assertFalse(dialog.testing)
        self.assertEqual(dialog.notice.text(), "连接成功")
        self.assertEqual(observed, [("draft-model", "stored-key")])
        self.assertFalse(hasattr(dialog, "config"))
        dialog.close()
