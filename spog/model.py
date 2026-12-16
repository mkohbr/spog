from dataclasses import asdict, dataclass, field

WORKING = "working"
IDLE = "idle"
ATTENTION = "attention"
UNKNOWN = "unknown"


@dataclass
class Session:
    id: str
    provider: str
    surface: str
    title: str
    status: str = IDLE
    last_user: str = ""
    last_reply: str = ""
    updated_at: int = 0
    completed_reply_at: int | None = None
    status_reason: str = ""
    # Time the user last looked at the session in its own app, when the app records it.
    native_seen_at: int = 0
    # Unread flag from the app itself. None means the app does not report one.
    native_unread: bool | None = None
    attention_reason: str = ""
    cwd: str = ""
    detail: dict = field(default_factory=dict)
    open: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ProviderResult:
    name: str
    sessions: list[Session] = field(default_factory=list)
    ok: bool = True
    # The source cannot be reached. This is expected, for example with a VPN off.
    offline: bool = False
    message: str = ""


def clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
