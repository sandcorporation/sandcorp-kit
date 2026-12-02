# mcp — MCP 서버

의존: core, audit, perm, auth(자원 서버). extras `[mcp]`(pydantic, pyjwt[crypto] — auth 의 자원 서버 검증. 인가 서버(authlib)는 `[auth]`).

## 설정

```python
SANDCORP_KIT["MCP"] = {
    "RESOURCE": "https://<고객 도메인>/mcp",   # 정규 URI — 토큰 `aud` 가 정확히 이것. AUTH["RESOURCES"] 에도 넣는다
    "ALLOWED_ORIGINS": ["https://claude.ai"],  # Origin 헤더가 있으면 이 목록 안이어야 한다
    "SERVER_NAME": "<서비스 이름>",            # initialize serverInfo
    "SERVER_VERSION": "0.1.0",
    "INSTRUCTIONS": "(선택) initialize instructions",
    "RESULT_SERIALIZER": "(선택) 도구 반환값 → JSON 값 함수 경로",
    "AUDIT_ARGS": {"update_booking": ["id"], "*": []},  # (선택) 호출 감사에 값을 남길 인자 키 — 「감사」
    "AUDIT_READ_TOOLS": "all",                 # (선택) "all"(기본) | "off" | 0~1 비율 — 읽기 도구 성공 호출의 감사
    "PRINCIPAL_RESOLVER": "app.mcp.resolve",   # (선택) 요청 → 주체 함수(점 경로) — 「주체 해석기」
    "LIST": "visible",                         # (선택) "visible"(기본) | "all" — `tools/list` 정책, 「스코프」
    "CALL_AUDIT": "app.audit",                 # (선택) 호출 감사 대체 `begin`·`finish`(점 경로) — 「호출 감사 대체」
}
```

`RESOURCE` 가 없으면 요청 때 `ImproperlyConfigured`. 설정은 부를 때마다 읽는다. 엔드포인트(동기·async 모두)는 `RESOURCE` 의 경로 접두 안에 단다 — 밖이면 Bearer `aud` 가 맞지 않아 401(「비동기」, 검사 `kit_mcp.W003`).

Django: 앱 `sandcorp_kit.mcp`(라벨 `kit_mcp`), 주소 `path("", include(mcp_urls()))` → `/mcp`. ASGI 로 서비스하고 처리기가 코루틴이면 `mcp_urls(asynchronous=True)` — 「비동기」.
앱 준비 때 설치된 앱마다 `mcp_tools` 모듈을 읽어 도구를 등록한다.

## 전송

Streamable HTTP 한 엔드포인트. POST 한 번에 JSON 한 답 — SSE·세션 ID(`Mcp-Session-Id`)를 쓰지 않는 무상태 서버.

| 판 | 지원 | 배치 |
|---|---|---|
| `2025-11-25` | 최신 — `initialize` 가 모르는 판을 내면 이 판으로 답한다 | 400 |
| `2025-06-18` | 예 | 400 |
| `2025-03-26` | 예. `MCP-Protocol-Version` 헤더가 없으면 이 판 | 받는다 |

검사 순서(앞에서 걸리면 거기서 끝):

| 순서 | 조건 | 답 |
|---|---|---|
| 1 | POST 가 아님(GET·DELETE 등) | 405 빈 본문, `Allow: POST` |
| 2 | `Origin` 헤더가 있고 `ALLOWED_ORIGINS` 밖 | 403 `origin_forbidden`(core 오류 형식), 보안 기록 `mcp.origin` |
| 3 | 본문 1MB(1,048,576 바이트) 초과 | 413 빈 본문 |
| 4 | `MCP-Protocol-Version` 이 지원 목록 밖 | 400 JSON-RPC `-32600` |
| 5 | `PRINCIPAL_RESOLVER` 가 있으면 5·아래 두 줄 대신 「주체 해석기」 | |
| 5 | Bearer 토큰 없음(또는 `PROTECTED_PATHS` 밖이라 읽히지 않음) | 401 `unauthenticated`, `WWW-Authenticate: Bearer resource_metadata="<보호 자원 메타데이터>"` |
| 5 | 토큰 거부(서명·만료·회수 등, auth.md 「토큰 검증」) 또는 `aud` ≠ `RESOURCE` | 401 `invalid_token`, `WWW-Authenticate: Bearer error="invalid_token", …` |
| 6 | JSON 이 아님 | 400 JSON-RPC `-32700` |
| 7 | 배열인데 배치를 받지 않는 판 / 빈 배열 / 배열 안에 `initialize` | 400 JSON-RPC `-32600` |
| 8 | 단일 메시지가 JSON-RPC 2.0 모양이 아님 | 400 JSON-RPC `-32600` |

5번의 401 은 응답을 바꾸지 않고 `AUTH["ON_BEARER_REJECTED"]`(auth.md 「주체」 — 거절 사유 훅)에 사유(`missing`·`outside_protected_paths`·`unverified`·`audience`, 미들웨어가 먼저 거절한 것은 `revoked` 를 포함해 그 사유, 목록 밖은 `other`)를 넘긴다. 동기·async 가 같다.

### 주체 해석기 `PRINCIPAL_RESOLVER`

앱이 자기 로그인·토큰 검증으로 인증을 이미 끝낸 요청(키트 인가 서버·`BearerMiddleware` 를 쓰지 않는 앱)을 위한 길. 점 경로가 가리키는 함수 `resolve(request: HttpRequest) -> Principal` 은 **동기**이고 DB 를 보지 않는다 — 앱이 요청에 올려 둔 값으로 만든다.

