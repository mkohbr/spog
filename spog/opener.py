import subprocess


# A link that starts any other way is refused. Some app links can start work, not only show a page.
_allowed_prefixes = (
    "claude://code/continue?session=",
    "codex://threads/",
)


def allow(prefixes: tuple[str, ...]) -> None:
    global _allowed_prefixes
    _allowed_prefixes += tuple(prefixes)


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=5)


def _owning_app(pid: int) -> str | None:
    """Walks up the process tree to the .app bundle that hosts the process."""
    for _ in range(25):
        result = _run(["ps", "-o", "ppid=,comm=", "-p", str(pid)])
        if result.returncode != 0 or not result.stdout.strip():
            return None
        ppid, _, command = result.stdout.strip().partition(" ")
        if ".app/" in command:
            return command.split(".app/")[0] + ".app"
        pid = int(ppid)
        if pid <= 1:
            return None
    return None


def _open_terminal(pid: int | None, tmux: str | None) -> str:
    host_pid = pid
    if tmux:
        session, _, rest = tmux.partition(":")
        window, _, pane = rest.partition(".")
        _run(["tmux", "select-window", "-t", window])
        _run(["tmux", "select-pane", "-t", pane])
        _run(["tmux", "switch-client", "-t", session])
        clients = _run(["tmux", "list-clients", "-t", session, "-F", "#{client_pid}"])
        first = clients.stdout.split()
        host_pid = int(first[0]) if first else None
    app = _owning_app(host_pid) if host_pid else None
    if not app:
        return "Selected the pane, but found no terminal window to bring forward."
    _run(["open", app])
    return ""


def open_session(session: dict) -> str:
    """Returns an empty string on success, or a message for the user."""
    spec = session.get("open") or {}
    kind = spec.get("kind")
    if kind == "terminal":
        return _open_terminal(spec.get("pid"), spec.get("tmux"))
    url = spec.get("url", "")
    if not url.startswith(_allowed_prefixes):
        return "This session has no link."
    result = _run(["open", url])
    return result.stderr.strip() if result.returncode else ""
