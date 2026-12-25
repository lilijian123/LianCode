import asyncio
import os
import signal
import subprocess
import sys
from codecs import getincrementaldecoder
from contextlib import suppress
from pathlib import Path

from ..streaming import TextBuffer


async def command(path, command, event, output_chunk=None, *, argv=None):
    job = None
    if os.name == "nt":
        import win32api
        import win32con
        import win32job

        job = win32job.CreateJobObject(None, "")
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        # The worker waits until it belongs to the job before starting PowerShell.
        launch = (
            "import sys, subprocess; "
            "sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL) "
            "if sys.stdin.buffer.read(1) else 1)"
        )
        python = Path(sys.base_prefix) / "python.exe"
        child = argv or ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
        args = (str(python), "-c", launch, *child)
        options = {"creationflags": subprocess.CREATE_NO_WINDOW}
    else:
        args = argv or ("sh", "-c", command)
        options = {"start_new_session": True}
    title = f"{path}\n> {command}"
    try:
        process = await asyncio.create_subprocess_exec(
            *args, cwd=path, stdin=asyncio.subprocess.PIPE if job is not None else subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **options
        )
        if job is not None:
            try:
                handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE,
                                              False, process.pid)
                try:
                    win32job.AssignProcessToJobObject(job, handle)
                finally:
                    handle.Close()
            except win32api.error as error:
                process.stdin.close()
                await process.communicate()
                raise OSError("无法建立 Windows 进程组，命令未运行") from error
        async def collect():
            if job is not None:
                process.stdin.write(b"1")
                process.stdin.close()
            decoder = getincrementaldecoder("utf-8")(errors="replace")
            output = []
            chunks = TextBuffer(output_chunk) if output_chunk is not None else None
            while data := await process.stdout.read(8192):
                text = decoder.decode(data)
                output.append(text)
                if text and chunks:
                    chunks.write(text)
            tail = decoder.decode(b"", final=True)
            if chunks:
                if tail:
                    chunks.write(tail)
                chunks.flush()
            await process.wait()
            return "".join(output) + tail

        communication = asyncio.create_task(collect())
        try:
            output = await asyncio.shield(communication)
        except asyncio.CancelledError:
            if job is not None:
                win32job.TerminateJobObject(job, 1)
            else:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            output = await communication
            event("check", f"{title}\n已取消\n{output}")
            raise
    finally:
        if job is not None:
            job.Close()
    status = "成功" if process.returncode == 0 else "失败"
    result = f"{title}\n{status} · 退出码 {process.returncode}\n{output}"
    event("check", result)
    return result, process.returncode
