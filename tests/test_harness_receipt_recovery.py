import tempfile
import unittest
from pathlib import Path

from liancode.agent import transport
from liancode.storage import Store


class TransportReceiptRecoveryTest(unittest.TestCase):
    def test_only_one_session_writer_can_hold_the_store(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.db"
            lock = transport.exclusive_session_writer
            with lock(path):
                with self.assertRaisesRegex(transport.SessionWriterActive, "another session writer is active"):
                    with lock(path):
                        self.fail("a second writer acquired the same lock")
            with lock(path):
                pass

    def test_reopening_finishes_only_unfinished_receipts_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.db"
            store = Store(path)
            first = store.new_task(directory, "完成任务")
            second = store.new_task(directory, "中断任务")
            request_id = "第一条\x00请求"
            self.assertEqual(store.register_submission(first, request_id, "sha", active=False), "accepted")
            store.event(first, None, "transport_finished", {"request_id": request_id, "status": "已完成"})
            self.assertEqual(store.register_submission(second, request_id, "sha", active=False), "accepted")
            self.assertEqual(store.register_submission(second, "also-pending", "sha", active=False), "accepted")

            reopened = Store(path)
            reopened.interrupt_transport_submissions()
            Store(path).interrupt_transport_submissions()

            self.assertEqual([event["data"] for event in reopened.events(first, "transport_finished")], [
                {"request_id": request_id, "status": "已完成"},
            ])
            self.assertEqual([event["data"] for event in reopened.events(second, "transport_finished")], [
                {"request_id": request_id, "status": "已中断"},
                {"request_id": "also-pending", "status": "已中断"},
            ])
            self.assertEqual(reopened.register_submission(second, request_id, "sha", active=False), "duplicate")
            self.assertEqual(reopened.register_submission(second, request_id, "different", active=False), "request_conflict")
