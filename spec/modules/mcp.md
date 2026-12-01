# mcp — MCP 서버

의존: core, audit, perm, auth(자원 서버). 명세 원본은 `docs/design.md` §4 M3. extras `[mcp]`(pydantic).

## 설정

```python
SANDCORP_KIT["MCP"] = {
    "RESOURCE": "https://<고객 도메인>/mcp",   # 정규 URI — 토큰 `aud` 가 정확히 이것. AUTH["RESOURCES"] 에도 넣는다
    "ALLOWED_ORIGINS": ["https://claude.ai"],  # Origin 헤더가 있으면 이 목록 안이어야 한다
    "SERVER_NAME": "<서비스 이름>",            # initialize serverInfo
    "SERVER_VERSION": "0.1.0",
    "INSTRUCTIONS": "(선택) initialize instructions",
    "RESULT_SERIALIZER": "(선택) 도구 반환값 → JSON 값 함수 경로",
}
```

`RESOURCE` 가 없으면 요청 때 `ImproperlyConfigured`. 설정은 부를 때마다 읽는다.

Django: 앱 `sandcorp_kit.mcp`(라벨 `kit_mcp`), 주소 `path("", include(mcp_urls()))` → `/mcp`.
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
| 5 | Bearer 토큰 없음 | 401 `unauthenticated`, `WWW-Authenticate: Bearer resource_metadata="<보호 자원 메타데이터>"` |
| 5 | 토큰 거부(서명·만료·회수 등, auth.md 「토큰 검증」) 또는 `aud` ≠ `RESOURCE` | 401 `invalid_token`, `WWW-Authenticate: Bearer error="invalid_token", …` |
| 6 | JSON 이 아님 | 400 JSON-RPC `-32700` |
| 7 | 배열인데 배치를 받지 않는 판 / 빈 배열 / 배열 안에 `initialize` | 400 JSON-RPC `-32600` |
| 8 | 단일 메시지가 JSON-RPC 2.0 모양이 아님 | 400 JSON-RPC `-32600` |

그 뒤:

- 알림(`id` 없음)·응답만 담긴 POST → 202 빈 본문. 배치에 알림만 있어도 202.
- 요청 → 200 JSON-RPC 답. 배치는 요청마다의 답을 배열로(알림 자리는 빠진다).
- JSON-RPC 오류도 HTTP 200 + `error`. 예외: 단일 요청의 스코프 밖 도구 호출(「스코프」).
- 무상태라 `notifications/initialized` 전에 온 요청도 받는다.
- 받은 토큰을 다른 상류 API 로 넘기지 않는다.

## 프로토콜

| 메서드 | 답 |
|---|---|
| `initialize` | `protocolVersion`(낸 판이 지원 목록에 있으면 그대로, 아니면 `2025-11-25`), `capabilities: {"tools": {"listChanged": false}}`, `serverInfo: {name, version}`, `instructions`(설정이 있을 때) |
| `ping` | `{}` |
| `tools/list` | 실효 스코프로 부를 수 있는 도구만. 쪽 넘김 없음 |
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
| 인자 모델 밖 키, 타입·범위 위반 | `-32602` `invalid_args`, `data = {"error": "invalid_args", "fields": {<필드>: ["invalid_args"]}}` | `invalid_args` |
| handler 가 `ToolError(code, message)` | `result.isError = true`, `structuredContent = {"error": code, "message": message}` | `tool_error` |
| handler 안 객체 규칙 거부(`InsufficientScope`) | 같은 모양, `error = "insufficient_scope"` | `denied` |
| handler 안 다른 `KitError` | 같은 모양, `error = <코드>` | `tool_error` |
| handler 안 그 밖 예외 | 같은 모양, `error = "internal_error"`(예외 문장은 내보내지 않는다) | `tool_error` |
| 성공 | `content: [{"type": "text", "text": <JSON 문자열>}]`, 반환값이 객체면 `structuredContent` 도, `isError: false` | `ok` |