- 설정되면 5번 단계(Bearer 토큰·`aud`·`current_principal`) **전체**가 해석기로 바뀐다. `request.kit_access_token` 을 읽지 않고(`ToolContext.access` 는 `None`), 인증(401)·`aud`·발급자 검사는 해석기를 부르기 전에 앱이 끝냈다고 본다. 앞단 검사 1~4(메서드·`Origin`·본문 크기·버전)는 해석기 앞에서 그대로 돈다. 해석기는 요청당 한 번 불린다(배치 안 메시지마다 아니다).
- 반환한 `Principal` 의 `via` 는 늘 `mcp` 로 고정한다. `user_id`·`tenant_id` 는 `None` 이어도 된다. `scopes` 는 반환값 그대로 `tools/list`·`tools/call` 의 스코프 검사에 쓰인다. 감사·보안 기록의 행위자도 이 주체다.
- 거부는 `KitError` 를 던진다 — 그 응답(`failure.response()`)을 그대로 쓴다(예: `Unauthenticated` → 401 `unauthenticated`).
- **테넌트 불변식 — 키트가 막는다.** 주체의 `tenant_id` 는 요청 테넌트 문맥(`TenantMiddleware` 가 정한 `current_tenant`)과 같아야 한다. 해석기가 돌려준 주체에 `tenant_id` 가 있는데 **문맥 테넌트가 없거나 다르면** 도구·목록에 닿기 전에 닫는다: 403 `tenant_forbidden`(Bearer 경로가 다른 테넌트의 멤버를 거부하는 것과 같은 오류·응답), 보안 기록 `tenant.resolve`(사유 `tenant_forbidden`). 요청 하나가 닫히므로 배치도 전체가 닫힌다. 주체의 `tenant_id` 가 `None` 이면(서비스 주체 등) 대조할 값이 없어 문맥이 있든 없든 통과한다 — 이때 테넌트 행의 스코프 판정은 `perm.check` 가 닫는다(`tenant` 사유 거부). Bearer 경로의 주체는 문맥 밖에서 테넌트를 갖지 않으므로(`tenant_id` 는 문맥 테넌트이거나 `None`) 같은 규칙이다. 앱은 `X-Tenant`·서브도메인 등 키트 테넌트 해석기로 문맥을 정하고, 해석기는 그와 일치하는 `tenant_id` 를 낸다.
- 그 밖의 예외, `Principal` 이 아닌 반환값, 점 경로가 틀려 부를 수 없는 설정은 **500 `internal_error`**(`errors.http_config_answer` — `{"error": "internal_error", "message": "내부 오류가 났다"}`, 내용 없음)로 닫는다 — 전파해 500 HTML 이 되지도, 키트 Bearer 경로로 되돌아가지도 않는다. 예외 문장은 로그에 남기지 않고(클래스 이름만 — 요청의 자격 증명이 섞일 수 있다), 운영 알림 `kit_ops_alert`(경계 `http` — `errors.http_config_answer`, 오류 형식 `내부 오류가 났다`).
- 시스템 검사 `kit_mcp.E003`: 점 경로를 읽지 못하거나 부를 수 없는 값.
- 처리기에 앱 정보를 넘기는 길은 `ToolContext.request`·`state`(「ToolContext」)다.

그 뒤:

- 알림(`id` 없음)·응답만 담긴 POST → 202 빈 본문. 배치에 알림만 있어도 202.
- 요청 → 200 JSON-RPC 답. 배치는 요청마다의 답을 배열로(알림 자리는 빠진다).
- JSON-RPC 오류도 HTTP 200 + `error`. 예외: 단일 요청의 스코프 밖 도구 호출(「스코프」).
- 무상태라 `notifications/initialized` 전에 온 요청도 받는다.
- 받은 토큰을 다른 상류 API 로 넘기지 않는다.

### 트랜잭션·`ATOMIC_REQUESTS`

키트는 도구를 트랜잭션으로 감싸지 않는다(「도구 호출」). 그래서 입구별로 앱의 `ATOMIC_REQUESTS=True` 가 이렇게 닿는다.

- **동기 `endpoint`**: Django 가 요청 전체를 `atomic` 으로 감싼다 — 도구·감사 쓰기가 그 안이다(앱이 바란 것). 보안 기록·`CALL_AUDIT` 훅은 각자 자기 규칙(별도 연결 등)을 따른다.
- **`async_endpoint`**: `transaction.non_atomic_requests` 를 달아 두었다. Django 는 async 뷰를 `ATOMIC_REQUESTS` 로 감쌀 수 없어 `RuntimeError`("You cannot use ATOMIC_REQUESTS with async views")를 내고, 달지 않으면 그 설정의 앱은 async 입구의 모든 요청이 500 이다. 도구가 트랜잭션이 필요하면 서비스 함수가 스스로 `atomic` 을 연다.
- 두 입구 모두 `ATOMIC_REQUESTS=True` 에서 200 으로 답한다(시험 `test_mcp_atomic_requests`).

### 비동기 `async_endpoint`

ASGI 로 서비스하고 `Tool.handler`·`preview` 가 코루틴인 앱을 위한 입구. **처리기를 동기·코루틴 어느 쪽으로 써도 되고**(코루틴 함수면 await), 두 엔드포인트가 같은 규칙을 같은 응답으로 낸다.

