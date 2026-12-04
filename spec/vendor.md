# 납품 묶음 (`vendor/`)

만드는 도구는 `tools/kit-vendor`(`tools/kit_vendor.py`).

## 자리

| 경로 | 내용 | 언제 |
|---|---|---|
| `vendor/python/sandcorp_kit-<판>-py3-none-any.whl` | Python 휠 | 늘 |
| `vendor/python/sandcorp_kit-<판>.tar.gz` | sdist | 늘 |
| `vendor/npm/sandcorp-kit-ui-<판>.tgz` | `@sandcorp-kit/ui` (`dist/` + `src/`) | 늘 |
| `vendor/src/sandcorp-kit-<판>.tar.gz` | 빌드 가능한 키트 전체 소스(`spec/`·`django/`·`ui/`·`tools/`·`rust/`) | 늘 |
| `vendor/LICENSE.md` | 사용권 — §9 계약 문구 ①–⑤ | 늘 |
| `vendor/NOTICE.md` | 제3자 구성요소와 라이선스 | 늘 |
| `vendor/README.md` | 가리키기·설치 명령 | 늘 |
| `vendor/CHANGELOG-django.md`·`CHANGELOG-ui.md` | 변경 기록(「올릴 때」 절) | 늘 |
| `vendor/wheelhouse/*.whl` | 고객 `uv.lock` 의 제3자 휠(해시 검증해 받음) | `--with-deps` |
| `vendor/npm-cache/` | 고객 `package-lock.json` 의 제3자 tgz(npm 캐시 형식) | `--with-deps` |
| `vendor/SHA256SUMS` | 위 모든 파일의 SHA-256, `sha256sum -c` 형식, 경로는 `vendor/` 기준 정렬 | 늘 |

- 같은 커밋에서 다시 만들면 키트 산출물은 같은 바이트다(휠·sdist·tgz·`git archive`). 고객 잠금 파일의 키트 해시가 바뀌지 않는다.
- `--with-deps` 의 휠·npm 선택 의존성은 묶음을 만드는 기계의 플랫폼(OS·CPU·libc, Python 판 `--python`, 기본 3.12) 것이다. 고객 빌드 기계와 같은 플랫폼에서 만든다.
- 소스 묶음에서 `tools/vendor/deny.txt`(내부 이름 목록)는 뺀다.

## 고객 저장소가 가리키는 법

```toml
# pyproject.toml — uv.lock 을 커밋한다
[tool.uv.sources]
sandcorp-kit = { path = "vendor/python/sandcorp_kit-<판>-py3-none-any.whl" }
```

```json
// package.json — package-lock.json 을 커밋한다
"@sandcorp-kit/ui": "file:vendor/npm/sandcorp-kit-ui-<판>.tgz"
```

| | 공개 레지스트리 | 폐쇄망(`--with-deps`) |
|---|---|---|
| Python | `uv sync --locked` | `uv export --frozen --format requirements-txt --all-groups --no-emit-project -o req.txt` → `uv venv` → `uv pip sync --offline --no-index --find-links vendor/wheelhouse req.txt` |
| npm | `npm ci` | `npm ci --offline --cache vendor/npm-cache` |

폐쇄망 Python 은 `uv sync --offline --find-links` 를 쓰지 않는다 — `uv sync` 는 잠금에 적힌 PyPI 주소에서만 받고 find-links 를 대신 보지 않는다. 내보낸 요구 목록은 잠금의 판·해시 그대로라 같은 것이 깔린다.

## 검사 (`kit-vendor check`, `build`·`demo` 끝에도 돈다)

하나라도 걸리면 종료 코드 1, 어긋난 것을 한 줄씩.

| 검사 | 입구(보는 자리) |
|---|---|
| 해시 | `SHA256SUMS` 의 빠짐·목록에 없는 파일·해시 다름 |
| 내부 이름 | 키트 산출물 전부와 그 안(휠·zip·tar.gz 속 텍스트), `npm-cache` 색인, `wheelhouse` 파일 이름, 고객 `pyproject.toml`·`uv.lock`·`package.json`·`package-lock.json` |
| 출처 | `uv.lock` 레지스트리는 `https://pypi.org/simple` 만, git·url 출처 없음 / `package-lock.json` `resolved` 는 `https://registry.npmjs.org/` 또는 `file:` / `.npmrc` 의 `registry` 는 npmjs 만 |
| 라이선스 | 휠하우스 각 휠 `METADATA` 의 `License*`·분류자, `package-lock.json` 의 `license` — GPL·AGPL 이면 실패(LGPL 은 통과) |
| 계약 문구 | `LICENSE.md`·`NOTICE.md` 있음 |

