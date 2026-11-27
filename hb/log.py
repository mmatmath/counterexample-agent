import json
import os
import threading
import time


class Log:
    """Append-only JSONL experiment log: the raw material for the defence slides."""

    def __init__(self, path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path = path
        self.lock = threading.Lock()

    def event(self, kind, **kw):
        rec = {"t": round(time.time(), 2), "kind": kind, **kw}
        with self.lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def say(self, msg):
        print(time.strftime("%H:%M:%S"), msg, flush=True)
