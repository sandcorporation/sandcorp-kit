# perm — 권한 스코프·역할·초대 링크

벡터: [`vectors/perm/`](../vectors/perm/).
HTTP 규약: [`openapi/perm.yaml`](../openapi/perm.yaml). 이벤트: `perm.role.changed`([`events.md`](../events.md)).
의존: core, audit. 클라이언트 서비스 역할(`ClientRoleAssignment`)은 K09.

## 설정

```python
INSTALLED_APPS = [..., "sandcorp_kit.core", "sandcorp_kit.audit", "sandcorp_kit.perm"]
MIDDLEWARE = [
    ...,
    "sandcorp_kit.audit.middleware.AuditMiddleware",
    "sandcorp_kit.core.middleware.TenantMiddleware",
    "sandcorp_kit.perm.effective.ScopeMiddleware",   # TenantMiddleware 뒤
]
SANDCORP_KIT = {
    "PERM": {"ROLES": {
        "admin": {"name": "원장", "scopes": ["role.*", "member.manage", "audit.read", "booking.*"]},
        "staff": {"name": "강사", "scopes": ["booking.read", "booking.update"]},
        "tutor": {"name": "튜터", "scopes": ["booking.read"]},   # 기본 넷 밖 → 전역 역할
    },
    "INVITE_DAYS": 7,                              # 초대 링크 기한(1 이상의 정수)
    "INVITE_CHECK": "myapp.invites.refuse",        # 받기 직전의 앱 거절(생략하면 없음) — 「초대 링크」
    },
}
```

## 스코프 문법

| 값 | 뜻 |
|---|---|
| `<자원>.<동작>` | 구체 스코프. 자원·동작은 소문자 `[a-z_]+`(예: `booking.read`, `student.read_contact`) |
| `<자원>.*` | 그 자원의 모든 동작 |
| `*` | 모든 스코프 |

- 가진 쪽(역할·토큰·`Principal.scopes`)은 와일드카드를 쓸 수 있고, 요구하는 쪽(`check`·`read_scope`)은 언제나 구체 스코프다.
  요구 쪽에 와일드카드·틀린 문법을 넣으면 프로그램 오류다.
- **보유**: `*`, `<자원>.*`, 그 스코프 자신 중 하나를 가지면 가진 것이다. 자원 이름은 마디로 비교한다(`book.*` 는 `booking.read` 를 덮지 않는다).
- **덮음(위임 상한)**: 패턴 `p` 를 덮는 것은 `*`, `p` 자신, 그리고 `p` 가 `<자원>.…` 일 때 `<자원>.*`. `booking.*` 는 `booking.read`+`booking.update` 로 덮이지 않는다(뒤에 생길 동작까지 주는 것이므로).
- **교집합**: 두 집합의 패턴 짝마다 한쪽이 다른 쪽을 덮으면 좁은 쪽을 남긴다. 결과와 역할 스코프는 다른 패턴이 덮는 패턴을 뺀 꼴로 저장한다.
- 키트 자신의 스코프: `role.read`(역할 목록), `role.manage`(복제·편집), `member.manage`(배정·해제·멤버십 비활성·되살리기·초대 만들기와 취소), `audit.read`(감사 타임라인, audit 모듈).

## 데이터 모델

### Role

| 필드 | 형 | 규칙 |
|---|---|---|
| `tenant` | Tenant FK 또는 null | null 이면 전역 역할(코드 선언) |
| `key` | 문자열 `[a-z][a-z0-9_]{0,62}` | (`tenant`, `key`) 고유. 테넌트 역할 키는 전역 역할 키와 겹칠 수 없다 |
| `name` | 문자열 1–200자 | |
| `scopes` | 스코프 패턴 배열 | 정렬, 덮이는 패턴 없음 |
| `system` | 참·거짓 | 기본 역할 `owner`·`admin`·`staff`·`viewer` |

### RoleAssignment

| 필드 | 형 | 규칙 |
|---|---|---|
| `membership` | Membership FK | (`membership`, `role`) 고유 |
| `role` | Role FK | 전역 역할이거나 멤버십과 같은 테넌트의 역할 |
| `granted_by` | 내부 사용자 또는 null | 배정한 사람(시스템 주체면 null) |
| `granted_at` | 시각 | |

