#!/usr/bin/env sh
# 공개 모드(`DEMO_PUBLIC=1`, K33) Django — 파일 DB 를 새로 만들고 데모 자료를 넣은 뒤 띄운다. 외부 연동은 모두 fake.
# 가짜 저장소가 프로세스 안 메모리라 프로세스 하나(`--noreload`)로만 돈다.
set -eu
cd "$(dirname "$0")/../.."
mkdir -p web/.e2e
export DB_NAME="$PWD/web/.e2e/public.sqlite3"
export DJANGO_SECRET_KEY=e2e-only-not-secret
export KIT_E2E=1  # 비밀번호 해시만 싼 e2e 설정(settings_e2e.py) — 로그인마다 PBKDF2 를 돌리지 않는다
export DJANGO_SETTINGS_MODULE=config.settings_e2e
export DEMO_PUBLIC=1
export DEMO_PASSWORD=demo-pass-1234
export DEMO_NOW="${DEMO_NOW:-2026-11-28T18:00:00+09:00}"
export DEMO_STARTED="${DEMO_STARTED:-$(date +%s)}"
# CI 는 준비(파일 DB·씨앗·점검)를 설치와 겹쳐 먼저 해 둔다: `KIT_E2E_PUBLIC=prepare` 는 준비만 하고 끝나고,
# `KIT_E2E_PUBLIC=prepared` 는 그 파일 DB 로 띄우기만 한다. 없으면 둘 다 이 자리에서.
if [ "${KIT_E2E_PUBLIC:-}" != prepared ]; then
  rm -f "$DB_NAME"
  uv run --no-sync python manage.py migrate --no-input -v 0
  uv run --no-sync python manage.py demo_seed
  uv run --no-sync python manage.py kit_check --demo
fi
[ "${KIT_E2E_PUBLIC:-}" = prepare ] && exit 0
exec uv run --no-sync python manage.py runserver "127.0.0.1:${DJANGO_PORT:-8000}" --noreload