내부 이름 패턴: 비공개 레지스트리·ssh 일반 꼴(코드), 이 저장소 고유 이름(`tools/vendor/deny.txt`), 실제 호스트 이름(저장소에 적지 않음 — `--deny-file` 또는 `KIT_VENDOR_DENY_FILE`). 제3자 패키지 본문은 보지 않는다(출처 검사가 본다). 묶음 시험 도구 세 파일(`tools/vendor-check.sh`·`tools/vendor/demo-check.sh`·`tools/vendor/Dockerfile`)은 막을 호스트를 이름으로 적으므로 소스 묶음 안에서만 내부 이름 검사에서 뺀다.

## 완료 판정 (CI `vendor` 잡)

`kit-vendor demo <폴더> --with-deps` 가 `django/example/` 을 고객 저장소 꼴(키트 시험 도우미 복사본, `pyproject.toml` + `uv.lock`, `web/package.json` + `package-lock.json`, `vendor/`)로 만들고, `tools/vendor-check.sh` 가 도구만 든 이미지(`tools/vendor/Dockerfile`: Ubuntu 24.04·Python 3.12·Node·Playwright 브라우저·uv)에서 두 번 돌린다.

| | 네트워크 | `vendor/` | 확인 |
|---|---|---|---|
| ① 공개 레지스트리 | PyPI·npm 열림. GitHub·GitHub Packages·ghcr 이름은 막음, ssh 키·git 자격 없음, `GIT_SSH_COMMAND=false` | 제3자 의존성 지우고 시작 | 들어가기 전에 PyPI·npm 은 닿고 GitHub·GitHub Packages 는 안 닿는지 잰다 |
| ② 완전 차단 | `--network none` | `wheelhouse/`·`npm-cache/` 로만 | 들어가기 전에 PyPI 가 안 닿는지 잰다 |

두 번 모두: `sha256sum -c` → 백엔드 설치 → (`npm ci` 는 백엔드 시험과 겹쳐 돈다) → `next build` → Playwright 시나리오(`KIT_VISUAL=0` — 시각 기준선은 키트 저장소 `web` 잡에서만). 데모 pytest 전체와 lint·타입은 완전 차단 쪽에서만 돈다 — 두 모드는 같은 잠금(판·해시)과 같은 소스를 쓰고 휠하우스로 까는 쪽이 더 빡빡하다. 공개 레지스트리 쪽은 `DEMO_MODE=1 manage.py check` 와 시험 수집만 본다(#241). 타입 다섯은 두 모드가 나눠 돈다: ① `t1-classic`·`t2-minimal`·`t3-dark`, ② `t4-dense`·`t5-mobile`(`KIT_THEMES`) — 타입 사이의 차이는 설치 길과 무관하고 타입 다섯 전부는 `web` 잡이 본다.

두 컨테이너는 서로 아무것도 나누지 않고(컨테이너 안 설치 캐시 없음 — 설치는 매번 빈 캐시에서 레지스트리·`vendor/` 로만) 한 러너에서 동시에 돈다. 컨테이너 밖 묶음 만들기(`kit-vendor demo`)는 러너의 uv 캐시를 쓸 수 있고 차단 판정과 무관하다. 시험 이미지 만들기는 묶음 만들기와 겹쳐 돈다. 브라우저 시나리오의 Django 는 비밀번호 해시만 싼 `config.settings_e2e` 로 뜬다(시나리오마다 로그인한다 — 운영 설정은 그대로). 이 설정은 e2e 전용이라 운영·개발에 쓰지 않으며, `KIT_E2E=1`(`serve-django.sh` 가 설정)이 없으면 import 가 `ImproperlyConfigured` 로 멈춘다.

## 태그 빌드

`django-v*`·`ui-v*` 태그를 push 하면 `.github/workflows/release.yml` 이 `kit-vendor build` 로 기본 묶음을 만들어 Actions artifact 로 남긴다. 레지스트리에 공개하지 않는다.

## 묶음 만들기의 캐시(CI)

`kit-vendor demo --with-deps` 는 두 토막을 캐시로 건너뛸 수 있다 — 결과 묶음은 같다(같은 커밋·같은 잠금이면 같은 바이트).

- `KIT_VENDOR_UI_DIST=reuse` 이고 `ui/dist/styles.css` 가 있으면 `ui` 의 `pnpm install`·`pnpm run build` 를 건너뛴다(CI 가 `ui/` 내용 해시 키로 받은 `ui/dist` 를 줄 때만 켠다). `npm pack` 은 그대로 돈다.
- `KIT_VENDOR_DEPS_CACHE=<폴더>` 이면 제3자 의존성(휠하우스·npm 캐시)을 그 폴더에 두고, 다음에 같은 **고객 잠금 해시**(`uv.lock`·`package-lock.json` 바이트 + 파이썬 판 + 만드는 기계의 플랫폼)면 다시 받지 않고 복사한다. 잠금이 바뀌었으면 새로 받아 폴더를 덮어쓴다. 설치는 컨테이너 안에서 해시를 다시 확인하므로(`uv export` 의 해시·npm 무결성) 캐시가 바뀌었으면 거기서 실패한다.
- 두 모드(공개 레지스트리·완전 차단)와 컨테이너 둘의 분리는 그대로다.
