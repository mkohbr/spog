import glob
import json
import os
import re
import time
import urllib.parse
from datetime import datetime

from spog.model import ATTENTION, IDLE, WORKING, ProviderResult, Session, clip

CLAUDE_DIR = os.path.expanduser("~/.claude")
DESKTOP_DIR = os.path.expanduser(
    "~/Library/Application Support/Claude/claude-code-sessions"
)

# Harness-injected user turns start with one of these tags.
_NOISE_PREFIXES = (
    "<command-",
    "<local-command",
    "<system-reminder",
    "<task-notification",
    "<bash-",
    "<user-prompt-submit-hook",
    "[Request interrupted",
    "Caveat:",
)

_WRAPPER_TAG = re.compile(r"</?scheduled-task[^>]*>")

_transcript_paths: dict[str, str] = {}
_transcript_cache: dict[str, tuple[float, int, dict]] = {}
_desktop_cache: dict[str, tuple[float, dict]] = {}


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _transcript_path(session_id: str, cwd: str) -> str | None:
    cached = _transcript_paths.get(session_id)
    if cached and os.path.exists(cached):
        return cached
    encoded = "".join(c if c.isalnum() else "-" for c in cwd)
    path = os.path.join(CLAUDE_DIR, "projects", encoded, f"{session_id}.jsonl")
    if not os.path.exists(path):
        matches = glob.glob(
            os.path.join(CLAUDE_DIR, "projects", "*", f"{session_id}.jsonl")
        )
        if not matches:
            return None
        path = matches[0]
    _transcript_paths[session_id] = path
    return path


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = [
        block.get("text", "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "\n".join(p for p in parts if p)


def _iso_ms(value: str | None) -> int:
    if not value:
        return 0
    try:
        return int(
            datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000
        )
    except ValueError:
        return 0


def _scan_tail(path: str, size: int, window: int) -> dict:
    out = {"last_user": "", "last_reply": "", "reply_at": 0, "user_at": 0, "title": ""}
    with open(path, "rb") as fh:
        fh.seek(max(0, size - window))
        chunk = fh.read()
    lines = chunk.split(b"\n")
    if size > window:
        lines = lines[1:]
    for raw in reversed(lines):
        if out["last_user"] and out["last_reply"] and out["title"]:
            break
        # The transcript also holds very large request blobs. Skip them before parsing.
        if not raw or raw.startswith(b'{"type":"api-request'):
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        kind = entry.get("type")
        if kind == "ai-title" and not out["title"]:
            out["title"] = entry.get("aiTitle", "")
        elif entry.get("isSidechain") or entry.get("isMeta"):
            continue
        elif kind == "assistant" and not out["last_reply"]:
            text = _text_of(entry.get("message", {}).get("content")).strip()
            if text:
                out["last_reply"] = text
                out["reply_at"] = _iso_ms(entry.get("timestamp"))
        elif kind == "user" and not out["last_user"]:
            text = _text_of(entry.get("message", {}).get("content")).strip()
            if text and not text.startswith(_NOISE_PREFIXES):
                out["last_user"] = _WRAPPER_TAG.sub("", text).strip() or text
                out["user_at"] = _iso_ms(entry.get("timestamp"))
    return out


def _transcript_info(session_id: str, cwd: str) -> dict:
    path = _transcript_path(session_id, cwd)
    if not path:
        return {}
    stat = os.stat(path)
    cached = _transcript_cache.get(path)
    if cached and cached[0] == stat.st_mtime and cached[1] == stat.st_size:
        return cached[2]
    info = _scan_tail(path, stat.st_size, 512 * 1024)
    if stat.st_size > 512 * 1024 and not (info["last_user"] and info["last_reply"]):
        info = _scan_tail(path, stat.st_size, 8 * 1024 * 1024)
    info["mtime"] = int(stat.st_mtime * 1000)
    _transcript_cache[path] = (stat.st_mtime, stat.st_size, info)
    return info


def _live_sessions() -> dict[str, dict]:
    live = {}
    for path in glob.glob(os.path.join(CLAUDE_DIR, "sessions", "*.json")):
        try:
            with open(path) as fh:
                record = json.load(fh)
        except (OSError, ValueError):
            continue
        if record.get("sessionId") and _pid_alive(record.get("pid", -1)):
            live[record["sessionId"]] = record
    return live


_DESKTOP_KEYS = (
    "sessionId",
    "cliSessionId",
    "cwd",
    "title",
    "model",
    "isArchived",
    "createdAt",
    "lastActivityAt",
    "lastFocusedAt",
    "postTurnSummary",
    "lastAssistantUuid",
    "interruptedAwaitingPerson",
)


def _desktop_sessions(cutoff_ms: int, live_ids: set[str]) -> dict[str, dict]:
    desktop = {}
    for path in glob.glob(os.path.join(DESKTOP_DIR, "*", "*", "local_*.json")):
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            continue
        cached = _desktop_cache.get(path)
        if cached and cached[0] == mtime:
            record = cached[1]
        else:
            try:
                with open(path) as fh:
                    full = json.load(fh)
            except (OSError, ValueError):
                continue
            record = {k: full.get(k) for k in _DESKTOP_KEYS}
            _desktop_cache[path] = (mtime, record)
        cli_id = record.get("cliSessionId")
        if not cli_id or record.get("isArchived"):
            continue
        if (record.get("lastActivityAt") or 0) < cutoff_ms and cli_id not in live_ids:
            continue
        desktop[cli_id] = record
    return desktop


def collect(window_hours: float) -> ProviderResult:
    cutoff_ms = int((time.time() - window_hours * 3600) * 1000)
    live = _live_sessions()
    desktop = _desktop_sessions(cutoff_ms, set(live))
    sessions = []
    for session_id in set(live) | set(desktop):
        proc = live.get(session_id, {})
        app = desktop.get(session_id, {})
        is_desktop = bool(app) or proc.get("entrypoint") == "claude-desktop"
        cwd = proc.get("cwd") or app.get("cwd") or ""
        info = _transcript_info(session_id, cwd)

        status, reason = IDLE, ""
        proc_status = (proc.get("status") or "").lower()
        summary = app.get("postTurnSummary") or {}
        if proc.get("waitingFor") or proc_status.startswith("wait"):
            status, reason = ATTENTION, str(proc.get("waitingFor") or "Waiting for you")
        elif proc_status == "busy":
            status = WORKING
        elif app.get("interruptedAwaitingPerson"):
            status, reason = ATTENTION, "Waiting for you"
        elif summary.get("needs_action") and summary.get("summarizes_uuid") == app.get(
            "lastAssistantUuid"
        ):
            status, reason = ATTENTION, summary["needs_action"]

        updated = max(
            info.get("reply_at", 0),
            info.get("user_at", 0),
            app.get("lastActivityAt") or 0,
        )
        if not updated:
            updated = proc.get("statusUpdatedAt") or proc.get("startedAt") or 0
        title = (
            app.get("title")
            or proc.get("name")
            or info.get("title")
            or os.path.basename(cwd)
        )
        if proc.get("nameSource") == "derived" and info.get("title"):
            title = app.get("title") or info["title"]

        if is_desktop:
            target = urllib.parse.quote(app.get("sessionId") or session_id, safe="")
            opener = {"kind": "url", "url": f"claude://code/continue?session={target}"}
        else:
            opener = {
                "kind": "terminal",
                "pid": proc.get("pid"),
                "tmux": proc.get("tmux"),
            }

        sessions.append(
            Session(
                id=f"claude:{session_id}",
                provider="claude",
                surface="desktop" if is_desktop else "terminal",
                title=clip(title, 120),
                status=status,
                last_user=clip(info.get("last_user", ""), 2000),
                last_reply=clip(info.get("last_reply", ""), 2000),
                updated_at=updated,
                native_seen_at=app.get("lastFocusedAt") or 0,
                attention_reason=clip(reason, 300),
                cwd=cwd,
                detail={
                    "model": app.get("model"),
                    "pid": proc.get("pid"),
                    "tmux": proc.get("tmux"),
                    "process": "running" if proc else "not running",
                    "summary": summary.get("status_detail"),
                },
                open=opener,
            )
        )
    return ProviderResult(name="claude", sessions=sessions)