- **입구는 `RESOURCE` 경로(접두) 안에 단다.** 키트 Bearer 경로는 토큰의 `aud` 를 요청 경로가 속한 자원(`AUTH["RESOURCES"]` 항목의 경로 접두)과 `MCP["RESOURCE"]` 로 가린다. `RESOURCE` 가 `https://<도메인>/mcp` 면 `/mcp`·`/mcp/async` 는 안이고 `/async-mcp` 는 **밖** — 밖의 입구는 요청이 모두 401(닫힘)이다. 동기·async 어느 입구든 같다(해석기를 쓰면 `aud` 를 보지 않아 해당 없음). 기동 검사 `kit_mcp.W003`(Warning)이 `kit-mcp`·`kit-mcp-async` 의 주소가 `RESOURCE` 경로 밖이면 알린다(해석기가 설정되면 검사하지 않는다).
- `http.async_endpoint`(`mcp_urls(asynchronous=True)` 의 뷰, 이름 `kit-mcp-async`)는 `endpoint` 와 **같은 본체**(`_serve`)를 `sync_to_async(thread_sensitive=True)` 한 곳에서 돌린다. 앞단 검사 1~8·주체 해석기·목록 정책·확인·승인 큐·감사(`AUDIT_ARGS`·`AUDIT_READ_TOOLS`·`CALL_AUDIT`)·인자 제한·배치가 두 입구에서 같은 코드다.
- DB 를 만지는 부분(감사 저장·보안 기록·테넌트 문맥·확인 토큰)과 동기 훅(`PRINCIPAL_RESOLVER`·`CALL_AUDIT`)은 그 작업 스레드에서 불린다. `thread_sensitive` 스레드는 Django 가 요청 끝(`request_finished`)에 DB 연결을 닫는 바로 그 스레드라, 키트가 따로 스레드·연결을 열어 남기지 않는다.
- 코루틴 처리기·미리보기는 요청의 **이벤트 루프에서** await 한다(작업 스레드가 `async_to_sync` 로 루프에 넘긴다). 처리기 안의 ORM 은 앱이 `sync_to_async` 로 부른다.
- 요청마다 주체·테넌트·감사 문맥(`contextvars`)이 따로다 — 동시 요청 둘이 처리기 안에 함께 있어도 서로 섞이지 않는다. 같은 `ToolContext` 칸(`request`·`state`·`access`)을 본다.
- 처리기 예외는 동기판과 같다: `result.isError` + `internal_error`(예외 문장 없음), 감사 `tool_error`.

**동기 `endpoint` 가 코루틴 처리기를 만났을 때**: 이벤트 루프가 없는 스레드(WSGI·Django 가 ASGI 에서 동기 뷰를 돌리는 작업 스레드)면 `async_to_sync` 로 실행한다 — 코루틴은 그 호출을 넘겨받은 이벤트 루프(없으면 새 루프)에서 돈다. **이벤트 루프가 이미 도는 스레드에서 불렸으면**(루프를 막으면 데드락) 기다리지 않고 설정 오류 `ImproperlyConfigured`("`async_endpoint` 를 쓴다")로 거절한다 — 처리기 안의 설정 오류와 같은 길이라 `result.isError` + `internal_error`, 운영 알림(경계 `mcp-tool`), 감사 `tool_error`.

## 프로토콜

| 메서드 | 답 |
|---|---|
| `initialize` | `protocolVersion`(낸 판이 지원 목록에 있으면 그대로, 아니면 `2025-11-25`), `capabilities: {"tools": {"listChanged": false}}`, `serverInfo: {name, version}`, `instructions`(설정이 있을 때) |
| `ping` | `{}` |
| `tools/list` | 실효 스코프로 부를 수 있는 도구만(`MCP["LIST"]="all"` 이면 전부 — 「스코프」). 쪽 넘김 없음 |
| `tools/call` | 「도구 호출」 |
| 그 밖 | `-32601` |

`params` 가 객체가 아니면 `-32602`.

### 도구 호출

`params`: `name`(문자열), `arguments`(객체, 없으면 `{}`). 검사 순서:

| 조건 | 답 | 감사 |
|---|---|---|
| `name`·`arguments` 모양이 틀림 | `-32602` | 없음 |
| 모르는 도구 | `-32602`, `data.error = "unknown_tool"` | 없음 |
| 도구 스코프가 실효 스코프에 없음 | 「스코프」 | 보안 기록만 |
| 인자 모델 밖 키, 타입·범위 위반(`confirm_token` 이 문자열이 아님 포함) | `-32602` `invalid_args`, `data = {"error": "invalid_args", "fields": {<필드>: ["invalid_args"]}}` | `invalid_args` |
| 사람 승인 도구(`approval="human"`) | 실행하지 않고 승인 큐 제안 `{"status": "pending_approval", "proposal_id"}`(spec/modules/ai.md 「MCP 사람 승인 도구」) | `pending_approval` |
| 확인 도구인데 `confirm_token` 없음 | 「재확인」의 미리보기 답(`isError: false`), handler 는 돌지 않는다 | `confirm_issued` |
| `confirm_token` 을 받지 않음 | 도구 오류 `invalid_confirm_token`, 보안 기록 `mcp.confirm` | `denied` |
| handler 안 키트 오류(갈래 `Rejected`·`NotFound`·`Conflict`·`NotPermitted`·`NeedsHuman`·`Transient`, spec/modules/core.md 「갈래」) | `result.isError = true`, `structuredContent = {"error": code, "message": message, "fields": {…}}`(`fields` 는 없으면 `{}`) | `tool_error`(`InsufficientScope`·`NotPermitted` 자신은 `denied`) |
| handler 안 설정 오류(`ImproperlyConfigured`) | 같은 모양, `error = "internal_error"`, 운영 알림 `kit_ops_alert`(경계 `mcp-tool`) | `tool_error` |
| handler 안 그 밖 예외 | 같은 모양, `error = "internal_error"`(예외 문장은 내보내지 않는다) | `tool_error` |
| 성공 | `content: [{"type": "text", "text": <JSON 문자열>}]`, 반환값이 객체면 `structuredContent` 도, `isError: false` | `ok` |

인자 검증(`Tool.args` 모델, 앱의 검증기 포함)은 **스코프 검사보다 먼저** 돈다 — 스코프 거부 호출도 `CALL_AUDIT.begin` 에 제한을 거친 인자를 넘기려면 검증 결과(값이 맞았는지)가 필요하기 때문이다. 그래서 **스코프 없는 호출자도 앱의 인자 검증기를 돈다 — 검증기에 부작용(쓰기·바깥 호출)을 두지 않는다.** 응답은 스코프 판정이 우선이다(스코프 밖이면 인자가 틀려도 403 `insufficient_scope`).

인자 모델 밖의 키는 조용히 버리지 않고 거부한다. 프로토콜은 handler 를 트랜잭션으로 감싸지 않는다 — 원자성은 업무 서비스 함수가 맡는다
(SQLite 처럼 보안 기록이 같은 연결을 쓰는 DB 에서 바깥 롤백이 거부 기록까지 지우지 않게).
`RESULT_SERIALIZER` 가 있으면 반환값을 그 함수에 거친 뒤 직렬화한다.

