# 변경 기록 — sandcorp-kit (Django)

## 0.1.0 (미출시)

- 코어(K01–K03): 테넌트·주체, 목록 규약(`?filter`·`?ordering`·커서), 오류 형식 `KitError`, 필드 공개.
- 감사(K04): `AuditEvent`·`SecurityEvent`·`track(fields=)`·해시 사슬.
- 권한(K05·K06): 스코프·역할(`kit_perm`), 객체 규칙.
- 인증(K07–K10): 세션·CSRF, 소셜 로그인, 자원 서버(JWT·JWKS), 인가 서버.
- MCP(K11·K12): 뼈대, 모델 도구.
- 알림·예약 작업·엑셀·AI(K13–K20): `kit_notify`·`kit_jobs`·`kit_sheets`·`kit_ai`(승인 큐·`RuleRun`).
- 납품 묶음(K24): `tools/kit-vendor` — 휠·sdist·npm tgz·전체 소스·`SHA256SUMS`, `--with-deps`.

### 올릴 때

- 첫 납품 판. 옛 판 없음.
