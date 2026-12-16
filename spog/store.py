import json
import os
import threading
import time

CONFIG_DIR = os.path.expanduser("~/.config/spog")
STATE_PATH = os.path.join(CONFIG_DIR, "state.json")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

DEFAULT_CONFIG = {"port": 7764, "window_hours": 48}


def _load(path: str, default: dict) -> dict:
    try:
        with open(path) as fh:
            return {**default, **json.load(fh)}
    except (OSError, ValueError):
        return dict(default)


def _save(path: str, data: dict) -> None:
    os.makedirs(CONFIG_DIR, mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.config = _load(CONFIG_PATH, DEFAULT_CONFIG)
        self.state = _load(
            STATE_PATH,
            {
                "baseline": 0,
                "folders": [],
                "assign": {},
                "seen": {},
                "manual_unread": [],
                "tossed": [],
            },
        )
        if not self.state["baseline"]:
            # Sessions that finished before the first start do not count as unread.
            self.state["baseline"] = int(time.time() * 1000)
            self.save_state()

    def save_state(self) -> None:
        with self.lock:
            _save(STATE_PATH, self.state)

    def set_config(self, **changes) -> None:
        with self.lock:
            self.config.update(changes)
            _save(CONFIG_PATH, self.config)

    def add_folders(self, names: list[str]) -> list[str]:
        with self.lock:
            known = {name.casefold() for name in self.state["folders"]}
            for name in names:
                name = " ".join(name.split())
                if name and name.casefold() not in known:
                    known.add(name.casefold())
                    self.state["folders"].append(name)
            self.save_state()
            return self.state["folders"]

    def remove_folder(self, name: str) -> None:
        with self.lock:
            self.state["folders"] = [f for f in self.state["folders"] if f != name]
            self.state["assign"] = {
                k: v for k, v in self.state["assign"].items() if v != name
            }
            self.save_state()

    def assign(self, session_id: str, folder: str | None) -> None:
        with self.lock:
            if folder and folder in self.state["folders"]:
                self.state["assign"][session_id] = folder
            else:
                self.state["assign"].pop(session_id, None)
            self.save_state()

    def toss(self, session_id: str, tossed: bool) -> None:
        with self.lock:
            current = set(self.state["tossed"])
            if tossed:
                current.add(session_id)
            else:
                current.discard(session_id)
            self.state["tossed"] = sorted(current)
            self.save_state()

    def mark(self, session_id: str, unread: bool) -> None:
        with self.lock:
            manual = set(self.state["manual_unread"])
            if unread:
                manual.add(session_id)
            else:
                manual.discard(session_id)
                self.state["seen"][session_id] = int(time.time() * 1000)
            self.state["manual_unread"] = sorted(manual)
            self.save_state()

    def is_unread(self, session: dict) -> bool:
        with self.lock:
            if session["id"] in self.state["manual_unread"]:
                return True
            if session["status"] == "working":
                return False
            visited = self.state["seen"].get(session["id"], 0)
            if session["native_unread"] is not None:
                return session["native_unread"] and session["updated_at"] > visited
            seen = max(visited, self.state["baseline"], session["native_seen_at"])
            completed = session.get("completed_reply_at")
            return (session["updated_at"] if completed is None else completed) > seen
