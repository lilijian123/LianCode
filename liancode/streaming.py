import asyncio


class TextBuffer:
    """Deliver the first fragment immediately and batch subsequent output for up to 40 ms."""

    def __init__(self, emit):
        self.emit = emit
        self.pending = []
        self.timer = None
        self.started = False

    def write(self, text):
        if not self.started:
            self.started = True
            self.emit(text)
            return
        self.pending.append(text)
        if self.timer is None:
            self.timer = asyncio.get_running_loop().call_later(0.04, self.flush)

    def flush(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
            text = "".join(self.pending)
            self.pending.clear()
            self.emit(text)
