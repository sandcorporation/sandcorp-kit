#!/usr/bin/env bash
# 복원 점검: 백업을 새 DB 에 복원해 순서대로 확인한다. 운영 DB 는 건드리지 않는다.
#
#   ops/restore-check.sh run <db 덤프> <storage 묶음> --ledger <파기 원장 폴더>
#   ops/restore-check.sh step <keys|restore|reapply|reencrypt|boot> …   # 한 단계씩
#
# 순서는 고정이다: keys → restore → reapply → reencrypt → boot.
#   keys      암호화 키가 있어야 한다(없으면 복원해도 읽지 못한다)
#   restore   새 DB 에 덤프를 되돌리고 파기 재적용 표식을 건다(재적용 전에는 /readyz 가 503)
#   reapply   파기 원장을 다시 적용한다(복원이 되살린 파기 대상을 지운다)
#   reencrypt 옛 키로 봉인된 값을 쓰기 키로 다시 봉인한다(rotate)
#   boot      복원한 DB 로 배포 점검(kit_check --deploy)을 돌린다
# 앞 단계의 표식이 없으면 종료 코드 2 로 멈춘다.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
compose_file="${KIT_COMPOSE_FILE:-$here/django/compose.yml}"
compose=(${KIT_COMPOSE:-docker compose} -f "$compose_file")
state="${RESTORE_STATE:-.restore-check}"
mkdir -p "$state"
state="$(cd "$state" && pwd)"
chmod 777 "$state"  # 컨테이너(비루트)가 재적용 표식을 지운다
order=(keys restore reapply reencrypt boot)

usage() { sed -n '2,15p' "${BASH_SOURCE[0]}" >&2; exit 64; }
die() { echo "복원 점검: $1" >&2; exit "${2:-1}"; }

marker() { echo "$state/$1.ok"; }

require_before() {  # 앞 단계가 끝났는지
  local want="$1" prev=""
  for s in "${order[@]}"; do
    [ "$s" = "$want" ] && break
    prev="$s"
    [ -f "$(marker "$s")" ] || die "$s 단계를 먼저 끝내야 한다($want 는 그 뒤)" 2
  done
}

done_step() { mkdir -p "$state"; date -u +%Y-%m-%dT%H:%M:%SZ >"$(marker "$1")"; echo "== $1"; }

# 복원 DB·복원한 저장소 묶음을 가리키는 환경으로 manage.py 를 부른다. 운영 저장소 볼륨은 같은 자리에
# 복원본을 덮어 얹어 가린다(운영 파일을 읽지도 쓰지도 않는다).
manage() {
  [ -d "$state/restored/storage" ] || die "복원한 저장소 묶음이 없다 — restore 단계부터" 2
  "${compose[@]}" run --rm --no-deps -e "DB_NAME=$(cat "$state/db_name")" \
    -e KIT_PURGE_REPLAY_MARKER=/restore-state/purge-replay.marker \
    -v "$state:/restore-state" -v "${ledger:-$state}:/restore-ledger:ro" \
    -v "$state/restored/storage:/data/storage" app python manage.py "$@"
}

step_keys() {
  "${compose[@]}" run --rm --no-deps app python manage.py kit_privacy keys >/dev/null \
    || die "암호화 키 상태를 읽지 못했다 — 복원 전에 KIT_ENCRYPTION_KEYS·KIT_BLIND_INDEX_KEY 부터"
  done_step keys
}

step_restore() {
  require_before restore
  [ -f "$dump" ] || die "덤프가 없다: $dump"
  [ -f "$storage" ] || die "저장소 묶음이 없다: $storage"
  tar -tf "$storage" >/dev/null 2>&1 || die "저장소 묶음을 읽지 못했다: $storage"
  local name="kit_restore_$(date -u +%Y%m%d%H%M%S)"
  mkdir -p "$state"
  echo "$name" >"$state/db_name"
  "${compose[@]}" exec -T db sh -c "createdb -U \"\$POSTGRES_USER\" '$name'"
  "${compose[@]}" exec -T db sh -c \
    "pg_restore -U \"\$POSTGRES_USER\" -d '$name' --no-owner --exit-on-error" <"$dump"
  # 저장소 묶음은 상태 폴더 안에 풀어 복원 점검 전용으로 쓴다(운영 볼륨과 섞지 않는다).
  rm -rf "$state/restored"
  mkdir -p "$state/restored"
  tar -xf "$storage" -C "$state/restored" --no-same-owner || die "저장소 묶음을 풀지 못했다: $storage"
  [ -d "$state/restored/storage" ] || die "저장소 묶음에 storage/ 가 없다: $storage"
  chmod -R a+rwX "$state/restored"  # 컨테이너(비루트)가 파기 재적용·재암호화로 파일을 바꾼다
  # 재적용이 끝날 때까지 /readyz 를 503 으로 둔다(앱이 이 표식을 본다).
  touch "$state/purge-replay.marker"
  done_step restore
}

step_reapply() {
  require_before reapply
  manage kit_privacy reapply-purges --ledger /restore-ledger
  done_step reapply
}

step_reencrypt() {
  require_before reencrypt
  manage kit_privacy rotate
  done_step reencrypt
}

step_boot() {
  require_before boot
  manage kit_check --deploy
  done_step boot
}

cmd="${1:-}"
[ -n "$cmd" ] || usage
shift
if [ "$cmd" = step ]; then
  only="${1:-}"
  [ -n "$only" ] || usage
  shift
else
  [ "$cmd" = run ] || usage
  only=""
fi

dump="" storage="" ledger=""
if [ "$cmd" = run ] || [ "$only" = restore ]; then
  dump="${1:-}"; storage="${2:-}"
  [ -n "$dump" ] && [ -n "$storage" ] || usage
  shift 2
fi
while [ $# -gt 0 ]; do
  case "$1" in
    --ledger) ledger="${2:-}"; shift 2 ;;
    *) usage ;;
  esac
done
if [ "$cmd" = run ] || [ "$only" = reapply ] || [ "$only" = reencrypt ] || [ "$only" = boot ]; then
  [ -n "$ledger" ] || die "--ledger <파기 원장 폴더> 가 필요하다(백업 밖에 둔 폴더)" 64
  [ -d "$ledger" ] || die "파기 원장 폴더가 없다: $ledger"
  ledger="$(cd "$ledger" && pwd)"
fi

if [ "$cmd" = run ]; then
  rm -f "$state"/*.ok "$state/db_name" "$state/purge-replay.marker"
  rm -rf "$state/restored"
  for s in "${order[@]}"; do "step_$s"; done
  echo "복원 점검 통과"
else
  case "$only" in
    keys|restore|reapply|reencrypt|boot) "step_$only" ;;
    *) usage ;;
  esac
fi