### Invite

`TenantScoped`. 토큰으로 테넌트를 찾는 한 번만 `unscoped`(감사 `core.unscoped`, 토큰·해시 없음)로 읽는다.

| 필드 | 형 | 규칙 |
|---|---|---|
| `tenant` | Tenant FK | |
| `token_hash` | 64자 | 토큰의 SHA-256(hex), 고유. 토큰은 저장하지 않는다 |
| `role` | Role FK | 받을 때 붙는 역할 하나. 역할을 지우면 초대도 지워진다 |
| `created_by` | 내부 사용자 또는 null | 초대한 사람(기계 주체면 null) |
| `inviter` | Membership FK 또는 null | 만든 주체가 멤버십으로 움직였으면 그 멤버십 |
| `by_owner` | 참·거짓 | 만든 때 주체가 owner 였는가 |
| `created_at`·`expires_at` | 시각 | 기한 = 만든 때 + `INVITE_DAYS` |
| `canceled_at`·`used_at` | 시각 또는 null | |
| `used_by` | 내부 사용자 또는 null | 받은 사람 |

## 초대 링크

`sandcorp_kit.perm.invites`. 링크 주소와 화면은 앱 몫이고 키트는 토큰만 돌려준다.

```python
create_invite(principal, role_key) -> CreatedInvite(invite, token)   # member.manage, 문맥 테넌트
cancel_invite(principal, invite_id) -> Invite                        # member.manage, 문맥 테넌트
peek_invite(token) -> InvitePreview(tenant, invited_by, role, expires_at)   # 테넌트 문맥 밖
accept_invite(principal, token) -> AcceptedInvite(tenant, membership, joined)  # 테넌트 문맥 밖
lock_user(user_id)                                                   # 받기가 쓰는 사용자 행 잠금
```

- 토큰은 32바이트 난수(43자)이고 `create_invite` 의 반환값에만 있다. 감사 기록·로그·오류에 토큰과 해시를 남기지 않는다.
- 받는 것은 로그인한 사람의 웹 세션(`iss=kit:session`)뿐이다. 토큰 위임·클라이언트·기계 주체는 403 `forbidden`.

### 쓸 수 없는 링크

| 답 | 뜻 |
|---|---|
| 404 `not_found` | 없는 토큰. 취소에서는 다른 테넌트의 초대도 이것이다 |
| 409 `invite_unusable`, `reason="used"` | 이미 쓴 초대 |
| 409 `invite_unusable`, `reason="canceled"` | 취소했거나, 초대한 사람이 그 역할로 초대할 권한을 잃었다 |
| 409 `invite_unusable`, `reason="expired"` | `expires_at` 부터 |
| 409 `invite_unusable`, `reason="removed"` | 받는 사람을 그 초대를 만든 뒤(같은 때 포함) 내보냈다. `accept_invite` 만 안다 |
| 403 `tenant_forbidden` | 정지된 테넌트 |

### 받기

한 트랜잭션에서 초대 행 → 사용자 행(`FOR NO KEY UPDATE`) → 멤버십 행 차례로 잠그고 다시 읽는다. 위에서부터 판단한다.

1. 이미 `active` 구성원 → 아무것도 바꾸지 않고 `joined=False`. 초대는 남는다(쓴·취소한 링크여도 같다).
2. 쓸 수 없는 링크 → 위 표.
3. 내보낸 뒤의 옛 초대 → `removed`.
4. owner 배정이 남은 멤버십을 owner 아닌 사람의 초대로 받기 → 403 `role_protected`(`owner_only`).
5. 앱의 거절(`INVITE_CHECK`).
6. 멤버십을 만들거나 `active` 로 바꾸고, **남아 있던 배정을 모두 지운 뒤** 초대의 역할만 붙인다. `used_at`·`used_by` 를 적는다.

