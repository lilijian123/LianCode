"""Sanitized desktop notification payloads."""

import re


def completion_title(status, elapsed):
    if status == "已完成" and elapsed >= 30:
        return "任务已完成"
    if status == "已暂停":
        return "任务已暂停"
    if status in ("失败", "已中断"):
        return "任务执行中断"
    return None


def approval_summary(approval):
    preview = approval.get("preview") or {}
    if preview.get("kind") == "command":
        command = preview.get("command", "").strip().split(maxsplit=1)
        if command and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,31}", command[0]):
            return f"运行命令 · {command[0]}"
        return "运行命令"
    if preview.get("kind") == "diff":
        name = re.split(r"[\\/]", preview.get("target", ""))[-1]
        if name:
            return f"修改文件 · {safe_text(name)}"
    return "查看对话中的审批请求"


def safe_text(text):
    return " ".join("".join(char for char in text if char.isprintable() or char.isspace()).split())[:100]
