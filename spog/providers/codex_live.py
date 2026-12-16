"""Read-only desktop IPC adapter. This private protocol may change between releases."""

import json
import os
import socket
import struct
import time

from spog.model import ATTENTION, IDLE, UNKNOWN, WORKING

_SOCKET_PATH = os.path.expanduser('~/.codex/ipc/ipc.sock')
_MAX_FRAME = 32 * 1024 * 1024


def _send(connection: socket.socket, message: dict) -> None:
    payload = json.dumps(message).encode()
    connection.sendall(struct.pack('<I', len(payload)) + payload)


def _read(connection: socket.socket, deadline: float) -> dict:
    def exact(count: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < count:
            connection.settimeout(max(0.001, deadline - time.monotonic()))
            chunk = connection.recv(count - len(chunks))
            if not chunk:
                raise EOFError('Codex IPC closed')
            chunks.extend(chunk)
        return bytes(chunks)

    length = struct.unpack('<I', exact(4))[0]
    if not 0 < length <= _MAX_FRAME:
        raise ValueError('Invalid Codex IPC frame size')
    message = json.loads(exact(length))
    if not isinstance(message, dict):
        raise ValueError('Invalid Codex IPC message')
    return message


def _has_unanswered_questions(state: dict) -> bool:
    history = state.get('turnHistory') or {}
    if history.get('kind') == 'canonical':
        turns = history.get('history', {}).get('entitiesByKey', {}).values()
    else:
        turns = state.get('turns', [])
    for turn in turns:
        # Match Codex's attention state: questions from finished/interrupted turns
        # must not leave a chat permanently marked as needing input.
        if turn.get('status') != 'inProgress':
            continue
        questions = set()
        answered = set()
        for item in turn.get('items', []):
            if item.get('type') == 'agentMessage':
                for index, _ in enumerate(item.get('questions') or []):
                    questions.add(('request_user_input_async', item['id'], index))
                continue
            if item.get('type') == 'userMessage':
                content = item.get('content', [])
            elif item.get('type') == 'steeringUserMessage' and item.get('status') == 'accepted':
                content = item.get('input', [])
            else:
                continue
            text = '\n'.join(part.get('text', '') for part in content if part.get('type') == 'text').strip()
            opening = '<send_user_message_question_reply>'
            closing = '</send_user_message_question_reply>'
            if not (text.startswith(opening) and text.endswith(closing)):
                continue
            try:
                replies = json.loads(text[len(opening):-len(closing)])
                if isinstance(replies, dict):
                    replies = [replies]
                for reply in replies:
                    identity = json.loads(reply['questionItemId'])
                    if isinstance(identity, list) and len(identity) == 3 and isinstance(identity[0], str) and isinstance(identity[1], str) and isinstance(identity[2], int):
                        answered.add(tuple(identity))
            except (ValueError, KeyError, TypeError):
                continue
        if questions - answered:
            return True
    return False


def _status(state: dict) -> tuple[str, str] | None:
    if _has_unanswered_questions(state):
        return ATTENTION, 'Waiting for your answer'
    runtime = state.get('threadRuntimeStatus') or {}
    flags = runtime.get('activeFlags') or []
    if 'waitingOnUserInput' in flags:
        return ATTENTION, 'Waiting for your answer'
    if 'waitingOnApproval' in flags:
        return ATTENTION, 'Waiting for your approval'
    for request in state.get('requests', []):
        if request.get('completed'):
            continue
        method = request.get('method', '')
        if method in ('item/commandExecution/requestApproval', 'item/fileChange/requestApproval', 'item/permissions/requestApproval', 'mcpServer/elicitation/request'):
            return ATTENTION, 'Waiting for your approval'
        if method in ('item/tool/requestUserInput', 'item/tool/requestOptionPicker'):
            return ATTENTION, 'Waiting for your answer'
    if runtime.get('type') == 'active':
        return WORKING, ''
    if runtime.get('type') == 'idle':
        return IDLE, ''
    if runtime.get('type') == 'systemError':
        return UNKNOWN, 'Codex reports a system error'
    return None


def collect(thread_ids: list[str]) -> dict[str, tuple[str, str]]:
    if not thread_ids or not os.path.exists(_SOCKET_PATH):
        return {}
    result = {}
    pending = set(thread_ids)
    deadline = time.monotonic() + 1.5
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(1)
            connection.connect(_SOCKET_PATH)
            _send(connection, dict(type='request', requestId='spog-init', sourceClientId='initializing-client', version=0, method='initialize', params={'clientType': 'spog'}))
            while True:
                message = _read(connection, deadline)
                if message.get('requestId') == 'spog-init':
                    if message.get('resultType') != 'success':
                        return {}
                    client_id = message['result']['clientId']
                    break
            for thread_id in thread_ids:
                _send(connection, dict(type='broadcast', sourceClientId=client_id, version=1, method='thread-stream-following-changed', params={'conversationId': thread_id, 'hostId': 'local', 'following': True}))
            while pending and time.monotonic() < deadline:
                message = _read(connection, deadline)
                if message.get('method') != 'thread-stream-state-changed' or message.get('version') != 11:
                    continue
                params = message.get('params', {})
                thread_id = params.get('conversationId')
                change = params.get('change', {})
                if params.get('hostId') != 'local' or thread_id not in pending or change.get('type') != 'snapshot':
                    continue
                pending.remove(thread_id)
                status = _status(change.get('conversationState', {}))
                if status:
                    result[thread_id] = status
    except (OSError, EOFError, ValueError, KeyError):
        # Local history still works when the desktop app is closed or changes protocol.
        pass
    return result