### 스코프

`tools/list` 와 `tools/call` 모두 실효 스코프(토큰 스코프 ∩ 역할, perm.md)로 본다. 도구 목록이 스코프와 무관하게 고정이어야 하는 클라이언트(도구 스키마 불변·동등성 확인)는 `MCP["LIST"] = "all"` 로 `tools/list` 만 거르지 않게 한다 — 기본 `"visible"` 은 지금처럼 거른다. `tools/call` 의 스코프 검사는 **어느 쪽이든 그대로**다(스코프 없는 주체의 `initialize`·`ping` 도 불변). 알 수 없는 값은 시스템 검사 `kit_mcp.E004`, 검사를 건너뛴 런타임에서는 가장 좁게(`visible`) 닫고 운영 알림 `kit_ops_alert`(경계 `mcp-list`). 스코프 밖 도구를 부르면:

- 단일 요청: HTTP **403**, `WWW-Authenticate: Bearer error="insufficient_scope", scope="<도구 스코프>", resource_metadata="…"`
  (MCP 2025-11-25 「Scope Challenge」), 본문은 JSON-RPC 오류 `-32003`, `data = {"error": "insufficient_scope", "scope": …}`.
- 배치 안: 그 자리에 같은 JSON-RPC 오류(배치 전체는 200).
- 보안 기록: 동작 이름 = 도구 스코프, 사유 `scope`, `meta = {tool, via: "mcp", outcome: "denied"}`.

## 도구

```python
class ListArgs(BaseModel):
    q: str = Field("", max_length=100)

@tool(name="list_bookings", scope="booking.read", args=ListArgs, read_only=True)
def list_bookings(ctx: ToolContext, args: ListArgs) -> dict[str, object]:
    """학원 예약 목록을 검색한다."""     # description 이 없으면 docstring
```

| 필드 | 규칙 |
|---|---|
| `name` | `[A-Za-z0-9_-]{1,64}`, 겹치면 등록 오류 |
| `scope` | 구체 스코프(`<자원>.<동작>`, 패턴 불가) |
| `args` | pydantic 모델. `inputSchema` 는 그 JSON Schema + `additionalProperties: false` |
| `read_only`·`destructive`·`idempotent` | `annotations` 의 `readOnlyHint`·`destructiveHint`·`idempotentHint`. `openWorldHint` 는 늘 false |
| `title` | (선택) |
| handler | `(ctx, args) -> 반환값`. `ToolContext = (principal, tenant, clock, request_id, access, request, state, confirm_token)`, `principal.via = "mcp"`. 뒤 넷은 아래 「ToolContext」 |

쓰기 도구(`read_only=False`)의 handler 는 업무 서비스 함수를 불러야 한다. handler 본문에 `.save(`·`.objects.create(`·`.delete(`·`.update(` 가 있으면 등록 오류(`ImproperlyConfigured`).

### ToolContext

frozen 데이터클래스. 앞 네 칸(`principal`·`tenant`·`clock`·`request_id`)은 늘 있고, 뒤 넷은 **기본값이 있어** 네 칸만 줘서 만들던 코드가 그대로 돈다.

| 칸 | 값 |
|---|---|
| `access: AccessToken \| None` | 요청의 검증된 토큰(`request.kit_access_token`) — `exp`·`client_id`·`raw_scopes`·`claims`. 토큰 없이 주체가 정해졌으면 `None` |
| `request: HttpRequest \| None` | 이 호출을 부른 요청. 요청 없는 입구(`handle` 직접 호출)는 `None` |
| `state: dict[str, object]` | **호출마다 새 dict**. 같은 요청의 배치 안 호출끼리도 공유하지 않는다 |
| `confirm_token: str \| None` | `Tool.confirm="app"` 도구가 받은 `confirm_token` 인자(「앱 소유 확인」). 그 밖의 도구는 늘 `None` |

- **인가 판단은 `principal.scopes`(delegated)로 한다.** `ctx.access.scopes`·`raw_scopes` 는 테넌트 역할과 교집합을 내기 **전** 토큰 값이라 그 사용자가 실제로 가진 권한보다 넓다.
- 채우는 곳은 전송(`mcp/http.py`)의 `Session` 생성 한 곳이고, `tools/call` 은 호출마다 `state` 만 새로 갈아 핸들러·확인 미리보기(`preview`)·승인 큐 제안이 같은 문맥을 본다. 앱은 ContextVar 대신 이 칸을 쓴다(`sync_to_async` 경계에서 ContextVar 값이 갈라진다).
- `access`·`request`·`state`·`confirm_token` 은 `repr`·비교에서 빠진다(토큰 정보가 로그에 찍히지 않게). `state` 의 내용은 키트가 읽거나 저장하지 않는다.

`manage.py kit_mcp_tools [--check]`: 줄마다 `<이름> <스코프> <read|write> <ok|unregistered>`.
`unregistered` 는 스코프가 `AUTH["SCOPES"]`(인가 서버가 내주는 스코프)에 없다는 뜻. `--check` 면 그런 도구가 있을 때 실패.

## 재확인

`@tool(confirm=True, preview=<함수>)`(또는 `ModelToolset(confirm=[…])`) 도구는 두 번 부른다.

1. `confirm_token` 없이 → 실행하지 않고
   `{"status": "confirm_required", "preview": …, "confirm_token": "<토큰>", "expires_at": "<ISO 8601>", "next": "<안내>"}`.
   `preview` 는 `preview(ctx, args)` 의 반환값, 없으면 감사용으로 가린 인자.
2. 같은 인자 + `confirm_token` → 토큰을 쓴 것으로 남기고 handler 를 돈다.

