import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from liancode.tauri_launcher import main


class TauriLauncherTest(unittest.TestCase):
    def test_original_python_entry_passes_python_and_database_to_tauri(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop = Path(directory).resolve()
            cli = desktop / "node_modules" / "@tauri-apps" / "cli" / "tauri.js"
            cli.parent.mkdir(parents=True)
            cli.touch()
            database = desktop / "test.db"
            with patch("liancode.tauri_launcher.DESKTOP_DIRECTORY", desktop), patch(
                "liancode.tauri_launcher.shutil.which", return_value="node"
            ), patch("liancode.tauri_launcher.subprocess.run") as launch:
                launch.return_value.returncode = 0
                self.assertEqual(main(["--database", str(database)]), 0)
            args, options = launch.call_args
            self.assertEqual(args[0], ["node", str(cli), "dev"])
            self.assertEqual(options["cwd"], desktop)
            self.assertEqual(options["env"]["LIANCODE_PYTHON"], sys.executable)
            self.assertEqual(options["env"]["LIANCODE_DATABASE"], os.fspath(database))
