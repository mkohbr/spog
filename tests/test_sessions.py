import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spog import store
from spog.model import ATTENTION, IDLE, UNKNOWN, WORKING, ProviderResult, Session
from spog.providers.codex import STALE_TURN_MS, _turn_status
from spog.server import Hub


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        for name, value in {
            'CONFIG_DIR': self.directory.name,
            'STATE_PATH': str(Path(self.directory.name) / 'state.json'),
            'CONFIG_PATH': str(Path(self.directory.name) / 'config.json'),
        }.items():
            patcher = patch.object(store, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = store.Store()

    def test_turn_outcomes_and_stale_work(self):
        for native, expected in [('completed', IDLE), ('failed', ATTENTION), ('interrupted', ATTENTION), ('inProgress', WORKING), ('futureStatus', UNKNOWN)]:
            with self.subTest(native=native):
                self.assertEqual(_turn_status({'status': native, 'started_at': 1}, 1000, 2000)[0], expected)
        self.assertEqual(_turn_status({'status': 'inProgress', 'started_at': 1}, 1000, STALE_TURN_MS + 1001)[0], UNKNOWN)

    def test_failure_keeps_cards_until_successful_refresh(self):
        hub = Hub(self.store)
        session = Session(id='codex:one', provider='codex', surface='terminal', title='One')
        hub._run('codex', lambda: ProviderResult(name='codex', sessions=[session]))
        for result in [ProviderResult(name='codex', ok=False), ProviderResult(name='codex', offline=True)]:
            hub._run('codex', lambda: result)
            snapshot = hub.snapshot()
            self.assertEqual([row['id'] for row in snapshot['sessions']], ['codex:one'])
            self.assertTrue(snapshot['sessions'][0]['stale'])
        hub._run('codex', lambda: ProviderResult(name='codex'))
        self.assertEqual(hub.snapshot()['sessions'], [])

    def test_toss_survives_absence_and_restart(self):
        self.store.toss('codex:one', True)
        hub = Hub(self.store)
        hub._run('codex', lambda: ProviderResult(name='codex'))
        reloaded = store.Store()
        self.assertEqual(reloaded.state['tossed'], ['codex:one'])
        reloaded.toss('codex:one', False)
        self.assertEqual(store.Store().state['tossed'], [])

    def test_metadata_activity_does_not_mark_response_unread(self):
        baseline = self.store.state['baseline']
        session = Session(id='codex:one', provider='codex', surface='terminal', title='One', updated_at=baseline + 1000, completed_reply_at=baseline - 1000).to_dict()
        self.assertFalse(self.store.is_unread(session))
        session['completed_reply_at'] = baseline + 1000
        self.assertTrue(self.store.is_unread(session))
        session['native_unread'] = False
        self.assertFalse(self.store.is_unread(session))
