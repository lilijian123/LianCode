import asyncio
import os
import subprocess
from contextlib import suppress


GIT_TOOLS = {
    "git_status": ("查看 Git 工作区与暂存区状态，包含未跟踪文件", {
        "path": {"type": "string", "default": ".", "description": "项目内文件或目录"},
    }, False),
    "git_diff": ("查看已跟踪文件的 Git 差异，可选择暂存区", {
        "path": {"type": "string", "default": ".", "description": "项目内文件或目录"},
        "staged": {"type": "boolean", "default": False, "description": "查看暂存区相对 HEAD 的差异"},
    }, False),
    "diff_preview": ("预览当前 Git 工作区的暂存和未暂存差异，无需提交", {
        "path": {"type": "string", "default": ".", "description": "项目内文件或目录"},
    }, False),
    "git_log": ("查看当前分支的最近提交，可按项目内路径筛选", {
        "path": {"type": "string", "default": ".", "description": "项目内文件或目录"},
        "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
    }, False),
}


async def inspect_git(project, path, name, arguments):
    if name == "diff_preview":
        staged, staged_ok = await inspect_git(project, path, "git_diff", {"staged": True})
        working, working_ok = await inspect_git(project, path, "git_diff", {"staged": False})
        return f"暂存区\n{staged}\n\n工作区\n{working}", staged_ok and working_ok
    if name == "git_status":
        options = ["status", "--short", "--branch", "--untracked-files=normal", "--no-renames"]
    elif name == "git_diff":
        options = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames"]
        if arguments["staged"]:
            options.append("--cached")
    else:
        options = ["log", "--no-show-signature", "--no-color", "--format=%h %cs %s",
                   "-n", str(arguments["limit"])]

    environment = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        environment.pop(key, None)
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    target = path.relative_to(project).as_posix()
    try:
        process = await asyncio.create_subprocess_exec(
            "git", "--no-pager", "--literal-pathspecs", "-c", "core.fsmonitor=false",
            "-c", "core.quotePath=false", "-C", str(project), *options, "--", target,
            stdin=subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env=environment, **kwargs,
        )
    except FileNotFoundError:
        return "未找到 Git，请安装 Git 后重试。", False

    limit = 12_000
    try:
        try:
            output = await process.stdout.readexactly(limit + 1)
        except asyncio.IncompleteReadError as end:
            output = end.partial
            code = await process.wait()
            return output.decode("utf-8", errors="replace").rstrip() or "没有匹配的 Git 记录", code == 0
        with suppress(ProcessLookupError):
            process.kill()
        await process.communicate()
        return output[:limit].decode("utf-8", errors="replace") + "\n[输出已截断，请缩小路径范围]", True
    except asyncio.CancelledError:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await process.communicate()
        raise
