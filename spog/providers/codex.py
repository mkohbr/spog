import json
import os
import sqlite3
import time
import urllib.parse

from spog.codex_hook import pending_reason
from spog.providers import codex_live

from spog.model import ATTENTION, IDLE, UNKNOWN, WORKING, ProviderResult, Session, clip

CODEX_DIR = os.path.expanduser("~/.codex")
STATE_DB = os.path.join(CODEX_DIR, "state_5.sqlite")
HISTORY_DB = os.path.join(CODEX_DIR, "thread_history_1.sqlite")

# Old activity is insufficient evidence that a turn is still running.
STALE_TURN_MS = 6 * 3600 * 1000


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    return conn


def _user_text(item: dict) -> str:
    text = "\n".join(
        part.get("text", "")
        for part in item.get("content", [])
        if part.get("type") == "text"
    )
    # ChatGPT handoffs put the real request after a block of quoted context.
    marker = "## My request:"
    if marker in text:
        text = text.rsplit(marker, 1)[1]
    return text.strip()


def _last_item(
    history: sqlite3.Connection, thread_id: str, item_type: str
) -> tuple[dict, int]:
    row = history.execute(
        "select item_json, created_at_ms from thread_items "
        "where thread_id = ? and item_type = ? order by rollout_ordinal desc limit 1",
        (thread_id, item_type),
    ).fetchone()
    if not row:
        return {}, 0
    try:
        return json.loads(row["item_json"]), row["created_at_ms"] or 0
    except ValueError:
        return {}, 0


def _turn_status(turn: dict, updated_ms: int, now_ms: int) -> tuple[str, str]:
    status = turn["status"]
    if status == "completed":
        return IDLE, ""
    if status in ("failed", "interrupted"):
        return ATTENTION, "Turn failed" if status == "failed" else "Turn interrupted"
    if status == "inProgress":
        started_ms = (turn.get("started_at") or 0) * 1000
        if now_ms - max(started_ms, updated_ms) >= STALE_TURN_MS:
            return UNKNOWN, "No recent activity; the turn may have stopped"
        return WORKING, "Turn in progress; live input status unavailable. Enable SPOG Codex hooks for CLI sessions."
    return UNKNOWN, f"Unrecognized turn status: {status}"


def collect(window_hours: float) -> ProviderResult:
    if not os.path.exists(STATE_DB):
        return ProviderResult(name="codex", ok=False, message="No Codex data found")
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - int(window_hours * 3600 * 1000)
    state = history = None
    try:
        state = _connect(STATE_DB)
        history = _connect(HISTORY_DB) if os.path.exists(HISTORY_DB) else None
        if history is None:
            return ProviderResult(name="codex", ok=False, message="Codex history database unavailable")
        required = {
            "threads": {"id", "title", "name", "cwd", "source", "model", "first_user_message", "updated_at_ms", "updated_at", "archived", "thread_source", "originator"},
        }
        for table, columns in required.items():
            available = {row["name"] for row in state.execute(f"pragma table_info({table})")}
            if missing := columns - available:
                return ProviderResult(name="codex", ok=False, message=f"Unsupported Codex schema: {table} missing {', '.join(sorted(missing))}")
        for table, columns in {
            "thread_turns": {"thread_id", "turn_id", "status", "started_at", "completed_at", "final_agent_item_id", "rollout_ordinal"},
            "thread_items": {"thread_id", "turn_id", "item_id", "item_json", "created_at_ms", "item_type", "rollout_ordinal"},
        }.items():
            available = {row["name"] for row in history.execute(f"pragma table_info({table})")}
            if missing := columns - available:
                return ProviderResult(name="codex", ok=False, message=f"Unsupported Codex schema: {table} missing {', '.join(sorted(missing))}")
        receipt_columns = {row["name"] for row in state.execute("pragma table_info(thread_read_receipts)")}
        rows = state.execute(
            "select id, title, name, cwd, source, originator, model, first_user_message, "
            "coalesce(updated_at_ms, updated_at * 1000) as updated_ms "
            "from threads where archived = 0 and source in ('cli', 'vscode') "
            "and coalesce(thread_source, 'user') in ('user', 'chatgpt_handoff') "
            "and coalesce(updated_at_ms, updated_at * 1000) >= ?",
            (cutoff_ms,),
        ).fetchall()
        live = codex_live.collect([row["id"] for row in rows if row["source"] != "cli"])
        sessions = []
        for row in rows:
            last_user, last_reply, status, updated = "", "", IDLE, row["updated_ms"]
            reason = ""
            completed_reply_at = 0
            native_unread = None
            if history:
                user_item, _ = _last_item(history, row["id"], "userMessage")
                reply_item, reply_at = _last_item(history, row["id"], "agentMessage")
                last_user = _user_text(user_item)
                last_reply = reply_item.get("text", "")
                turn = history.execute(
                    "select turn_id, status, started_at from thread_turns where thread_id = ? "
                    "order by rollout_ordinal desc limit 1",
                    (row["id"],),
                ).fetchone()
                if turn:
                    status, reason = _turn_status(dict(turn), updated, now_ms)
                    if turn["status"] == "inProgress":
                        if hook_reason := pending_reason(row["id"], turn["turn_id"]):
                            status, reason = ATTENTION, hook_reason
                    if row["id"] in live:
                        live_status, live_reason = live[row["id"]]
                        if live_status != IDLE or turn["status"] not in ("failed", "interrupted"):
                            status, reason = live_status, live_reason
                else:
                    status, reason = UNKNOWN, "No recorded turn status"
                completed = history.execute(
                    "select max(coalesce(turns.completed_at * 1000, items.created_at_ms)) "
                    "from thread_turns as turns join thread_items as items "
                    "on items.thread_id = turns.thread_id and items.turn_id = turns.turn_id "
                    "and items.item_id = turns.final_agent_item_id "
                    "where turns.thread_id = ? and turns.status = 'completed'",
                    (row["id"],),
                ).fetchone()
                completed_reply_at = completed[0] or 0
                updated = max(updated, reply_at)
            if {"thread_id", "first_unread_turn"} <= receipt_columns:
                receipt = state.execute("select first_unread_turn from thread_read_receipts where thread_id = ?", (row["id"],)).fetchone()
                if receipt:
                    native_unread = receipt[0] is not None
            is_cli = row["source"] == "cli"
            title = row["name"] or _user_text(
                {"content": [{"type": "text", "text": row["title"] or ""}]}
            )
            sessions.append(
                Session(
                    id=f"codex:{row['id']}",
                    provider="codex",
                    surface="terminal" if is_cli else (row["originator"] or "unknown"),
                    title=clip(title or last_user or "Untitled", 120),
                    status=status,
                    status_reason=reason,
                    attention_reason=reason if status == ATTENTION else "",
                    completed_reply_at=completed_reply_at,
                    native_unread=native_unread,
                    last_user=clip(last_user or row["first_user_message"], 2000),
                    last_reply=clip(last_reply, 2000),
                    updated_at=updated,
                    cwd=row["cwd"] or "",
                    detail={"model": row["model"]},
                    open={"kind": "url", "url": f"codex://threads/{urllib.parse.quote(row['id'], safe='')}"},
                )
            )
        return ProviderResult(name="codex", sessions=sessions)
    except sqlite3.Error as err:
        return ProviderResult(
            name="codex", ok=False, message=f"Codex database error: {err}"
        )
    finally:
        # Python does not close a connection when the variable goes away.
        for conn in (state, history):
            if conn is not None:
                conn.close()
