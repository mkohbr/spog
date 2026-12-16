import json
import logging
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from spog import opener, plugins
from spog.model import ProviderResult
from spog.providers import claude, codex
from spog.store import Store

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
ICONS = ("/icons/claude.png", "/icons/chatgpt.png")
LOCAL_POLL_SECONDS = 3
REMOTE_POLL_SECONDS = 30
# A process started by launchd may hold only 256 open files.
OPEN_FILES_WARNING = 150

log = logging.getLogger("spog")


def _describe(result: ProviderResult | None) -> str:
    if result is None:
        return "not started"
    if result.offline:
        return "offline"
    return "ok" if result.ok else f"error: {result.message}"


class Hub:
    def __init__(self, store: Store):
        self.store = store
        self.plugins = plugins.load()
        self.plugin_info = {m.NAME: plugins.describe(m) for m in self.plugins}
        for module in self.plugins:
            opener.allow(getattr(module, "OPEN_PREFIXES", ()))
        self.results: dict[str, ProviderResult] = {}
        self.lock = threading.Lock()
        self.remote_wake = threading.Event()
        self.open_files_high = False

    def _run(self, name: str, collect) -> None:
        try:
            result = collect()
        except Exception as err:  # noqa: BLE001 - one broken provider must not stop the others
            log.exception("%s: collect failed", name)
            result = ProviderResult(
                name=name, ok=False, message=f"{type(err).__name__}: {err}"
            )
        with self.lock:
            previous = self.results.get(name)
            if previous and (not result.ok or result.offline):
                result.sessions = previous.sessions
            self.results[name] = result
        before, after = _describe(previous), _describe(result)
        if before != after:
            log.log(
                logging.INFO if result.ok else logging.WARNING,
                "%s: %s -> %s",
                name,
                before,
                after,
            )

    def _check_open_files(self) -> None:
        count = len(os.listdir("/dev/fd"))
        high = count > OPEN_FILES_WARNING
        if high and not self.open_files_high:
            log.warning(
                "%d files are open (warning level %d)", count, OPEN_FILES_WARNING
            )
        elif self.open_files_high and not high:
            log.info("open files are back to %d", count)
        self.open_files_high = high

    def poll_local(self) -> None:
        while True:
            hours = self.store.config["window_hours"]
            self._run("claude", lambda: claude.collect(hours))
            self._run("codex", lambda: codex.collect(hours))
            self._check_open_files()
            time.sleep(LOCAL_POLL_SECONDS)

    def poll_remote(self) -> None:
        while True:
            hours = self.store.config["window_hours"]
            for module in self.plugins:
                self._run(
                    module.NAME,
                    lambda: module.collect(hours, int(time.time() * 1000)),
                )
            self.remote_wake.wait(REMOTE_POLL_SECONDS)
            self.remote_wake.clear()

    def snapshot(self) -> dict:
        with self.lock:
            results = list(self.results.values())
        state = self.store.state
        sessions = []
        for result in results:
            for session in result.sessions:
                row = session.to_dict()
                row["stale"] = not result.ok or result.offline
                row["unread"] = self.store.is_unread(row)
                row["folder"] = state["assign"].get(row["id"])
                row["tossed"] = row["id"] in state["tossed"]
                sessions.append(row)
        return {
            "now": int(time.time() * 1000),
            "sessions": sessions,
            "folders": state["folders"],
            "providers": [
                {
                    "name": r.name,
                    "ok": r.ok,
                    "offline": r.offline,
                    "message": r.message,
                    "count": len(r.sessions),
                }
                for r in results
            ],
            "plugins": self.plugin_info,
            "config": {"window_hours": self.store.config["window_hours"]},
        }

    def find(self, session_id: str) -> dict | None:
        with self.lock:
            for result in self.results.values():
                for session in result.sessions:
                    if session.id == session_id:
                        return session.to_dict()
        return None


def make_handler(hub: Hub, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{host}" for host in allowed_hosts}
    store = hub.store

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(
            self, code: int, body: bytes, content_type: str, cache: bool = False
        ) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload: dict, code: int = 200) -> None:
            self._send(code, json.dumps(payload).encode(), "application/json")

        def _trusted(self) -> bool:
            # Blocks DNS-rebinding and cross-site requests from other pages in the browser.
            if self.headers.get("Host") not in allowed_hosts:
                return False
            origin = self.headers.get("Origin")
            return origin is None or origin in allowed_origins

        def do_GET(self):
            if not self._trusted():
                return self._json({"error": "forbidden"}, 403)
            if self.path == "/api/state":
                return self._json(hub.snapshot())
            if self.path in ICONS:
                with open(os.path.join(STATIC_DIR, self.path.lstrip("/")), "rb") as fh:
                    return self._send(200, fh.read(), "image/png", cache=True)
            if self.path in ("/", "/index.html"):
                with open(os.path.join(STATIC_DIR, "index.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            if not self._trusted():
                return self._json({"error": "forbidden"}, 403)
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json({"error": "bad json"}, 400)
            message = ""
            if self.path == "/api/open":
                session = hub.find(body.get("id", ""))
                if not session:
                    return self._json({"error": "unknown session"}, 404)
                message = opener.open_session(session)
                if not message:
                    store.mark(session["id"], unread=False)
            elif self.path == "/api/toss":
                store.toss(body["id"], tossed=bool(body.get("tossed")))
            elif self.path == "/api/mark":
                store.mark(body["id"], unread=bool(body.get("unread")))
            elif self.path == "/api/folders/add":
                store.add_folders(body.get("names") or [])
            elif self.path == "/api/folders/remove":
                store.remove_folder(body.get("name", ""))
            elif self.path == "/api/assign":
                store.assign(body["id"], body.get("folder"))
            elif self.path == "/api/config":
                changes = {}
                if "window_hours" in body:
                    changes["window_hours"] = max(
                        1.0, min(float(body["window_hours"]), 24 * 90)
                    )
                store.set_config(**changes)
                hub.remote_wake.set()
            else:
                return self._json({"error": "not found"}, 404)
            self._json({"message": message, **hub.snapshot()})

    return Handler


class Server(ThreadingHTTPServer):
    def get_request(self):
        try:
            return super().get_request()
        except OSError as err:
            # The base class drops this error silently, and the client only sees a reset.
            log.error("cannot accept a connection: %s", err)
            raise

    def handle_error(self, request, client_address):
        err = sys.exception()
        if isinstance(err, (BrokenPipeError, ConnectionResetError)):
            return
        log.error("request failed", exc_info=err)


def serve() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    store = Store()
    hub = Hub(store)
    port = int(os.environ.get("SPOG_PORT") or store.config["port"])
    threading.Thread(target=hub.poll_local, daemon=True).start()
    threading.Thread(target=hub.poll_remote, daemon=True).start()
    server = Server(("127.0.0.1", port), make_handler(hub, port))
    log.info("SPOG is running at http://127.0.0.1:%d", port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
