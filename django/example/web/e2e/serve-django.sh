#!/usr/bin/env sh
# 시험용 Django — 파일 DB 를 새로 만들고 데모 자료를 넣은 뒤 띄운다. 외부 연동은 모두 fake.
set -eu
cd "$(dirname "$0")/../.."
mkdir -p web/.e2e
rm -f web/.e2e/db.sqlite3
export DB_NAME="$PWD/web/.e2e/db.sqlite3"
export DJANGO_SECRET_KEY=e2e-only-not-secret
# 비밀번호 해시만 싼 e2e 설정(settings_e2e.py) — 로그인마다 PBKDF2 를 돌리지 않는다.
export KIT_E2E=1  # settings_e2e 는 이 표시 없이는 import 되지 않는다(시험 전용 해시)
export DJANGO_SETTINGS_MODULE=config.settings_e2e
export KIT_ALLOW_FAKE=1  # AI 경로·알림이 fake — 「fake 허용」(M0.1 경계 ⑤)
export DEMO_PASSWORD=demo-pass-1234
export DEMO_NOW="${DEMO_NOW:-2026-11-28T18:00:00+09:00}"
export DEMO_STARTED="${DEMO_STARTED:-$(date +%s)}"
uv run --no-sync python manage.py migrate --no-input -v 0
uv run --no-sync python manage.py demo_seed
exec uv run --no-sync python manage.py runserver "127.0.0.1:${DJANGO_PORT:-8000}" --noreload