- **앱의 거절**: `check(invite, user) -> None`. 초대의 테넌트 문맥과 받기 트랜잭션 안에서 부르며 `KitError`(예: `Conflict(..., code="other_academy")`)를 올리면 모두 롤백되고 초대는 남는다. 사용자 행을 잠근 뒤라 한 사람이 서로 다른 초대를 겹쳐 받아도 앞의 결과를 본다. 같은 정책을 거는 앱의 다른 길(테넌트 만들기)은 같은 트랜잭션에서 `lock_user` 를 먼저 부른다.
- **초대한 사람의 권한**: 역할 규칙(④·①)은 만들 때와 받을 때(살펴보기 포함) `assign_role` 과 같은 함수로 본다. 받을 때는 초대한 멤버십이 지금도 `member.manage` 를 갖고 그 역할을 줄 수 있어야 하며, 초대를 만든 뒤 내보낸 적이 없어야 한다. 멤버십 없이 만든 초대(운영 명령·클라이언트)는 만들 때만 본다.
- **내보낸 시각**: `Membership.disabled_at`(core)을 본다. `disable_membership` 처럼 `save` 로 끄면 남는다. `QuerySet.update(status=…)` 나 멤버십 행 삭제로 내보내면 이 보호가 없다.
- **단일 모드·서브도메인**: 테넌트 문지기는 문맥 테넌트의 `active` 가 아닌 사람의 요청을 뷰 전에 403 으로 막는다. 살펴보기·받기 요청은 테넌트 후보(머리·서브도메인) 없이 보낸다. 단일 모드에서는 내보낸 사람이 HTTP 입구까지 오지 못한다.

## 역할 선언

- 기본 역할 넷은 언제나 있다. 선언은 이름·스코프를 바꾼다. `owner` 의 스코프는 `["*"]` 로 고정이다(다르면 설정 오류).
- 기본 넷 밖의 키는 전역 역할(`system=False`)이 된다.
- 키트 기본값: owner `*`, admin `role.read`·`role.manage`·`member.manage`·`audit.read`, staff·viewer 없음.
- `migrate` 끝(`post_migrate`)에 선언을 DB 로 옮긴다: 선언된 키는 만들거나 이름·스코프를 맞추고, 선언에서 빠진 전역 역할은 **배정이 없을 때만** 지운다.
- 틀린 키·스코프 문법은 시작할 때 설정 오류다.

## 실효 스코프

| 주체 | 실효 스코프 |
|---|---|
| 세션 사용자 | 문맥 테넌트 멤버십에 배정된 역할 스코프의 합집합. 멤버십이 `active` 가 아니면 빈 집합. 다른 테넌트의 역할은 셈하지 않는다 |
| OAuth 토큰(사용자 위임) | 토큰 스코프 ∩ 그 사용자의 **현재** 역할 스코프(`delegated_scopes`). 위임은 권한을 늘리지 못하고, 역할을 빼면 다음 요청부터 줄어든다 — Django 는 `sandcorp_kit.auth.resource` |
| 클라이언트(`client_credentials`) | 토큰 스코프 ∩ 그 클라이언트에 테넌트별로 배정한 역할(`ClientRoleAssignment(client, tenant, role)`)의 스코프. 배정이 없으면 빈 집합 |
| AI | K18(설계 M1) |

Django: `ScopeMiddleware` 가 요청마다(질의 1회) 세션 주체(`iss=kit:session`)의 `scopes` 를 채운다. 다른 주체는 그대로 둔다.

## 판단

```python
from sandcorp_kit.perm.check import check, filter, require, require_scope, current_principal

check(principal, "booking.update", booking)   # → ALLOWED 또는 Denied(reason) — 기록하지 않는다
require(principal, "booking.update", booking) # 거부면 보안 기록 + 403 insufficient_scope
filter(principal, "booking.update", qs)       # check 가 허가할 행만 남긴 쿼리셋 — 기록하지 않는다

@require_scope("booking.read")                # 로그인 없으면 401, 스코프 없으면 403 + 보안 기록
def booking_list(request): ...
```

- 순서: 실효 스코프 → 스코프 → 객체 규칙 → 테넌트. 거부 까닭 `reason` 은 `scope`·`rule`·`tenant`.
  `obj` 를 넘겼고 (스코프, `type(obj)`)에 규칙이 있으면 모두 참이어야 한다(아니면 `rule`).
  `obj` 에 `tenant_id` 가 있고 주체의 `tenant_id` 와 다르면 `tenant`.