| 토큰 | 규칙 |
|---|---|
| 모양 | base64url(JSON 본문, 2048자까지) `.` base64url(HMAC-SHA256, `SECRET_KEY`·솔트 `sandcorp_kit.mcp.confirm`) |
| 본문 | `tool`, `tenant`, `holder`(`user_id`, 클라이언트 자격이면 `client:<id>`), `args`(검사를 지난 인자의 정규 JSON SHA-256, 키 순서 무관), `exp`(초), `jti` |
| 수명 | 300초. `exp` 를 넘으면(초 단위, 300초째는 받는다) 거부 |
| 한 번 | `jti` 를 `kit_mcp.UsedConfirmToken` 에 넣는다. 이미 있으면 거부. **실행 전에** 넣는다 — 실행이 실패해도 그 토큰은 다시 못 쓴다. 만료가 지난 기록은 `confirm.purge_used()` 로 지운다— `kit_jobs` 가 깔려 있으면 global 주기 작업 `mcp.purge_confirm_tokens`(매일 03:30 서울)가 부른다 |

거부 사유(보안 기록 `mcp.confirm` 의 사유, 답에는 내보내지 않는다): `malformed`·`signature`·`tool`·`holder`·`args`·`expired`·`reused`.
`confirm_token` 인자 이름은 예약어다 — 인자 모델에 같은 이름의 필드가 있으면 등록 오류. 확인 도구의 `inputSchema` 에는 선택 문자열 `confirm_token` 이 더해진다.

이것은 같은 클라이언트가 곧바로 다시 부를 수 있는 **재확인**이다. 사람 승인 증거는 K19 `approval="human"`.

### 앱 소유 확인 `confirm="app"`

이미 자기 확인 토큰 체계(발급·재사용 방지·유효시간)를 가진 앱은 키트 엔진 없이 인자 통로만 쓴다. `Tool.confirm` 은 `bool | "app"`.

- 키트가 `confirm_token` 을 인자에서 꺼내 **`ToolContext.confirm_token: str | None`**(새 칸, 기본 `None`, `repr`·비교에서 빠진다)로 넘긴다. 문자열이 아니면 `invalid_args`(검사 전이라 처리기는 돌지 않는다). 토큰이 없으면 `None` — 값의 뜻·검사는 앱 처리기의 몫이다(빈 문자열도 그대로 넘긴다).
- 발급·소비·미리보기 분기는 **하지 않는다**: `confirm_required` 답·`UsedConfirmToken`·감사 `confirm_issued` 가 없고 처리기가 한 번 불린다.
- `inputSchema` 에 선택 문자열 `confirm_token` 이 더해진다. 설명은 `Tool.confirm_description`(앱이 준다, 비면 「앱이 정한 확인 토큰」).
- 키트 감사 행(`mcp.tool.called`)의 `meta` 에 토큰 값이 없다(인자에서 먼저 꺼낸다). 이 보장은 **키트 행에 한정**이다 — `CALL_AUDIT` 대체 구현은 `context.confirm_token` 으로 토큰 원문을 받으므로 저장·기록하지 않는 것은 그 구현의 책임이다(「호출 감사 대체」). 인자 모델에 `confirm_token` 필드가 있으면 등록 오류(예약어 검사는 원래 인자 모델에만 건다). `approval` 과 함께 쓰면 등록 오류 — `preview` 도(안 불리는 설정을 두지 않는다) 등록 오류. `confirm` 이 `True`·`False`·`"app"` 이 아니면 등록 오류.
- `confirm=True`·`False` 의 동작은 그대로다(그때 `ctx.confirm_token` 은 늘 `None`).

## 모델 도구

```python
ModelToolset(
    Booking,
    BOOKINGS,                                    # core.listing.ListSpec — 모델이 같아야 한다
    scopes={"read": "booking.read", "write": "booking.update"},
    write_fields=["memo", "starts_at"],          # 기본 () → 쓰기 도구 없음. secret 필드는 등록 오류
    service=services,                            # update(principal, pk, changes)·create(principal, values)
    confirm=["update"],                          # "update"·"create"
    actions=[ModelAction("cancel", "booking.cancel", services.cancel, args=CancelArgs, destructive=True)],
    singular="", plural="",                      # 기본 model_name, model_name + "s"
).register()
```

| 도구 | 인자 | 답 |
|---|---|---|
| `list_<복수>` | `q`(100자까지), `filter`(경로 → 값 객체), `sort`, `page_size`(1–50, 기본 20), `cursor` | core.md 「keyset cursor」의 `{items, total, next_cursor}`. 허용 목록·필드 공개는 목록 정의 그대로 |
| `get_<단수>` | `id` | 목록과 같은 필드 공개의 한 행. 없거나 다른 테넌트면 `not_found` |
| `update_<단수>` | `id` + `write_fields` 중 보낸 것만 | `service.update(principal, id, changes)` 뒤 한 행. 보낸 값이 없으면 `invalid_args`. 미리보기 `{"id", "changes": {<필드>: {"from", "to"}}}` — `from` 은 `get_`·목록과 같은 공개(`ListSpec` 출력 필드 중 주체가 읽을 수 있는 것, `read_scope`)일 때만 낸다. 그 밖의 필드는 `{"to"}` 만(기본 거부) |
| `create_<단수>` | `write_fields` | `service.create(principal, values)` 뒤 한 행. 서비스에 `create` 가 없으면 도구가 없다 |
| `<동작>_<단수>` | `id` + 동작 인자 모델 | `run(principal, id, args)` 뒤 한 행 |

- 쓰기 필드: 구체 컬럼만. FK·기본 키·편집 불가·없는 필드는 등록 오류(`ImproperlyConfigured`). 상태·금액 같은 값은 `actions` 로.
- 필드 타입은 모델에서: 문자열(`max_length`), 정수, 실수, 소수(Decimal), 참거짓, 날짜·시각·시간(ISO 8601), UUID. 그 밖의 형은 등록 오류, `choices` 는 그 값들. `null=True` 면 `null` 도 받는다.
- 인자 모델은 모두 `extra="forbid"` — 허용 목록 밖 키(`status` 등)는 `invalid_args`.
- 서비스·동작이 `ObjectDoesNotExist` 를 내면 `not_found`.
- 읽기 도구는 `readOnlyHint`·`idempotentHint`, `update_` 는 `idempotentHint`, 동작은 `destructive` 를 `destructiveHint` 로.

