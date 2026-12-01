# booking-settlement

샌드코프 키트 데모를 고객 저장소 꼴로 옮긴 것. 키트는 `vendor/` 만 가리킨다.

| | 공개 레지스트리 | 완전 차단(`vendor/` 에 제3자 의존성 포함) |
|---|---|---|
| 백엔드 | `uv sync --locked` | `uv export --frozen --format requirements-txt --all-groups --no-emit-project -o req.txt && uv venv && uv pip sync --offline --no-index --find-links vendor/wheelhouse req.txt` |
| 시험 | `uv run pytest` | `uv run --no-sync pytest` |
| 프런트 | `cd web && npm ci && npm run build` | `cd web && npm ci --offline --cache ../vendor/npm-cache && npm run build` |
| 브라우저 시험 | `cd web && KIT_VISUAL=0 npx playwright test` | 같음 |

해시 확인: `cd vendor && sha256sum -c SHA256SUMS`
