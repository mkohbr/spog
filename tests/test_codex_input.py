import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spog.codex_hook import pending_reason, record
from spog.install_codex_hooks import install
from spog.model import ATTENTION, IDLE, WORKING
from spog.providers.codex_live import _status


class CodexInputTests(unittest.TestCase):
    def test_async_questions_override_active_until_all_answers_arrive(self):
        questions = {'type': 'agentMessage', 'id': 'call_one', 'questions': [{'title': 'First?'}, {'title': 'Second?'}]}
        turn = {'status': 'inProgress', 'items': [questions]}
        state = {'threadRuntimeStatus': {'type': 'active', 'activeFlags': []}, 'requests': [], 'turnHistory': {'kind': 'canonical', 'history': {'entitiesByKey': {'turn:one': turn}}}}
        self.assertEqual(_status(state), (ATTENTION, 'Waiting for your answer'))
        for index in range(2):
            reply = {'questionItemId': json.dumps(['request_user_input_async', 'call_one', index]), 'answer': 'Yes'}
            text = '<send_user_message_question_reply>\n' + json.dumps([reply]) + '\n</send_user_message_question_reply>'
            turn['items'].append({'type': 'steeringUserMessage', 'status': 'accepted', 'input': [{'type': 'text', 'text': text}]})
            self.assertEqual(_status(state)[0], ATTENTION if index == 0 else WORKING)

    def test_old_questions_and_unaccepted_replies(self):
        turn = {'status': 'completed', 'items': [{'type': 'agentMessage', 'id': 'call_one', 'questions': [{'title': 'Question?'}]}]}
        state = {'threadRuntimeStatus': {'type': 'active', 'activeFlags': []}, 'turns': [turn]}
        self.assertEqual(_status(state)[0], WORKING)
        turn['status'] = 'inProgress'
        reply = {'questionItemId': json.dumps(['request_user_input_async', 'call_one', 0]), 'answer': 'Yes'}
        turn['items'].append({'type': 'steeringUserMessage', 'status': 'pending', 'input': [{'type': 'text', 'text': '<send_user_message_question_reply>' + json.dumps(reply) + '</send_user_message_question_reply>'}]})
        self.assertEqual(_status(state)[0], ATTENTION)
        turn['items'][-1]['status'] = 'accepted'
        self.assertEqual(_status(state)[0], WORKING)

    def test_desktop_wait_flags_override_active_turn(self):
        self.assertEqual(_status({'threadRuntimeStatus': {'type': 'active', 'activeFlags': ['waitingOnApproval']}}), (ATTENTION, 'Waiting for your approval'))
        self.assertEqual(_status({'threadRuntimeStatus': {'type': 'active', 'activeFlags': ['waitingOnUserInput']}}), (ATTENTION, 'Waiting for your answer'))
        self.assertEqual(_status({'threadRuntimeStatus': {'type': 'active', 'activeFlags': []}}), (WORKING, ''))
        self.assertEqual(_status({'threadRuntimeStatus': {'type': 'idle'}}), (IDLE, ''))

    def test_desktop_request_without_runtime_flag(self):
        request = {'method': 'item/tool/requestUserInput'}
        state = {'threadRuntimeStatus': {'type': 'active', 'activeFlags': []}, 'requests': [request]}
        self.assertEqual(_status(state)[0], ATTENTION)
        request['completed'] = True
        self.assertEqual(_status(state)[0], WORKING)

    def test_cli_pending_is_scoped_to_turn_and_matching_tool(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'hooks.sqlite'
            event = {'session_id': 'one', 'turn_id': 'turn', 'tool_name': 'Bash', 'tool_input': {'command': 'sleep 10'}}
            record({**event, 'hook_event_name': 'PermissionRequest'}, path)
            self.assertEqual(pending_reason('one', 'turn', path), 'Waiting for your approval')
            self.assertEqual(pending_reason('one', 'next-turn', path), '')
            record({**event, 'hook_event_name': 'PostToolUse', 'tool_input': {'command': 'pwd'}}, path)
            self.assertTrue(pending_reason('one', 'turn', path))
            record({**event, 'hook_event_name': 'PostToolUse'}, path)
            self.assertEqual(pending_reason('one', 'turn', path), '')
            event.update(tool_name='request_user_input', tool_input={'questions': []})
            record({**event, 'hook_event_name': 'PreToolUse'}, path)
            self.assertEqual(pending_reason('one', 'turn', path), 'Waiting for your answer')
            record({**event, 'hook_event_name': 'Interrupt'}, path)
            self.assertEqual(pending_reason('one', 'turn', path), '')

    def test_hook_install_preserves_existing_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'hooks.json'
            existing = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'existing-hook'}]}]}}
            path.write_text(json.dumps(existing))
            with patch.dict('os.environ', {'CODEX_HOME': directory}):
                install()
                first = path.read_text()
                install()
            self.assertEqual(path.read_text(), first)
            self.assertEqual(json.loads(first)['hooks']['Stop'][0], existing['hooks']['Stop'][0])
