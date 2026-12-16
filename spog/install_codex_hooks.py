"""Install observer hooks, preserving other Codex hooks and their trust settings."""

import json
import os
import shlex
import sys
from pathlib import Path

_EVENTS = {
    'SessionStart': 'SPOG: reset status when a session starts',
    'SessionEnd': 'SPOG: clear status when a session ends',
    'UserPromptSubmit': 'SPOG: clear status for a new prompt',
    'PreToolUse': 'SPOG: mark waiting for your answer',
    'PermissionRequest': 'SPOG: mark waiting for your approval',
    'PostToolUse': 'SPOG: clear the completed tool request',
    'PreModelRequest': 'SPOG: clear status when the model resumes',
    'Stop': 'SPOG: clear status when the turn finishes',
    'Interrupt': 'SPOG: clear status when interrupted',
}


def install() -> None:
    script = Path(__file__).with_name('codex_hook.py').resolve()
    command = shlex.join([sys.executable, str(script)])
    path = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'hooks.json'
    document = json.loads(path.read_text()) if path.exists() else {}
    hooks = document.setdefault('hooks', {})
    for name, label in _EVENTS.items():
        groups = hooks.setdefault(name, [])
        existing = [handler for group in groups for handler in group.get('hooks', []) if handler.get('command') == command]
        for handler in existing:
            handler['statusMessage'] = label
        if not existing:
            group = {'hooks': [{'type': 'command', 'command': command, 'timeout': 1, 'statusMessage': label}]}
            if name == 'PreToolUse':
                group['matcher'] = '(^|\\.)request_user_input$'
            groups.append(group)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_suffix('.json.spog-backup')
        if not backup.exists():
            backup.write_bytes(path.read_bytes())
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(document, indent=2) + '\n')
    temporary.chmod(0o600)
    temporary.replace(path)
    print(f'Installed SPOG observer hooks in {path}. Review and trust them with /hooks in Codex CLI or Settings > Hooks in the desktop app.')


if __name__ == '__main__':
    install()
