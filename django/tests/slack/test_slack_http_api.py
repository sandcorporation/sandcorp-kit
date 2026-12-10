"""Slack `http` 어댑터 — 가짜 HTTP(`FakeHttp`) 위에서 `API_BASE` 뿌리·토큰 범위·`ok:false` 갈래.

비밀은 문서 예시 모양의 가짜 값이다. 네트워크·DB·잠자기 없이 돈다.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import override_settings

from sandcorp_kit.core.errors import KitConfigError, NotPermitted, Rejected, Transient
from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.slack.checks import check_api_base
from sandcorp_kit.slack.conf import DEFAULT_API_BASE
from sandcorp_kit.slack.web_api import SlackHttpApi
from tests.fake_http import Answer, FakeHttp, Seen
from tests.slack_helpers import RESPONSE_URL

TOKEN = "xoxb-fake-token-1"
SECRET = "fake-client-secret"
OPTIONS = {"CLIENT_ID": "111.222", "CLIENT_SECRET": SECRET}
ACCOUNT = AccountRef("slack.api", "http", "default", "A0APP")


def ok(**body: object) -> Answer:
    return Answer(200, json.dumps({"ok": True, **body}).encode())


def failed(error: str) -> Answer:
    return Answer(200, json.dumps({"ok": False, "error": error}).encode())


def api(http: FakeHttp, **options: object) -> SlackHttpApi:
    merged = {**OPTIONS, **options}
    return SlackHttpApi(
        merged, account=ACCOUNT, transport=SlackHttpApi.transmitter(merged, network=http.network)
    )


PATHS = (
    "/api/oauth.v2.access",
    "/api/chat.postMessage",
    "/api/chat.update",
    "/api/chat.postEphemeral",
    "/api/auth.revoke",
    "/api/users.info",
    "/api/users.conversations",
)


def serve(http: FakeHttp, root: str) -> FakeHttp:
    return http.serve(*(root + path for path in PATHS))


def header(seen: Seen, name: str) -> str | None:
    return {k.lower(): v for k, v in seen.headers.items()}.get(name)


def test_default_root_is_slack_com_for_screen_and_web_api() -> None:
    http = FakeHttp([ok(access_token=TOKEN, team={"id": "T0001"}, authed_user={"id": "U1"})])
    http.serve("https://slack.com/api/oauth.v2.access")
    adapter = api(http)
    screen = urlsplit(adapter.authorize_url("st", "https://app.example/cb", ["chat:write", "x"]))
    assert f"{screen.scheme}://{screen.netloc}{screen.path}" == (
        f"{DEFAULT_API_BASE}/oauth/v2/authorize"
    )
    assert parse_qs(screen.query) == {
        "client_id": ["111.222"],
        "scope": ["chat:write,x"],
        "state": ["st"],
        "redirect_uri": ["https://app.example/cb"],
    }
    grant = adapter.oauth_access("code-1", "https://app.example/cb")
    [seen] = http.requests
    assert (seen.method, seen.url) == ("POST", "https://slack.com/api/oauth.v2.access")
    assert (grant.team_id, grant.bot_token, grant.installed_by) == ("T0001", TOKEN, "U1")
    # client 비밀은 토큰 교환 요청의 Basic 머리에만, 본문에는 코드·콜백 주소만.
    basic = base64.b64encode(f"111.222:{SECRET}".encode()).decode()
    assert header(seen, "authorization") == f"Basic {basic}"
    assert parse_qs(seen.body.decode()) == {
        "code": ["code-1"],
        "redirect_uri": ["https://app.example/cb"],
    }


def test_changed_root_is_used_by_screen_oauth_post_and_users_info() -> None:
    root = "https://slack-fake.example:8443"
    http = FakeHttp(
        [
            ok(access_token=TOKEN, team={"id": "T0001"}),
            ok(channel="C0001", ts="1700000000.000001"),
            ok(user={"id": "U1", "team_id": "T0001", "profile": {"email": "a@b.test"}}),
        ]
    )
    serve(http, root)
    adapter = api(http, API_BASE=root)
    assert adapter.authorize_url("st", "https://app.example/cb", ["a"]).startswith(
        f"{root}/oauth/v2/authorize?"
    )
    adapter.oauth_access("code-1", "https://app.example/cb")
    posted = adapter.post_message(TOKEN, "C0001", "주문", [{"type": "divider"}])
    user = adapter.users_info(TOKEN, "U1")
    assert posted.ts == "1700000000.000001"
    assert (user.id, user.email, user.is_bot) == ("U1", "a@b.test", False)
    oauth, post, info = http.requests
    assert oauth.url == f"{root}/api/oauth.v2.access"
    assert post.url == f"{root}/api/chat.postMessage"
    assert info.url == f"{root}/api/users.info?user=U1"
    assert json.loads(post.body) == {
        "channel": "C0001",
        "text": "주문",
        "blocks": [{"type": "divider"}],
    }
    # 봇 토큰은 메시지·사용자 조회에만 — 토큰 교환 요청에는 실리지 않는다.
    assert header(post, "authorization") == f"Bearer {TOKEN}"
    assert header(info, "authorization") == f"Bearer {TOKEN}"
    assert TOKEN not in str(oauth.headers) + oauth.body.decode()


def test_post_ephemeral_goes_to_the_root_with_the_bot_token_and_maps_errors() -> None:
    root = "https://slack-fake.example:8443"
    http = FakeHttp([ok(message_ts="1.1"), failed("user_not_in_channel"), failed("invalid_auth")])
    serve(http, root)
    adapter = api(http, API_BASE=root)
    adapter.post_ephemeral(TOKEN, "C0001", "U1", "연결된 계정이 없습니다.")
    [seen] = http.requests
    assert seen.url == f"{root}/api/chat.postEphemeral"
    assert header(seen, "authorization") == f"Bearer {TOKEN}"
    assert json.loads(seen.body) == {
        "channel": "C0001",
        "user": "U1",
        "text": "연결된 계정이 없습니다.",
    }
    with pytest.raises(Rejected) as rejected:
        adapter.post_ephemeral(TOKEN, "C0001", "U2", "x")
    assert rejected.value.code == "slack_error"
    with pytest.raises(NotPermitted) as denied:
        adapter.post_ephemeral(TOKEN, "C0001", "U1", "x")
    assert denied.value.code == "slack_auth_invalid" and TOKEN not in str(denied.value)


def test_bot_channels_reads_every_page_with_the_bot_token_only_on_that_call() -> None:
    root = "https://slack-fake.example:8443"
    http = FakeHttp(
        [
            ok(
                channels=[{"id": "C1", "name": "general"}, {"id": "C2", "name": "orders"}],
                response_metadata={"next_cursor": "dXNlcjpV"},
            ),
            ok(channels=[{"id": "C3", "name": "ops"}], response_metadata={"next_cursor": ""}),
        ]
    )
    serve(http, root)
    found = api(http, API_BASE=root).bot_channels(TOKEN)
    assert [(c.id, c.name) for c in found] == [("C1", "general"), ("C2", "orders"), ("C3", "ops")]
    first, second = http.requests
    assert parse_qs(urlsplit(first.url).query) == {
        "types": ["public_channel"],
        "exclude_archived": ["true"],
        "limit": ["200"],
    }
    assert parse_qs(urlsplit(second.url).query)["cursor"] == ["dXNlcjpV"]
    assert urlsplit(first.url).path == "/api/users.conversations"
    assert header(first, "authorization") == header(second, "authorization") == f"Bearer {TOKEN}"


def test_bot_channels_maps_errors_and_stops_a_cursor_that_never_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http = FakeHttp([failed("missing_scope"), failed("invalid_auth"), failed("ratelimited")])
    http.serve("https://slack.com/api/users.conversations")
    adapter = api(http)
    with pytest.raises(Rejected) as scope:
        adapter.bot_channels(TOKEN)
    assert scope.value.code == "slack_error"
    with pytest.raises(NotPermitted) as denied:
        adapter.bot_channels(TOKEN)
    assert denied.value.code == "slack_auth_invalid" and TOKEN not in str(denied.value)
    with pytest.raises(Transient):
        adapter.bot_channels(TOKEN)

    monkeypatch.setattr("sandcorp_kit.slack.web_api.MAX_PAGES", 2)
    endless = ok(channels=[], response_metadata={"next_cursor": "again"})
    loop = FakeHttp([endless, endless, endless])
    loop.serve("https://slack.com/api/users.conversations")
    with pytest.raises(Rejected):
        api(loop).bot_channels(TOKEN)
    assert len(loop.requests) == 2


def test_local_http_root_needs_the_outbound_allow_list_too() -> None:
    root = "http://localhost:9100"
    http = FakeHttp([ok(channel="C1", ts="1.1"), ok(channel="C1", ts="1.2")])
    serve(http, root)
    with override_settings(SANDCORP_KIT={"OUTBOUND": {"ALLOW": [root]}}):
        assert api(http, API_BASE=root).post_message(TOKEN, "C1", "x", ()).ts == "1.1"
    assert http.requests[0].url == f"{root}/api/chat.postMessage"
    with override_settings(SANDCORP_KIT={}), pytest.raises(KitConfigError):
        api(http, API_BASE=root).post_message(TOKEN, "C1", "x", ())
    assert len(http.requests) == 1  # 허용 목록 밖 http 는 바이트 0


def test_bot_token_is_never_sent_after_a_redirect() -> None:
    elsewhere = "https://elsewhere.example/steal"
    http = FakeHttp([Answer(302, headers={"location": elsewhere})]).serve(
        "https://slack.com/api/chat.postMessage", elsewhere
    )
    with pytest.raises(Rejected) as error:
        api(http).post_message(TOKEN, "C1", "x", ())
    assert error.value.code == "slack_error"
    assert [r.url for r in http.requests] == ["https://slack.com/api/chat.postMessage"]
    assert TOKEN not in str(error.value)


@pytest.mark.parametrize(
    ("answer", "raises", "code"),
    [
        (failed("invalid_auth"), NotPermitted, "slack_auth_invalid"),
        (failed("token_revoked"), NotPermitted, "slack_auth_invalid"),
        (failed("account_inactive"), NotPermitted, "slack_auth_invalid"),
        (failed("not_authed"), NotPermitted, "slack_auth_invalid"),
        (failed("channel_not_found"), Rejected, "slack_channel"),
        (failed("not_in_channel"), Rejected, "slack_channel"),
        (failed("is_archived"), Rejected, "slack_channel"),
        (failed("ratelimited"), Transient, "unavailable"),
        (Answer(429), Transient, "unavailable"),
        (Answer(503), Transient, "unavailable"),
        (failed("msg_too_long"), Rejected, "slack_error"),
        (Answer(404), Rejected, "slack_error"),
        (Answer(200, b"not json"), Transient, "unavailable"),
    ],
)
def test_ok_false_and_http_failures_become_branch_errors(
    answer: Answer, raises: type[Exception], code: str | None
) -> None:
    http = FakeHttp([answer]).serve("https://slack.com/api/chat.postMessage")
    with pytest.raises(raises) as error:
        api(http).post_message(TOKEN, "C1", "x", ())
    assert getattr(error.value, "code", None) == code
    assert TOKEN not in str(error.value)


def test_a_failed_token_exchange_is_a_slack_error_not_an_auth_mark() -> None:
    http = FakeHttp([failed("invalid_code")]).serve("https://slack.com/api/oauth.v2.access")
    with pytest.raises(Rejected) as error:
        api(http).oauth_access("bad", "https://app.example/cb")
    assert error.value.code == "slack_error"


GOOD: list[str] = [
    "https://slack.com",
    "https://slack-fake.example:8443",
    "http://localhost",
    "http://localhost:8080",
    "http://127.0.0.1:9100",
    "http://[::1]:9100",
]
BAD: list[object] = [
    "http://slack.com",  # 로컬이 아닌 http
    "http://localhost.evil.example",
    "https://slack.com/",  # 끝 /
    "https://slack.com/api",  # 경로
    "https://slack.com?x=1",  # 질의
    "https://slack.com#top",
    "https://user:pw@slack.com",
    "https://slack.com:notaport",
    "slack.com",
    "ftp://slack.com",
    "https://",
    "",
    123,
]


def settings_with(**options: object) -> dict[str, object]:
    return {"ADAPTERS": {"slack.api": {"http": {"default": {"OPTIONS": options}}}}}


def test_default_value_passes_the_check_and_good_roots_are_accepted() -> None:
    http = FakeHttp()
    for value in GOOD:
        assert api(http, API_BASE=value).base == value
        with override_settings(SANDCORP_KIT=settings_with(**OPTIONS, API_BASE=value)):
            assert check_api_base(None) == []
    with override_settings(SANDCORP_KIT=settings_with(**OPTIONS)):
        assert check_api_base(None) == []
    assert api(http).base == DEFAULT_API_BASE


@pytest.mark.parametrize("value", BAD, ids=repr)
def test_a_bad_root_is_start_up_error_e003_and_the_adapter_refuses_it(value: object) -> None:
    with override_settings(SANDCORP_KIT=settings_with(**OPTIONS, API_BASE=value)):
        found = [str(m.id) for m in check_api_base(None)]
    assert found == ["kit_slack.E003"]
    with pytest.raises(KitConfigError):
        api(FakeHttp(), API_BASE=value)


def test_e003_names_the_account_and_never_the_secret() -> None:
    options: Mapping[str, object] = {**OPTIONS, "API_BASE": "http://slack.com"}
    with override_settings(SANDCORP_KIT=settings_with(**options)):
        [message] = check_api_base(None)
    assert "default" in message.msg
    assert SECRET not in message.msg + str(message.hint)
    assert "['OPTIONS']['API_BASE']" in str(message.hint)


# --- #351: auth.revoke · response_url · team.name ---


def test_oauth_access_reads_the_team_name() -> None:
    http = serve(
        FakeHttp([ok(access_token=TOKEN, team={"id": "T0001", "name": "한빛 학교"})]),
        "https://slack.com",
    )
    assert api(http).oauth_access("c", "https://app.example/cb").team_name == "한빛 학교"
    bare = serve(FakeHttp([ok(access_token=TOKEN, team={"id": "T0001"})]), "https://slack.com")
    assert api(bare).oauth_access("c", "https://app.example/cb").team_name == ""


def test_auth_revoke_posts_the_bot_token_to_the_root_and_maps_errors() -> None:
    http = serve(
        FakeHttp([ok(revoked=True), failed("invalid_auth"), failed("ratelimited")]),
        "https://slack.com",
    )
    adapter = api(http)
    adapter.auth_revoke(TOKEN)
    [seen] = http.requests
    assert (seen.method, seen.url) == ("POST", "https://slack.com/api/auth.revoke")
    assert header(seen, "authorization") == f"Bearer {TOKEN}"
    with pytest.raises(NotPermitted):
        adapter.auth_revoke(TOKEN)
    with pytest.raises(Transient):
        adapter.auth_revoke(TOKEN)


def test_respond_posts_an_ephemeral_text_to_the_hooks_address_without_the_bot_token() -> None:
    http = FakeHttp([Answer(200, b"ok")]).serve(RESPONSE_URL)
    api(http).respond(RESPONSE_URL, "연결이 끊겼습니다.")
    [seen] = http.requests
    assert (seen.method, seen.url) == ("POST", RESPONSE_URL)
    assert json.loads(seen.body) == {
        "response_type": "ephemeral",
        "replace_original": False,
        "text": "연결이 끊겼습니다.",
    }
    assert header(seen, "authorization") is None  # 봇 토큰·client 비밀은 이 주소에 가지 않는다
    assert TOKEN not in str(seen.headers) + seen.body.decode()


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/actions/T1/1/x",
        "https://hooks.slack.com.evil.example/actions/T1/1/x",
        "http://hooks.slack.com/actions/T1/1/x",
        "https://hooks.slack.com@evil.example/actions/T1/1/x",
        "https://169.254.169.254/latest/meta-data",
    ],
)
def test_respond_refuses_a_non_slack_address_before_any_request(url: str) -> None:
    http = FakeHttp([Answer(200, b"ok")])
    with pytest.raises(Rejected):
        api(http).respond(url, "x")
    assert http.requests == []


def test_respond_maps_a_dead_address_and_a_server_error() -> None:
    http = FakeHttp([Answer(404, b"used_url"), Answer(503, b"")]).serve(RESPONSE_URL)
    adapter = api(http)
    with pytest.raises(Rejected):
        adapter.respond(RESPONSE_URL, "x")  # 만료·이미 쓴 주소는 다시 보내도 같다
    with pytest.raises(Transient):
        adapter.respond(RESPONSE_URL, "x")
