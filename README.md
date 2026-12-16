# SPOG: Single Pane of Glass for Agent Work

SPOG is a local web app that shows your agent sessions on one page. It covers Claude, Codex,
and ChatGPT desktop. Plugins can add other sources.

## Running

```sh
./spog.sh
```

This starts the server in the background and opens http://127.0.0.1:7764 in your browser.

| Command | Action |
| --- | --- |
| `./spog.sh` | Start the server if needed, then open the page |
| `./spog.sh stop` | Stop the server |
| `./spog.sh restart` | Restart the server and open the page |
| `./spog.sh status` | Say whether the server is running |
| `./spog.sh install` | Run the server at every login, and restart it if it stops |
| `./spog.sh uninstall` | Remove that login setup |

`install` makes a launchd agent at `~/Library/LaunchAgents/local.spog.plist`. launchd is the macOS
service manager.

The server log is in `~/.config/spog/spog.log`. It records the start, each change in the state of a
source, each failed request, and a warning when the server holds too many open files. To run the server in the foreground, use
`python3 -m spog`.

- SPOG needs Python 3.11 or later. It uses no other packages.
- Set `SPOG_PORT` to use a different port.
- The server listens on `127.0.0.1` only.

## What it shows

Each session is a card. A card shows:

- the session title,
- your latest message,
- the start of the latest response,
- a small icon for the source,
- the time since the last activity.

A mark on the left of the title shows the state:

| Mark | Meaning |
| --- | --- |
| Spinner | The agent is working. |
| Blue dot | The agent stopped and you have not visited the session since. |
| Orange dot | The agent needs attention, including failed or interrupted Codex turns. |
| Gray dot | Status is unknown or the source is stale. |

Click a card to open the session in its own app. Click the arrow on a card to expand it. The
expanded card shows the full messages, the working directory, and these actions: open, mark read or
unread, toss, and choose a folder.

Right-click a card for the same actions, plus Expand or Collapse.

SPOG shows sessions with activity in the last 48 hours, plus any session with a live process. Change
the window in Settings.

Use Search to find sessions by title, message, repository, provider, or folder. “Needs me” shows unread sessions and sessions needing attention.

When a source fails, its last known cards remain visible with a stale label. Hidden cards stay hidden across time-window changes and restarts.

Codex desktop status uses the app’s live local IPC snapshot, including pending approval and input requests. SQLite history remains the fallback when the app is unavailable. The IPC adapter is private and may need updating after app changes.

For Codex CLI sessions, install the observer hooks from this repository:

```sh
python3 -m spog.install_codex_hooks
```

Review and trust these hooks with `/hooks` in Codex CLI (or Settings → Hooks in the desktop app), then start or resume the session. The hooks report approval requests and synchronous `request_user_input` calls. They never approve, deny, or change a tool call. Approval indicators clear after the matching tool returns or the next model request begins; a long-running approved command may retain the indicator until then. Async questions are not tracked by these CLI hooks.

Hook records contain session/turn IDs, hashed tool identifiers, and status, not commands or answers. Existing hooks are preserved. Codex cards use native read receipts when available, otherwise completed-response timestamps.

## Folders

- Click "Add folders" and paste a list, one name per line. SPOG ignores names that already exist,
  without regard to letter case.
- Drag a card to a folder to file it. The edge of the card decides the target, not the cursor.
- Press Escape to cancel a drag.
- Remove a folder with the ✕ beside its name. Its sessions become unfiled.

## Black hole

The black hole sits at the top right of the card area.

- Drag a card onto it to hide the card. You can also use "Toss in black hole" on an expanded card.
- Click the black hole to list the hidden cards. Click "Take out" to show a card again.
- A hidden card stays hidden, even when its session has new activity.

## Theme

The theme button in the header switches between the system theme, light, and dark.

## Sources

| Sessions | Source | Opens in |
| --- | --- | --- |
| Claude in a terminal | `~/.claude/sessions`, `~/.claude/projects` | The tmux pane and terminal app |
| Claude desktop | Claude desktop session files | The Claude app |
| Local Codex-backed sessions | `~/.codex/state_5.sqlite`, `~/.codex/thread_history_1.sqlite` | The registered `codex://` app |
| Plugins | `~/.config/spog/providers/*.py` | The link the plugin gives |

Notes:

- SPOG does not show archived Codex threads.
- SPOG shows the sessions that the ChatGPT desktop app runs on this machine. It does not show chats
  that exist only in your ChatGPT account, for example chats from chatgpt.com.

## Plugins

A plugin is a Python file in `~/.config/spog/providers/`. Set `SPOG_PLUGIN_DIR` to use a different
folder. SPOG loads each file at start. A plugin defines:

| Name | Required | Content |
| --- | --- | --- |
| `NAME` | Yes | The provider id |
| `collect(window_hours, now_ms)` | Yes | Returns a `spog.model.ProviderResult` |
| `LABEL` | No | The name on chips and in the footer |
| `HUE` | No | The card color, as an HSL hue from 0 to 360 |
| `ICON` | No | Inline SVG or HTML for the card icon |
| `FILTERS` | No | `{surface: label}`. Each surface gets its own filter chip |
| `OPEN_PREFIXES` | No | URL prefixes that the Open button may open |

Raise no error for an expected outage. Return `ProviderResult(name=NAME, offline=True)` instead.

## How it works

One Python process reads the sources and serves the page.

- It reads local sources every 3 seconds and plugins every 30 seconds.
- The page asks the server for the state every 2 seconds.
- A session is unread when the agent stopped after your last visit. For Claude desktop and plugins that
  report it, SPOG also uses the read state from the app itself.

## Files

| Path | Content |
| --- | --- |
| `~/.config/spog/config.json` | Port and time window |
| `~/.config/spog/state.json` | Folders, read marks, hidden cards |
| `spog/providers/` | One module for each source |
| `spog/server.py` | HTTP server and polling |
| `spog/opener.py` | Opens a session in its app |
| `spog/static/index.html` | The page, including the WebGL effects |

The theme choice and the source filters are saved in the browser, not in these files.