인자 모델 밖의 키는 조용히 버리지 않고 거부한다. handler 는 DB 트랜잭션 하나 안에서 돈다 — 실패하면 그 안의 쓰기는 되돌린다.
`RESULT_SERIALIZER` 가 있으면 반환값을 그 함수에 거친 뒤 직렬화한다.

### 스코프

`tools/list` 와 `tools/call` 모두 실효 스코프(토큰 스코프 ∩ 역할, perm.md)로 본다. 스코프 밖 도구를 부르면:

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
| handler | `(ctx, args) -> 반환값`. `ToolContext = (principal, tenant, clock, request_id)`, `principal.via = "mcp"` |

쓰기 도구(`read_only=False`)의 handler 는 업무 서비스 함수를 불러야 한다. handler 본문에 `.save(`·`.objects.create(`·`.delete(`·`.update(` 가 있으면 등록 오류(`ImproperlyConfigured`).

`manage.py kit_mcp_tools [--check]`: 줄마다 `<이름> <스코프> <read|write> <ok|unregistered>`.
`unregistered` 는 스코프가 `AUTH["SCOPES"]`(인가 서버가 내주는 스코프)에 없다는 뜻. `--check` 면 그런 도구가 있을 때 실패.

## 감사

도구 호출마다(스코프 거부 제외) 감사 1건, 업무 트랜잭션 밖에 쓴다 — 도구가 실패해도 남는다.

| 필드 | 값 |
|---|---|
| `kind` | `change` |
| `action` | `mcp.tool.called` |
| `result` | `ok` 면 `ok`, 아니면 `error` |
| `target_type`·`target_id` | `kit_mcp.tool`, 도구 이름 |
| `via` | `mcp` |
| `meta` | `tool`, `args`, `outcome`(`ok`·`invalid_args`·`tool_error`·`denied`), `ms`(정수), `error`(실패 코드) |

`args` 는 검사를 지난 인자(pydantic `SecretStr` 은 가린 값)에서 `secret` 필드 이름·`password` 의 값을 `***` 로 바꾼 것(core.md 「필드 공개」).
검사에 떨어진 호출은 키만 남기고 값은 모두 `***`.

| 보안 기록 동작 | 사유 | `meta` |
|---|---|---|
| `<도구 스코프>` | `scope` | `tool`, `via`, `outcome` |
| `mcp.origin` | `origin` | `origin`(200자까지) |
| `auth.token.rejected` | auth.md 「토큰 검증」, `aud` 가 다르면 `audience` | |

## 데모

`django/example/booking/mcp_tools.py` — `list_bookings`(스코프 `booking.read`, 읽기 전용). 인자 `q`(100자까지)·`status`(`""`·`requested`·`confirmed`·`cancelled`)·`page`(1 이상)·`page_size`(1–50).
HTTP 목록과 같은 목록 정의(`booking.lists.BOOKINGS`)를 써서 필드 공개·검색 규칙이 같다.

시나리오 시험(`example/tests/test_mcp_demo.py`): claude.ai CIMD 고정본 클라이언트가 원장 동의로 `resource=…/mcp` 토큰을 받아 initialize → tools/list → `list_bookings`.
`/api` 용 토큰은 `/mcp` 에서 401, `/mcp` 용 토큰은 `/api` 에서 401.

## 시험 도구

`tests/mcp.py`(저장소 시험): `mcp_settings(mcp, resources)`, `kit_token(user, client, tenant, scope=, resource=)`(동의 화면 없이 키트 발급 토큰), `rpc(method, params)`, `post(client, body, token=)`.
`sandcorp_kit.mcp.registry.registered(*tools)` 는 도구를 잠깐 더한다(시험 전용).

## 범위 밖(이 판)

resources·prompts·sampling, stdio, SSE, 세션 ID. `ModelToolset`·`confirm_token` 은 K12, `approval="human"` 은 K19.
