"""Observe Codex lifecycle events without returning permission decisions or context."""

import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

STATE_PATH = Path.home() / '.config/spog/codex_hooks.sqlite'


def _tool_key(event: dict) -> str:
    tool_input = dict(event.get('tool_input') or {})
    tool_input.pop('description', None)
    tool_input.pop('justification', None)
    return hashlib.sha256(json.dumps([event.get('tool_name'), tool_input], sort_keys=True).encode()).hexdigest()


def record(event: dict, path: Path = STATE_PATH) -> None:
    session_id, turn_id = event.get('session_id'), event.get('turn_id')
    if not session_id or event.get('agent_id'):
        return
    name = event.get('hook_event_name')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=0.5)
    try:
        connection.execute('create table if not exists pending (session_id text, turn_id text, tool_key text, reason text, created_at real, primary key (session_id, turn_id, tool_key))')
        if name in ('SessionStart', 'SessionEnd', 'UserPromptSubmit', 'Stop', 'Interrupt', 'PreModelRequest'):
            # A new model request means the preceding synchronous tool calls have returned.
            connection.execute('delete from pending where session_id = ?', (session_id,))
        elif turn_id and name == 'PostToolUse':
            connection.execute('delete from pending where session_id = ? and turn_id = ? and tool_key = ?', (session_id, turn_id, _tool_key(event)))
        elif turn_id:
            reason = ''
            if name == 'PermissionRequest':
                reason = 'Waiting for your approval'
            elif name == 'PreToolUse' and event.get('tool_name', '').split('.')[-1] == 'request_user_input':
                reason = 'Waiting for your answer'
            if reason:
                connection.execute('insert or replace into pending values (?, ?, ?, ?, ?)', (session_id, turn_id, _tool_key(event), reason, time.time()))
        connection.commit()
        os.chmod(path, 0o600)
    finally:
        connection.close()


def pending_reason(session_id: str, turn_id: str, path: Path = STATE_PATH) -> str:
    if not path.exists():
        return ''
    try:
        connection = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=0.2)
        try:
            row = connection.execute('select reason from pending where session_id = ? and turn_id = ? order by created_at desc limit 1', (session_id, turn_id)).fetchone()
            return row[0] if row else ''
        finally:
            connection.close()
    except sqlite3.Error:
        return ''


def main() -> None:
    try:
        record(json.load(sys.stdin))
    except (OSError, ValueError, TypeError, sqlite3.Error):
        # An unavailable dashboard must never block an agent tool or approval.
        pass


if __name__ == '__main__':
    main()
