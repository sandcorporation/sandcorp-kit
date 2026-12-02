#!/usr/bin/env bash
# 빈 VM 에서 데모를 올려 워커 정지 알림까지 확인한다(M14 시험 기준).
#   ops/e2e.sh            전체(알림 대기 10분 + 조용함 30분)
#   E2E_ALERT_WAIT=90 E2E_QUIET_WAIT=120 ops/e2e.sh   짧게(점검용)
# 필요: docker compose, curl, python3. `.env` 는 .env.example 에서 만들어 둔다.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
files=(-f "$here/django/compose.yml" -f "$here/django/compose.e2e.yml")
compose=(docker compose "${files[@]}")
mail="http://127.0.0.1:${KIT_MAIL_PORT:-18025}"
alert_wait="${E2E_ALERT_WAIT:-600}"
quiet_wait="${E2E_QUIET_WAIT:-1800}"
backups="$(mktemp -d)"
ledger="$(mktemp -d)"
chmod 755 "$ledger"  # 컨테이너(비루트)가 읽는다
chmod 711 "$backups"
export KIT_BACKUP_DIR="$backups"

step() { echo "== $*"; }
die() { echo "e2e 실패: $*" >&2; exit 1; }
# 받은 메일 수. 인자가 있으면 본문에 그 글자가 든 것만(시작할 때 백업 기록이 아직 없다는 알림도 정상으로 온다).
mails() {
  curl -fsS "$mail/api/v2/messages" | python3 -c 'import json, sys
word = sys.argv[1] if len(sys.argv) > 1 else ""
items = json.load(sys.stdin)["items"]
print(sum(1 for item in items if word in item["Content"]["Body"]))' "${1:-}"
}
# 앞단(caddy)은 http 를 https 로 돌리므로 앱 컨테이너 안에서 직접 부른다.
code() {
  "${compose[@]}" exec -T app python -c 'import sys, urllib.error, urllib.request
try:
    print(urllib.request.urlopen("http://127.0.0.1:8000" + sys.argv[1], timeout=5).status)
except urllib.error.HTTPError as error:
    print(error.code)' "$1"
}
# 실패하면 받은 메일과 감시 기록을 보여 준다.
dump() {
  echo "-- 받은 메일" >&2
  curl -fsS "$mail/api/v2/messages" | python3 -c 'import json, sys
for item in json.load(sys.stdin)["items"]:
    headers = item["Content"]["Headers"]
    print(item["Created"], headers.get("Subject"), headers.get("To"), file=sys.stderr)
    print(item["Content"]["Body"][:600], file=sys.stderr)' || true
  echo "-- 감시 기록" >&2
  "${compose[@]}" logs --no-log-prefix --tail=60 watchdog >&2 || true
}
trap dump ERR

step "올리기"
"${compose[@]}" up -d --build --wait

step "설정 점검"
"${compose[@]}" exec -T app python manage.py kit_check --deploy

step "시드"
"${compose[@]}" exec -T app python manage.py demo_seed
[ "$(code /healthz)" = 200 ] || die "/healthz"

step "백업 → 새 DB 복원 → 점검"
"$here/backup.sh"
"$here/restore-check.sh" run "$(ls "$backups"/db-*.dump | head -1)" "$(ls "$backups"/storage-*.tar | head -1)" \
  --ledger "$ledger"

step "워커 정지 → 알림 1통"
"${compose[@]}" stop worker
deadline=$((SECONDS + alert_wait))
until [ "$(mails 워커)" -ge 1 ]; do
  [ $SECONDS -lt $deadline ] || { dump; die "${alert_wait}초 안에 워커 알림이 오지 않았다"; }
  sleep 10
done
[ "$(mails 워커)" = 1 ] || { dump; die "워커 알림이 한 통이 아니다"; }

step "조용함 ${quiet_wait}초"
total="$(mails)"
sleep "$quiet_wait"
[ "$(mails)" = "$total" ] || { dump; die "추가 알림이 왔다"; }

step "감시 정지 — /readyz 는 그대로"
ready_before="$(code /readyz)"
"${compose[@]}" stop watchdog
[ "$(code /readyz)" = "$ready_before" ] || die "/readyz 가 감시 정지로 바뀌었다"

echo "e2e 통과"
"${compose[@]}" down -v