## 감사

도구 호출마다(스코프 거부 제외) 감사 1건, 업무 트랜잭션 밖에 쓴다 — 도구가 실패해도 남는다.

| 필드 | 값 |
|---|---|
| `kind` | `change` |
| `action` | `mcp.tool.called` |
| `result` | `ok` 면 `ok`, 아니면 `error` |
| `target_type`·`target_id` | `kit_mcp.tool`, 도구 이름 |
| `via` | `mcp` |
| `meta` | `tool`, `args`, `outcome`(`ok`·`invalid_args`·`tool_error`·`denied`·`confirm_issued`), `ms`(정수), `error`(실패 코드) |

`args` 는 검사를 지난 인자(pydantic `SecretStr` 은 가린 값)에서 `secret` 필드 이름·`password` 의 값을 `***` 로 바꾼 것(core.md 「필드 공개」).
검사에 떨어진 호출은 키만 남기고 값은 모두 `***`(아래 `AUDIT_ARGS` 와 무관하게 — 검사 전 값은 목록에 있어도 남기지 않는다).

인자 문자열(키·값)에 NUL 이 있어도 도구 호출은 거부하지 않는다(앱 도구가 정한다). 감사 행(`meta.args`, 대체 훅 실패로 남기는
행, 스코프 거부 보안 기록 포함)은 audit.md 「문자열의 NUL」에 따라 NUL 을 `\u0000` 6글자로 바꿔 남기고 응답은 NUL 이 없는 호출과
같다. `CALL_AUDIT.begin` 에 가는 `arguments` 사본에는 바뀌지 않은 값이 간다 — 대체 구현이 자기 저장소에 맞게 처리한다.
`approval="human"` 도구의 인자가 NUL 을 담으면 승인 큐가 저장하지 못해 제안을 거부한다(`isError` 결과 `invalid_args`,
`fields` 는 `payload.<경로>`: `["nul"]`, 감사 행 1건).

### 감사 인자 제한 `AUDIT_ARGS`

본문·메모처럼 길고 개인정보가 섞이는 인자가 감사에 그대로 남지 않게, **도구마다 값을 남길 인자 키**를 정한다. 모델 필드를 `SecretStr` 로 바꾸는 것은 입력 스키마(`format: password`)를 바꿔 도구 스키마 불변을 깨므로 쓰지 않는다.

- `MCP["AUDIT_ARGS"] = {"<도구 이름>": ["남길 키", …], "*": [...]}`. 그 도구의 항목이 있으면 그것, 없으면 `"*"` 항목, 둘 다 없으면 **지금처럼 전체**(위 `secret` 가림만 적용)다.
- 항목이 적용되면 목록의 키만 값을 남기고(그 값에도 `secret` 가림은 그대로), **목록에 없는 인자는 값 대신 `{"len": n}`** 만 남긴다 — 문자열은 글자 수, 목록·사전은 항목 수, 크기를 잴 수 없는 값(수·불리언·`null`)은 `0`. 빈 목록 `[]` 은 모든 값을 `{"len": n}` 으로.
- 이 규칙은 `mcp.tool.called` 의 `meta.args` 를 쓰는 **모든 길**에 걸린다: 성공, 도구 오류(일반 예외·설정 오류), 키트 오류와 확인 거부(`_failed`), 확인 발급, 승인 큐 제안(`pending_approval`). 승인 큐 제안은 감사 행에 인자를 담지 않는다(`proposal.created` 의 `meta` 는 동작 키뿐) — 제안 행(`Proposal.payload`)은 승인 뒤 실행에 쓰는 업무 데이터라 감사가 아니다.
- 값이 `dict[str, list[str]]` 이 아니면(문자열 하나, 목록 아닌 값, 문자열 아닌 키·인자 키) 시스템 점검 오류 `kit_mcp.E001`.
- 목록(`"*"` 제외)의 도구 이름이 등록부(`all_tools()`)에 없으면 경고 `kit_mcp.W001`(이름 오타 — 그 도구는 제한을 받지 못해 전체가 남는다).
- **검사를 건너뛴 런타임에서 값이 틀려도 닫힌다.** 설정은 호출 머리(핸들러 전)에서 한 번 읽는다 — 핸들러가 쓰기를 한 뒤 읽다가 응답은 500·감사 행은 0 이 되지 않게. `AUDIT_ARGS` 가 틀리면 그 호출의 **모든 인자 키**를 `{"len": n}` 으로(`secret` 가림은 그대로), `AUDIT_READ_TOOLS` 가 틀리면 읽기 도구 성공 호출도 **전부** 남기고, 틀린 설정마다 `core.errors.config_failure("mcp-tool", …)` 로 운영 알림. 응답은 도구 결과 그대로다.
- 호출자에게 가는 응답(확인 미리보기 등)은 바꾸지 않는다. 업무 모델 변경의 감사(`changes`, core.md 「필드 공개」 규칙)도 별개다.

### 읽기 도구 감사 `AUDIT_READ_TOOLS`

읽기 도구(`read_only=True`)는 호출이 잦아 감사 행이 불어난다. `MCP["AUDIT_READ_TOOLS"]`:

| 값 | 읽기 도구 **성공** 호출 |
|---|---|
| `"all"`(기본, 지금) | 모두 남긴다 |
| `"off"` | 남기지 않는다 |
| `0`~`1` 의 수 | 그 비율로 남긴다(샘플링) — 호출마다 난수 한 번, `draw < 비율` 이면 남김. 난수원은 `mcp.conf.use_random(fn)` 으로 시험이 바꾼다 |

- 대상은 `read_only=True` 도구의 `outcome=ok` 뿐이다. **실패·인자 거부·도구 오류는 읽기 도구라도 항상 남기고**, 쓰기 도구는 이 설정과 무관하다.
- 스코프 거부의 보안 기록(`record_security`)은 이 설정과 무관하게 그대로 남는다.
- 그 밖의 값(`"some"`, 범위 밖 수, 불리언)은 시스템 점검 오류 `kit_mcp.E002`. 검사를 건너뛴 런타임에서 틀려도 호출 머리에서 읽어 전부 남기고 운영 알림(위 「감사 인자 제한」 끝).

