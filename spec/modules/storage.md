# storage — 파일 저장소 (M11, `kit_storage`)

로컬·S3 호환 저장소를 한 인터페이스로 쓰고, 권한 확인 뒤 서명된 주소로 주고받는다. Django `Storage` API와 별개다 — 앱 모델은 `KitFileField` 로 `StoredFile` 을 가리킨다. HTTP 규약: [`openapi/storage.yaml`](../openapi/storage.yaml). 이벤트: `storage.file.ready`·`storage.file.deleted`([`events.md`](../events.md)). 설치: extras `s3`(boto3, 어댑터 `s3` 만).

## 어댑터 — Slot `storage.backend`

단수 자리, `per_tenant` 아님(테넌트는 키 접두어로 갈린다). 바인딩이 없으면 암묵 `fake` — `DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 밖에서는 해석이 거부된다(E152).

| 어댑터 | 옵션(계정) | 뜻 |
|---|---|---|
| `fake` | — | 메모리. 시험·데모. `signed_url` 은 `local` 과 같은 HMAC 주소 |
| `local` | `ROOT`(필수, 비밀 아님), 선택 `SIGNING_KEY`(비밀 — 없으면 `SECRET_KEY` 에서 소금을 쳐 뽑는다) | 디스크. Django 뷰(`o/<key>`)가 HMAC 서명 주소를 받는다 |
| `s3` | `BUCKET`·`REGION`·`ACCESS_KEY_ID`·`SECRET_ACCESS_KEY`(비밀), 선택 `ENDPOINT_URL` | AWS·NCP Object Storage·R2·MinIO. boto3 는 어댑터 모듈 안에서만 import(없으면 어댑터를 만들 때 501 `feature_unavailable`) |

`StorageBackend`: `put(key, stream, content_type) → Stat`, `open(key) → 청크`(없으면 `ObjectMissing`), `stat(key) → Stat(size, etag)`, `delete(key)`(없어도 오류 아님), `signed_url(key, method=GET·PUT, expires=300, filename=None, limits=None)`, `copy(src, dst, if_match)`(능력 `server_copy` — 원본 지금 `etag` 가 다르면 `CopyRefused`). `PutLimits(content_type, length)` 는 서명에 들어가는 형식·**정확한** 길이(S3 presigned PUT 은 상한을 못 건다).

`s3` 관문 밖 방어(M0.2 ③): 끝점·지역은 계정 옵션에서만, `Config(proxies={})`(환경 프록시를 따르지 않는다), 3xx·지역 힌트 오류는 `needs-retry.s3` 첫 번째 처리기(`refuse_redirect`)가 `Transient` 로 끊는다(리다이렉트를 따라가지 않는다). 어댑터 `repr` 에는 비밀이 없다.

## StoredFile

`id`(ULID), `tenant`, `key`(불변 키 `<tenant>/<purpose>/<ULID>`, 유일), `incoming_key`(`<tenant>/_incoming/<ULID>`), `name`, `size`, `content_type`, `sha256`, `owner`(`user_id` 또는 `sub`), `purpose`, `related`, `retain_until`, `status`, `adapter`·`account_id`(바이트를 둔 어댑터·계정), `created_at`·`ready_at`·`deleted_at`. `key`·`incoming_key` 는 비공개 필드(`secret`)라 목록·내보내기에 나가지 않는다.

### 전이표 `storage.service.FILES`

| 상태 | 종류 | 간선 |
|---|---|---|
| `pending` | open | `ready`: pending → ready, `delete`: pending·ready → deleted |
| `ready` | open | `delete` |
| `deleted` | done | — |

## purpose

앱이 `purpose(name, max_size=, content_types=, write_scope=, read_scope=, retain=None)` 로 등록한다(`ready()` 나 모듈 최상위). 이름은 `[a-z][a-z0-9_]*`(63자), `_incoming` 은 쓸 수 없다. `write_scope` 는 올리기·지우기, `read_scope` 는 조회·내려받기 주소 — 구체 스코프(와일드카드 아님)여야 한다. 모르는 purpose → 400 `upload_rejected`(`fields.purpose=["unknown"]`). `retain` 이 있으면 ready 때 `retain_until = ready_at + retain`(파기는 privacy 모듈, M13).

## 올리기

1. **시작** `begin_upload` — `write_scope` 검사(`require`) → 크기(`0 < size ≤ max_size`)·형식(`content_types` 안)·`sha256`(소문자 16진 64자)·`name`(1~255자, `/`·`\` 없음) 검사. 어긋나면 400 `upload_rejected`, `fields` 에 칸별 코드(`too_large`·`invalid`·`not_allowed`). `pending` 행을 만들고 임시 키에 **서명된 PUT**(300초, `Content-Type`·`Content-Length` 가 서명에 포함)을 낸다.
2. **올리기** 클라이언트가 서명 주소로 임시 키에만 쓴다.
3. **complete** — `write_scope` 검사. 임시 객체를 **한 번 읽으며** 크기·sha256·머리 바이트를 계산하는 동시에 같은 바이트를 불변 키로 올린다(같은 스트림이라 읽는 도중 임시 객체를 덮어써도 소용없다). 선언과 다르면 불변 키 객체를 지우고 409 `upload_mismatch`(`reason` ∈ `missing`·`size`·`sha256`·`content_type`·`changed`). 맞으면 `pending → ready`, `ready_at`·`retain_until` 기록, `storage.file.ready` 발행, 임시 객체 삭제 — 쓰기·검증·전이·임시 객체 삭제가 **파일 행 잠금 안의 한 트랜잭션**이다(같은 파일의 동시 complete 는 줄을 서므로, 틀린 바이트를 읽다 실패한 쪽이 먼저 끝낸 쪽의 불변 객체를 덮어쓰거나 지우지 못한다). 이미 ready 면 그대로(멱등).
4. **형식 대조** 머리 바이트로 아는 형식(PNG·JPEG·GIF·PDF)은 선언과 같아야 하고, 선언이 아는 형식이면 머리도 그 형식이어야 한다(텍스트를 `image/png` 로 선언하면 거부). 모르는 형식은 대조하지 않는다.
5. **서버 복사(선택)** 설정 `STORAGE.SERVER_COPY=True` 이고 어댑터 능력에 `server_copy` 가 있을 때만: 검증 전에 본 `etag` 를 조건으로 조건부 서버 복사 → 복사본을 다시 읽어 크기·해시 재확인. 조건 실패(`CopyRefused`)나 재확인 불일치는 `upload_mismatch(reason=changed)`.
6. **불변 키** 에는 PUT 주소를 내지 않는다 — ready 뒤 덮어쓸 수 없다. 서명 발급은 모든 입구가 `service.sign` 한 곳을 쓴다: 키의 테넌트 접두어가 문맥 테넌트가 아니면, PUT 인데 임시 키가 아니면 403 `forbidden`.
7. **정리** 처리 안 된 올리기(`pending`)는 하루 뒤 정리한다 — 버킷 수명 주기 규칙(s3)이나 `manage.py kit_storage_sweep [--hours 24]`(local·fake). 정리는 행을 `deleted` 로 옮기고 `storage.file.deleted` 를 발행하며 불변·임시 키 객체를 지운다.

## 권한·내려받기

- `get_file` — 문맥 테넌트의 파일만. 다른 테넌트·지운 파일은 404(없는 것과 같다). 그다음 purpose 의 `read_scope`(쓰기 작업은 `write_scope`)를 파일 객체와 함께 `require` — 다른 사람의 파일이면 거부될 수 있다(`owner` 규칙은 perm 정책 몫).
- `download_url` — ready 만. 서명된 GET(300초, 내려받을 이름 포함). 응답 `{url, expires_in}`.
- `delete_file` — `write_scope`. `deleted` 로 옮기고 객체를 지운다. 이벤트 `storage.file.deleted`. 전이·사건·바이트 삭제는 한 트랜잭션이라 바이트 삭제가 실패하면 모두 되돌아가 행은 그대로이고 다시 지울 수 있다(「deleted 인데 원본이 남은」 상태가 없다).
- **기록 계정** 읽기(`read_bytes`)·서명(`download_url`)·complete·삭제는 모두 파일 행의 `adapter`·`account_id` 로 `resolve_recorded` 한다 — 지금 바인딩이 아니다(core.md 「기록 조회」). 그 계정이 설정에서 사라졌으면 `RecordedAccountMissing`(다른 계정으로 대신하지 않는다). 새 올리기(`begin_upload`·`put_bytes`)만 지금 바인딩을 쓰고 그 계정을 행에 적는다. 정리 `sweep` 도 같은 삭제 길이며 한 파일의 삭제 실패가 나머지를 막지 않는다(실패한 행은 pending 그대로).
- local·fake 서명 끝점 `GET·PUT o/<key>` 는 서명(HMAC-SHA256: 어댑터 계정·메서드·키·만료·형식·길이·이름)만 본다 — 세션·토큰을 받지 않는다. 서명이 틀리거나 만료되면 403 `bad_signature`(보안 기록, 어느 쪽인지 말하지 않는다). PUT 은 본문 형식·길이가 서명과 같아야 한다. GET 은 `Content-Disposition: attachment`·`nosniff`·`Cache-Control: private, no-store`.
- **서명 주소의 기준 주소** local·fake 의 `signed_url` 은 기본이 상대 경로다. `STORAGE.PUBLIC_BASE_URL` 이 있으면 앞에 붙여 절대 주소로 낸다 — HTTP 입구와 서비스 호출(`begin_upload`·`download_url`) 모두. 요청의 `Host` 머리에서 만들지 않는다. 값은 https origin(host 와 port)만이고 끝의 `/` 하나는 뗀다. host 는 `.` 으로 나눈 라벨(1–63자 영문·숫자·`-`, 앞뒤는 `-` 아님, 끝 `.` 허용) 또는 대괄호 IPv6, port 는 앞에 0 이 없는 1–65535 다. 그 밖(http, `DEBUG` 의 localhost 포함, 경로·쿼리·fragment·계정)은 기동 검사 `kit_storage.E001`(Error)이며 서명 시점에도 설정 오류다. 없거나 비우면 상대 경로다. 기준 주소는 **서명에 넣지 않는다** — 서버가 클라이언트가 쓴 origin 을 믿을 만하게 알 수 없고(요청 `Host`·프록시 머리), 호스트를 바꿔 써도 권한이 늘지 않으며, 설정을 바꿔도 이미 낸 주소가 통해야 한다. `s3` 는 자체 서명 절대 주소라 이 설정을 보지 않는다.
- `kit/storage/` 입구(데모 `config/urls.py`): `POST uploads`·`POST files/<id>/complete`·`GET files/<id>`·`GET files/<id>/download`·`DELETE files/<id>`·`GET·PUT o/<key>`. `api.add_router("kit/storage/", router(<요청 → 주체>))`(`storage.http`, `ninja` extra). `o/<key>` 는 CSRF 면제이고 본문을 해석하지 않는다 — PUT 은 조각으로 읽고 GET 은 흘려 보낸다. 서명 주소의 경로는 `kit-storage-object` 를 `kit_reverse` 로 만든다(core.md — Router 를 두 번 마운트하면 `URL_NAMESPACE` 가 있어야 한다).

## KitFileField

`KitFileField(purpose)` 는 `ForeignKey(kit_storage.StoredFile, on_delete=PROTECT, related_name="+")` 에 purpose 를 붙인 칸이다. 저장 전 검증(`validate`·`full_clean`)은 파일이 `ready` 이고 purpose 가 같아야 받는다(아니면 `invalid_file`). 교차 테넌트 FK 는 `TenantScoped.save` 가 막는다. 앱이 칸에 넣기 전에 `attach(principal, file_id, purpose)` 로 읽을 수 있는 ready 파일인지 확인한다(아니면 400 `upload_rejected` `fields.file=["invalid_file"]`).

## 설정

`SANDCORP_KIT["STORAGE"] = {"SERVER_COPY": False, "PUBLIC_BASE_URL": "https://example.test"}`(둘 다 선택. `PUBLIC_BASE_URL` 은 「서명 주소의 기준 주소」). 슬롯 바인딩은 `SANDCORP_KIT["SLOTS"]["storage.backend"] = "local"`, 계정 옵션은 `SANDCORP_KIT["ADAPTERS"]["storage.backend"]["local"]["default"]["OPTIONS"]`(M0.1). 데모는 환경 변수 `KIT_STORAGE_ROOT` 가 있으면 local, 없으면 암묵 fake.

## 오류

`upload_rejected`(400)·`upload_mismatch`(409, `reason`)·`bad_signature`(403, 보안) — core.md 「오류 계약표」. 서명·비밀·키는 오류 본문과 로그에 넣지 않는다.

## 범위 밖

바이러스 검사, 이미지 변환·썸네일, CDN. 개인정보 암호화·보관 만료 파기는 privacy 모듈(M13).
