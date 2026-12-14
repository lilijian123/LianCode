"""Read-only desktop file browsing and explicit external editor launches."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from ..tools.office import OFFICE_SUFFIXES, office_path, office_text
from ..tools.workspace import EXCLUDED, source_files

FILE_OPERATIONS = {"project_files", "project_file", "project_file_open"}
PREVIEW_LIMIT = 60_000


def _git(project, *args):
    env = {key: value for key, value in os.environ.items()
           if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"}}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        result = subprocess.run(["git", "--no-pager", "--literal-pathspecs", "-c", "core.fsmonitor=false", *args],
                                cwd=project, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except FileNotFoundError:
        return b""
    return result.stdout if result.returncode == 0 else b""


def _statuses(project, path="."):
    if not any((parent / ".git").exists() for parent in (project, *project.parents)):
        return {}
    rows = _git(project, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all", "--", path)
    if not rows:
        return {}
    prefix = os.fsdecode(_git(project, "rev-parse", "--show-prefix").rstrip(b"\n"))
    statuses = {}
    for row in filter(None, rows.split(b"\0")):
        state, name = os.fsdecode(row[:2]), os.fsdecode(row[3:])
        if not name.startswith(prefix):
            continue
        relative = name[len(prefix):]
        if set(Path(relative).parts) & (EXCLUDED | {".harness"}):
            continue
        statuses[relative] = ("U" if state == "??" else "D" if "D" in state and not (project / relative).exists()
                              else "A" if state.startswith("A") else "M")
    return statuses


def _open_editor(path, editor):
    if editor == "default" and path.suffix.lower() in OFFICE_SUFFIXES:
        if os.name == "nt":
            os.startfile(path, "open")
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)], stdin=subprocess.DEVNULL)
        return
    if editor == "code":
        if sys.platform == "darwin":
            subprocess.run(["open", "-a", "Visual Studio Code", str(path)], check=True, capture_output=True)
            return
        if os.name == "nt":
            roots = [os.getenv(key) for key in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")]
            candidates = [Path(root) / "Microsoft VS Code" / "Code.exe" for root in roots if root]
            if roots[0]:
                candidates.insert(0, Path(roots[0]) / "Programs" / "Microsoft VS Code" / "Code.exe")
            binary = next((str(item) for item in candidates if item.is_file()), None) or shutil.which("Code.exe")
        else:
            binary = shutil.which("code")
        if not binary:
            raise ValueError("找不到 VS Code，请先安装或使用默认编辑器")
        subprocess.Popen([binary, str(path)], stdin=subprocess.DEVNULL)
    elif sys.platform == "darwin":
        subprocess.run(["open", "-t", str(path)], check=True, capture_output=True)
    elif os.name == "nt":
        try:
            os.startfile(path, "edit")
        except OSError as error:
            if getattr(error, "winerror", None) != 1155:
                raise
            notepad = Path(os.environ["SystemRoot"]) / "System32" / "notepad.exe"
            subprocess.Popen([notepad, str(path)], stdin=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", str(path)], stdin=subprocess.DEVNULL)


def project_file_request(project, operation, request):
    try:
        if operation == "project_files":
            statuses = _statuses(project)
            names = {path.relative_to(project).as_posix()
                     for path in source_files(project, skip={project / ".harness"})}
            names.update(name for name, state in statuses.items() if state == "D")
            return {"ok": True, "files": [{"path": name, "status": statuses.get(name)} for name in sorted(names)]}

        name = request.get("path")
        if not isinstance(name, str) or not name or Path(name).anchor or ".." in Path(name).parts:
            raise ValueError("请选择项目内的相对文件路径")
        office = Path(name).suffix.lower() in OFFICE_SUFFIXES
        path = office_path(project, name) if office else (project / name).resolve()
        if not path.is_relative_to(project) or set(path.relative_to(project).parts) & (EXCLUDED | {".harness"}):
            raise ValueError("文件超出项目范围")
        name = path.relative_to(project).as_posix()
        if operation == "project_file_open":
            editor = request.get("editor")
            if editor not in ("code", "default") or not path.is_file():
                raise ValueError("工作区文件不存在或编辑器无效")
            _open_editor(path, editor)
            return {"ok": True}

        if office:
            content = office_text(path)
            return {"ok": True, "path": name, "content": content[:PREVIEW_LIMIT], "truncated": len(content) > PREVIEW_LIMIT,
                    "office": {"format": path.suffix[1:].lower(), "size": path.stat().st_size, "location": str(path)}}

        status = _statuses(project, name).get(name)
        deleted = status == "D"
        if deleted:
            raw = _git(project, "show", f"HEAD:./{name}")[:PREVIEW_LIMIT * 4 + 1]
            content = raw.decode("utf-8")
        else:
            with path.open(encoding="utf-8") as stream:
                content = stream.read(PREVIEW_LIMIT + 1)
        if "\0" in content:
            raise ValueError("此文件无法作为 UTF-8 文本预览")
        diff = (_git(project, "diff", "--no-ext-diff", "--no-textconv", "HEAD", "--", name)
                if status and status != "U" else b"").decode("utf-8", errors="replace")
        changed = []
        if deleted or (status in ("U", "A") and not diff):
            changed = [[1, len(content.splitlines())]] if content else []
        else:
            line_no = 0
            for line in diff.splitlines():
                if match := re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line):
                    line_no = int(match[1])
                elif line_no > 0 and line.startswith(("+", " ")):
                    if line.startswith("+"):
                        if changed and changed[-1][1] + 1 == line_no:
                            changed[-1][1] = line_no
                        else:
                            changed.append([line_no, line_no])
                    line_no += 1
        return {"ok": True, "path": name, "content": content[:PREVIEW_LIMIT], "truncated": len(content) > PREVIEW_LIMIT,
                "deleted": deleted, "changed": changed, "diff": diff[:PREVIEW_LIMIT]}
    except UnicodeError:
        return {"ok": False, "error": "此文件无法作为 UTF-8 文本预览"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "读取 Git 状态超时"}
    except subprocess.CalledProcessError:
        return {"ok": False, "error": "无法启动所选编辑器，请确认已安装"}
    except (OSError, ValueError) as error:
        return {"ok": False, "error": str(error)}
