# 제3자 구성요소

샌드코프 키트가 기대는 공개 패키지. 키트 묶음 안에는 들어 있지 않고, 고객 저장소의 잠금 파일
(`uv.lock`·`package-lock.json`)이 공개 레지스트리(PyPI·npm)에서 해시로 받는다. 폐쇄망 묶음
(`--with-deps`)에서는 `vendor/wheelhouse/`·`vendor/npm-cache/` 에 원본 그대로 들어 있고, 각 패키지의
라이선스 원문은 그 안에 있다.

## Python (`sandcorp-kit`)

| 패키지 | 쓰는 곳 | 라이선스 |
|---|---|---|
| Django | 본체 | BSD-3-Clause |
| PyJWT | `[auth]`·`[mcp]` | MIT |
| cryptography | `[auth]`·`[mcp]` (PyJWT) | Apache-2.0 또는 BSD-3-Clause |
| Authlib | `[auth]` | BSD-3-Clause |
| pydantic | `[mcp]` | MIT |
| openpyxl | `[sheets]` | MIT |

## npm (`@sandcorp-kit/ui`)

| 패키지 | 쓰는 곳 | 라이선스 |
|---|---|---|
| zod | 본체 | MIT |
| react·react-dom | peer | MIT |

GPL·AGPL 의존성은 없다. `kit-vendor --with-deps` 가 휠하우스와 `package-lock.json` 의 라이선스를
검사해 GPL·AGPL 이 있으면 묶음을 만들지 않는다.