- `filter` 는 같은 순서를 쿼리로: 스코프가 없으면 빈 쿼리셋, 규칙의 쿼리 필터를 모두 걸고,
  모델에 `tenant` 가 있으면 주체의 `tenant_id` 행만. 목록에서 빠지는 것은 거부가 아니라 기록하지 않는다.

### HTTP — `perm.http.router(<요청 → 주체>)`

`api.add_router("kit/perm/", router(principal_of))`(extra `ninja`, `spec/modules/core.md` 「HTTP(django-ninja)」). 규약: [`openapi/perm.yaml`](../openapi/perm.yaml). `auth` 는 로그인까지만이고 스코프는 서비스가 본다.

### 화면 메뉴

`GET /kit/perm/me/` → `{"tenant", "scopes"}`(로그인만, 실효 스코프 정렬). 관리 화면(`@sandcorp-kit/ui` `AppShell`)은
이 목록으로 메뉴를 숨긴다. 숨김은 표시일 뿐이다 — 각 길은 스스로 다시 검사한다.

## 객체 규칙

```python
from sandcorp_kit.perm.rules import rule

@rule("booking.update", Booking)
class OwnCourseOnly:
    @staticmethod
    def test(principal, booking) -> bool: ...          # 객체 하나
    @staticmethod
    def filter(principal, qs) -> QuerySet: ...         # 같은 뜻의 쿼리
```

- 규칙 = (구체 스코프, 모델)에 거는 `test`·`filter` **짝**. 둘 중 하나라도 없거나 스코프가 와일드카드면 등록할 때
  `ImproperlyConfigured`. 같은 (스코프, 모델)에 여럿이면 모두 통과해야 한다(AND). 등록은 앱 `ready()` 에서 모듈을 불러서.
- 규칙은 스코프를 가진 주체에만 불린다. 「모두 고칠 수 있는」 주체는 규칙 안에서 더 넓은 스코프(예: `booking.update_any`)로 연다 —
  규칙 밖 예외(주체 종류 면제 등)는 없다.
- 두 함수는 같은 답이어야 한다: 어떤 주체·행이든 `check(p, s, row)` 허가 ⇔ `row ∈ filter(p, s, qs)`.
  구현은 주체×객체 짝을 모두 도는 속성 시험으로 이것을 확인한다.
- 거부는 `require` 가 보안 기록 1건(action = 스코프, `meta.reason = "rule"`, 대상 = 그 객체)으로 남긴다.
- `check` 는 판단만 한다(화면 버튼 표시 등). 막는 길(`require`·`@require_scope`)은 거부마다 보안 기록 1건 —
  action 은 요구한 스코프, `meta.reason` 은 거부 까닭. 업무 트랜잭션이 롤백돼도 남는다(audit 「두 저장 경로」).
- `require` 는 주체에 `tenant_id` 가 없으면 먼저 문맥 테넌트를 요구한다 — 다중 모드에서 문맥이 없으면 400 `tenant_required`(역할은 테넌트마다다).

## 보호 규칙

권한 상승 경계다. 어기면 403 `role_protected` 와 보안 기록(action = 동작의 스코프 `member.manage`·`role.manage`,
`meta.reason` = 규칙 이름, `meta.role`·`meta.membership`). 거부는 업무를 바꾸지 않는다. 여럿 걸리면 아래 순서의 앞 것이다.

| 순서 | 규칙(`reason`) | 걸리는 동작 | 내용 |
|---|---|---|---|
| 1 | `global_role` ③ | 고치기 | 전역(`tenant=null`)·기본(`system`) 역할은 고치지 못한다. 복제해서 쓴다 |
| 2 | `self_role` ② | 배정·해제·비활성·되살리기·고치기 | 자기 멤버십(같은 `user_id`)의 배정·해제·비활성·되살리기, 자기가 가진 역할 고치기 |
| 3 | `owner_only` ④ | 배정·해제·비활성·되살리기·초대 만들기·취소·받기 | owner 역할의 배정·해제·초대·초대 취소, owner 멤버십의 비활성·되살리기(초대로 돌아오기 포함)는 owner 만 |
| 4 | `delegation_ceiling` ① | 배정·복제·고치기·초대 만들기 | 배정·초대할 역할·복제할 원본·고친 결과의 스코프가 편집자 실효 스코프로 **덮여야** 한다 |
| 5 | `last_owner` ⑤ | owner 해제·owner 비활성 | 테넌트의 owner 배정 행을 모두 `SELECT … FOR UPDATE`(pk 순, JOIN 없이)로 잠근 뒤, 대상을 뺀 활성 owner 가 0 이면 거부. owner 둘이 동시에 서로 강등해도 하나만 성공 |