### 호출 감사 대체 `CALL_AUDIT`

이미 자기 감사 표를 가진 앱이 키트의 `mcp.tool.called` 행 대신 `begin`·`finish` 한 쌍을 쓰게 한다. 점 경로는 두 함수를 가진 **모듈**, 또는 `begin`·`finish` 속성을 가진 **객체**(클래스면 호출마다 인자 없이 만든 인스턴스 — 호출 사이 상태가 필요하면 모듈이나 만들어 둔 객체를 가리킨다)를 가리킨다.

| 호출 | 부르는 때 | 넘기는 값 |
|---|---|---|
| `begin(entry, context, arguments, stage) -> handle \| None` | 도구를 찾은 직후, 인자 검사·**스코프 검사보다 먼저**. 호출마다 한 번 | `context` 는 처리기와 같은 `ToolContext`(`request`·`state` 로 앱이 값을 읽고 쓴다 — `state` 는 `begin`·처리기·미리보기·`finish` 가 같은 dict) |
| `finish(handle, context, outcome, code)` | 호출의 **모든 끝**(성공·인자 거부·도구 오류·확인 거부·확인 발급·승인 큐 제안·**스코프 거부**)에서 한 번 | `handle` 은 `begin` 이 돌려준 값. `begin` 이 `None` 이어도 `finish(None, …)` 는 불린다 |

- `stage`: `"call"`(처리기를 실행 — `confirm="app"` 도구와 확인 토큰을 실은 두 번째 호출 포함), `"preview"`(`confirm=True` 도구의 첫 호출 — 미리보기와 확인 토큰을 냄), `"propose"`(`approval="human"` — 승인 큐 제안). 값 집합은 이 셋이다(`mcp.call_audit.STAGES`).
- `outcome`·`code` 는 위 「감사」의 `meta.outcome`·`meta.error` 와 같은 값이다. 스코프 거부는 `("denied", "insufficient_scope")`.
- 읽기 도구(`read_only`)를 남길지는 `begin` 이 `entry` 를 보고 정한다(`None` 을 돌려 생략). 설정되면 **키트의 호출 감사 행(`mcp.tool.called`)은 읽기·쓰기 도구 모두, 위 모든 길에서 남지 않는다.** `AUDIT_READ_TOOLS` 는 쓰이지 않는다(설정하면 경고 `kit_mcp.W002`).
- **스코프 거부의 보안 기록(`record_security`)은 그대로 남는다.** 이를 끄는 설정은 없다(보안 기록은 항상 — 「두 저장 경로」).
- **`AUDIT_ARGS` 제한을 물려받는다.** `begin` 의 `arguments` 는 원문이 아니라 위 「감사 인자 제한」을 거친 사본이다 — 목록 밖 값은 `{"len": n}`, `secret` 이름 값과 `SecretStr` 은 `***`, 검사에 떨어진 호출(스코프 거부 호출 포함)은 모든 값이 `***`. 항목이 없으면 지금처럼 전체(`secret` 가림만). 설정이 틀리면 모든 값 `{"len": n}`. 키트가 넘기는 `arguments` 는 대체 구현이 와도 제한 밖 값 원문이 아니다. 단 `begin`·`finish` 에 같이 가는 `context.request`(요청 원문 — 헤더·본문)·`context.confirm_token`(앱 확인 토큰 원문)은 원문이다 — 이를 감사 저장소·로그에 쓸지는 **대체 구현이 다룰 책임**이다(키트가 가리지 않는다). 사본이라 훅이 값을 고쳐도 키트 쪽에 번지지 않는다.
- **훅이 실패해도 도구 결과·감사가 빠지지 않는다**(실패 시 닫힘):
  - `begin` 이 예외 → 도구를 **실행하지 않고** JSON-RPC `-32603`(`Internal error`, 내용 없음). 스코프 판정은 훅에 기대지 않으므로 스코프 밖이면 그대로 403/`-32003` + 보안 기록. 키트 감사 행 `outcome="audit_failed"`, `error="call_audit_failed"`, `meta.call_audit="begin_failed"`(`args` 는 위 제한을 거친 사본)가 대신 남는다. `finish` 는 불리지 않는다(`begin` 짝이 없다). 운영 알림 `kit_ops_alert`(경계 `mcp-call-audit`).
  - `finish` 가 예외 → 응답은 **바뀌지 않는다**. 같은 알림과 함께 키트 감사 행(실제 `outcome`·`error`, `meta.call_audit="finish_failed"`)이 대신 남는다(**훅 실패로 대신 남기는 행은 `AUDIT_READ_TOOLS` 샘플링을 하지 않는다 — 읽기 도구 성공 호출도 언제나 남긴다.** 안 그러면 호출이 훅·키트 어느 쪽에도 남지 않는다). 스코프 거부는 보안 기록이 이미 있어 행을 더하지 않는다.
  - 점 경로를 읽지 못하거나 한 쌍이 아니면 시스템 검사 오류 `kit_mcp.E005`, 검사를 건너뛴 런타임에서는 **키트 감사 행으로 닫고**(훅 없이) 운영 알림.
- 단일·배치, 동기·비동기 엔드포인트 모두 같다.

| 보안 기록 동작 | 사유 | `meta` |
|---|---|---|
| `<도구 스코프>` | `scope` | `tool`, `via`, `outcome` |
| `mcp.origin` | `origin` | `origin`(200자까지) |
| `mcp.confirm` | 「재확인」의 거부 사유 | `tool` |
| `auth.token.rejected` | auth.md 「토큰 검증」, `aud` 가 다르면 `audience` | |

## 데모

