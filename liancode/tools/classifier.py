import re
from typing import Literal


def classify_action(
    action: str | None, *, command: str = ""
) -> Literal["auto", "require-approval", "never"] | None:
    if action == "read":
        return "auto"
    if action in ("write", "remote"):
        return "require-approval"
    if action == "command":
        if re.search(
            r"(?i)(?:^|[;&|]\s*)\s*(?:format(?:\.com)?\s|diskpart(?:\.exe)?\b|mkfs(?:\.\w+)?\s)",
            command,
        ):
            return "never"
        return "require-approval"
    return None
