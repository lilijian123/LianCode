"""Runtime defaults for the desktop settings page."""

DEFAULTS = {
    "density": "standard", "code_size": 12, "window_permission": "ask", "auto_title": True, "desktop_notifications": True,
    "diff_baseline": True, "snapshots": True, "snapshot_days": 0,
    "compact_percent": 80, "project_rules": True, "project_memory": True,
    "skills_auto": True, "mcp_enabled": True, "agents_enabled": True, "cron_enabled": True,
}


def workbench_settings(store):
    saved = store.settings("workbench")
    return {key: saved.get(key, default) for key, default in DEFAULTS.items()}


def valid_preference(key, value):
    if not isinstance(key, str) or key not in DEFAULTS or type(value) is not type(DEFAULTS[key]):
        return False
    if key == "density":
        return value in ("standard", "compact")
    if key == "window_permission":
        return value in ("ask", "assist", "full")
    if key == "code_size":
        return 10 <= value <= 24
    if key == "compact_percent":
        return 50 <= value <= 95
    if key == "snapshot_days":
        return value in (0, 7, 30, 90)
    return True
