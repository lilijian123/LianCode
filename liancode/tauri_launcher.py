"""Start the native desktop from the existing Python entry point."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


DESKTOP_DIRECTORY = Path(__file__).resolve().parents[1] / "desktop"


def main(argv=None):
    parser = argparse.ArgumentParser(description="LianCode Tauri 桌面工作台")
    parser.add_argument("--database", type=Path, help="LianCode 本地数据库路径")
    args = parser.parse_args(argv)
    env = dict(os.environ, LIANCODE_PYTHON=sys.executable)
    if args.database is not None:
        env["LIANCODE_DATABASE"] = os.fspath(args.database.expanduser().resolve())

    name = "liancode-desktop.exe" if os.name == "nt" else "liancode-desktop"
    executable = DESKTOP_DIRECTORY / "src-tauri" / "target" / "release" / name
    if executable.is_file():
        command = [os.fspath(executable)]
    else:
        cli = DESKTOP_DIRECTORY / "node_modules" / "@tauri-apps" / "cli" / "tauri.js"
        node = shutil.which("node")
        if node is None or not cli.is_file():
            print("请安装 Node.js，并在 desktop 目录运行 npm ci。", file=sys.stderr)
            return 1
        command = [node, os.fspath(cli), "dev"]

    return subprocess.run(command, cwd=DESKTOP_DIRECTORY, env=env).returncode