`django/example/booking/mcp_tools.py` — 예약 `ModelToolset`: `list_bookings`·`get_booking`(스코프 `booking.read`),
`update_booking`(스코프 `booking.update`, 쓰기 필드 `memo`·`starts_at`, 재확인). 서비스는 `booking.services.update`(담당 강사 객체 규칙).
상태·수업·금액은 MCP 로 바꾸지 않는다 — `invalid_args`. HTTP 목록과 같은 목록 정의(`booking.lists.BOOKINGS`)라 필드 공개·검색 규칙이 같다.

시나리오 시험(`example/tests/test_mcp_demo.py`): claude.ai CIMD 고정본 클라이언트가 원장 동의로 `resource=…/mcp` 토큰을 받아 initialize → tools/list → `list_bookings`.
`/api` 용 토큰은 `/mcp` 에서 401, `/mcp` 용 토큰은 `/api` 에서 401.
이어서 cursor 로 두 쪽 넘기기·위조 cursor·다른 학원 예약 `not_found`·허용 목록 밖 필드 거부, 메모·시간 고치기를 미리보기 → 확인 토큰 → 실행,
인자 바꿔치기·재사용·301초 뒤 만료 거부.

벡터: `spec/vectors/mcp/2025-11-25/transport.json`(전송), `model-tools.json`(모델 도구·cursor·재확인).

## 시험 도구

`tests/mcp.py`(저장소 시험): `mcp_settings(mcp, resources)`, `kit_token(user, client, tenant, scope=, resource=)`(동의 화면 없이 키트 발급 토큰), `rpc(method, params)`, `post(client, body, token=)`.
두 입구 공용 시험 표: `send(entry, body, …)`(`entry` = `sync`·`async`), 루트 `conftest.py` 의 `mcp_entry` 매개변수가 `ENTRIES` 로 시험을 두 번 돌린다. `app_mcp(**설정)`·`send_as(entry, body, scopes)` 는 주체 해석기로 토큰 없이 주체를 정한다(`tests/mcp_principal.py`).
`sandcorp_kit.mcp.registry.registered(*tools)` 는 도구를 잠깐 더한다(시험 전용).

## 범위 밖(이 판)

resources·prompts·sampling, stdio, SSE, 세션 ID. `approval="human"`(사람 승인)은 K19.

## Spring(Kotlin) 판

같은 규약·벡터를 `spring/kit-mcp`(서블릿을 모르는 핵심)와 스타터(`KitMcpAutoConfiguration`·`KitMcpController`)가 따른다. Python 쪽 낱말은 이렇게 옮긴다.

| 규약 | Spring |
|---|---|
| `SANDCORP_KIT["MCP"]` | `sandcorp.kit.mcp.*`(`resource`·`allowed-origins`·`server-name`·`server-version`·`instructions`·`audit-args`·`audit-read-tools`·`list`·`path`·`server-secret`). `resource` 가 있어야 켜진다. 틀린 값(`E001`·`E002`·`E004`)은 시작 때 막고, 검사를 건너뛴 런타임은 규약대로 닫고 운영 알림. 엔드포인트 경로(`path`, 기본 `/mcp`)가 `resource` 경로 밖이면 시작 때 경고 `kit_mcp.W003` |
| `@tool`·`Tool` | `Tool`(`ArgSpec` 목록 — 인자 모델) 을 `McpTools` 빈이 낸다. 인자 형은 `ArgType`(글·정수·실수·Decimal·불리언·선택지·ISO 시각·날짜·UUID·글 사전)이고 `inputSchema` 는 거기서 나온다. 검사 규칙(모르는 키·타입·범위 위반 → `-32602 invalid_args`)·`ToolContext`(`principal`·`tenant`·`clock`·`requestId`·`access`·`request`·`state`·`confirmToken`)는 같다 |
| `PRINCIPAL_RESOLVER` | `PrincipalResolver` 빈(동기). 규칙(`via=mcp` 고정·테넌트 불변식·실패 시 500 `internal_error`)은 같다 |
| `CALL_AUDIT` | `CallAudit` 빈(`begin`·`finish`). 실패 시 닫힘 규칙·`AUDIT_ARGS` 제한을 물려받는 것 모두 같다 |
| `approval="human"` | `ProposalQueue` 빈(ai 모듈이 구현, S07). 빈이 없으면 그 도구는 호출 때 `internal_error` + 운영 알림 |
| `ModelToolset` | JPA 엔티티 + `ListSpec`(`runKeyset` 이 keyset cursor) + 서비스 람다(`update`·`create`·`ModelAction`). 쓰기 필드는 JPA 속성에서 형·널 허용·길이를 읽는다 |
| 확인 토큰 | `HMAC-SHA256`(서버 비밀·솔트 `sandcorp_kit.mcp.confirm`), 쓴 `jti` 는 `kit_mcp_usedconfirmtoken`. `ConfirmTokens.purgeUsed()` 가 만료 기록을 지운다(주기 작업은 jobs 의 몫 — Spring 판에 jobs 가 없어 앱이 부른다) |
| keyset cursor | `ListSpec.runKeyset` — `base64url(JSON {q, v})` `.` `base64url(HMAC-SHA256)`, 서명은 글 그대로 견준다 |

Spring 판의 차이(명세와 다른 점은 아니고, 이 언어에서 뜻이 없는 것):

- `async_endpoint`·`ATOMIC_REQUESTS` 절은 해당 없음 — 서블릿 입구 하나이고 도구는 트랜잭션으로 감싸지 않는다(규약 그대로). 읽기 전용 모델 도구만 읽기 트랜잭션 안에서 돈다.
- 쓰기 도구 처리기 본문의 `.save(` 글자 검사(등록 오류)는 JVM 에서 본문 소스가 없어 하지 않는다. 모델 도구의 쓰기는 서비스 람다만 부른다.
- 인자는 엄격하게 읽는다(`"5"` 를 정수로 받지 않는다).
- 데모 `update_booking` 의 서비스는 `BookingService.updateFields`(메모·시간만, `starts_at: null` 은 지우기).
- 응답의 `starts_at` 같은 시각은 UTC `Instant` 의 ISO 8601(`2026-03-02T01:00:00Z`)이다.
