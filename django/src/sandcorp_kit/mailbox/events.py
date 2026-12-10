"""메일함 사건 이름(spec/events.md 「메일함 사건」) — payload 는 연결 id·이유 코드뿐이다."""

from sandcorp_kit.core.events import declare_event

CONNECTION_INVALIDATED = declare_event("mailbox.connection.invalidated")
