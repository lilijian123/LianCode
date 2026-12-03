import subprocess
import tempfile
import unittest
from pathlib import Path

from liancode.storage import Store
from liancode.tools.checkpoint import RoundCheckpoint, rollback


class RoundCheckpointTest(unittest.TestCase):
    def test_restores_added_modified_and_deleted_files_without_touching_git(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=project, check=True)
            modified, deleted, added = (project / name for name in ("modified.txt", "deleted.bin", "added.txt"))
            ignored = project / "ignored.cache"
            (project / ".gitignore").write_bytes(b"*.cache\n")
            ignored.write_bytes(b"old cache")
            modified.write_bytes(b"user's existing work\r\n")
            deleted.write_bytes(b"\x00\xff" + b"large" * 250_000)
            subprocess.run(["git", "add", "."], cwd=project, check=True)
            index = (project / ".git" / "index").read_bytes()
            store = Store(root / "app.db")

            with RoundCheckpoint(store, project, 1) as checkpoint:
                modified.write_bytes(b"model edit\n")
                deleted.unlink()
                added.write_bytes(b"model addition\n")
                ignored.write_bytes(b"new cache")
                self.assertTrue(checkpoint.finish())

            preview = rollback(store, project, 1, apply=False)
            self.assertEqual({item["path"]: item["change"] for item in preview},
                             {"added.txt": "新增", "deleted.bin": "删除", "modified.txt": "修改"})
            self.assertTrue(added.exists())
            modified.write_bytes(b"later manual edit\n")
            with self.assertRaisesRegex(ValueError, "modified.txt"):
                rollback(store, project, 1, apply=True)
            self.assertTrue(added.exists())
            self.assertFalse(deleted.exists())
            modified.write_bytes(b"model edit\n")
            unrelated = project / "later.txt"
            unrelated.write_bytes(b"keep me")
            rollback(store, project, 1, apply=True)
            self.assertFalse(added.exists())
            self.assertEqual(modified.read_bytes(), b"user's existing work\r\n")
            self.assertEqual(deleted.read_bytes(), b"\x00\xff" + b"large" * 250_000)
            self.assertEqual(unrelated.read_bytes(), b"keep me")
            self.assertEqual(ignored.read_bytes(), b"new cache")
            self.assertEqual((project / ".git" / "index").read_bytes(), index)