- 스코프 검사(`role.read`·`role.manage`·`member.manage`)가 먼저다 — 없으면 `insufficient_scope`.
- 다른 테넌트의 역할·멤버십은 없는 것과 같다(404 `not_found`). 틀린 스코프 문법·키·이름은 400 `invalid_args`, 이미 있는 키로 복제하면 `fields.key = ["taken"]`.
- 이미 있는 배정·없는 배정의 배정·해제는 아무것도 바꾸지 않고 성공한다.
- `kind` 가 `system`·`job` 인 주체(운영 명령)는 사람이 아니므로 ② 에 걸리지 않고 ④ 에서 owner 로 본다. ①·③·⑤ 는 그대로다.
- Django: 위반은 업무 트랜잭션이 롤백된 **뒤** 기록한다 — SQLite(같은 연결에 기록)에서도 남는다.

## 변경 기록

모두 업무와 같은 트랜잭션의 감사 행(`record_change`)과 신호 `perm.role.changed` 다.

| 동작 | 감사 action | target | changes |
|---|---|---|---|
| 배정 | `perm.role.assigned` | `membership` | `roles: [이전 키 배열, 이후 키 배열]`, `meta.role` |
| 해제 | `perm.role.unassigned` | `membership` | 같음 |
| 복제 | `perm.role.created` | `role` | `key`·`scopes`(`[null, 값]`), `meta.from` |
| 고치기 | `perm.role.updated` | `role` | 바뀐 `scopes`·`name` |
| 멤버십 비활성 | `perm.membership.disabled` | `membership` | `status` (신호 없음) |
| 멤버십 되살리기 | `perm.membership.enabled` | `membership` | `status` (신호 없음) |
| 초대 만들기 | `perm.invite.created` | `invite` | `role`·`expires_at`(`[null, 값]`) |
| 초대 취소 | `perm.invite.canceled` | `invite` | `canceled_at` |
| 초대 받기 | `perm.invite.accepted` | `invite` | `used_at`, `meta.membership`·`meta.role` |
| 초대 받기 | `perm.role.assigned` | `membership` | `status`·`roles`, `meta.role`·`meta.invite`. 신호는 `assigned`, 지운 역할마다 `unassigned` |

## 데모

| 역할 | 스코프 |
|---|---|
| owner(원장 위) | `*` |
| admin(원장) | `role.*`·`member.manage`·`audit.read`·`booking.*`·`student.*`·`course.*` |
| staff(강사) | `booking.read`·`booking.update`·`audit.read` (자기 수업만 — 객체 규칙) |
| viewer(열람자) | `booking.read` |

- `GET /api/bookings`·`GET /api/bookings/<id>` 는 `booking.read`, `PATCH`·수업 바꾸기는 `booking.update`, 확정은 `booking.confirm` 도.
  학생 연락처(`student.read_contact`)는 admin 만 본다.
- 객체 규칙 `OwnCourseOnly`(`booking.update`, `Booking`): 예약 수업의 담당 강사(`Course.instructor` 멤버십)이거나
  `booking.update_any`(원장은 `booking.*` 로 가짐)가 있어야 고치기·수업 바꾸기가 된다. 아니면 403 + 보안 기록 `reason = "rule"`.
- 열람자는 목록만 — 고치기·감사 타임라인·역할 목록은 403. 강사는 고치되 확정하지 못한다.
- 원장은 `/kit/perm/` 으로 역할을 나누지만 기본 역할 고치기·자기에게 배정·owner 배정·자기보다 넓은 역할 편집이 모두 거부되고 보안 기록이 남는다.
- 초대 링크: 원장이 `/kit/perm/invites/` 로 링크를 만들고, 받은 사람은 로그인해 `peek/`·`accept/` 를 테넌트 머리 없이 부른다. 앱의 거절은 `booking.invites.one_academy_only`(한 사람은 학원 하나 — 409 `other_academy`).
