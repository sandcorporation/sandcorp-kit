#!/usr/bin/env bash
# 시험 DB 템플릿(`django/tests/db_template.py`)의 덤프를 잡 사이로 넘긴다. CI 의 PostgreSQL 은 잡마다 새 컨테이너다.
#   pgtpl.sh restore <컨테이너> <폴더> <상태 파일>  덤프가 있으면 되살린다. 끝나면(성패와 무관) 상태 파일을 쓴다.
#   pgtpl.sh save <컨테이너> <폴더> <템플릿 DB>     시험 뒤 템플릿을 덤프로 남긴다.
# `KIT_TEST_DB_BUILD=<명령>` 이면 덤프가 없거나 못 되살렸을 때 그 명령으로 템플릿을 미리 만든다 — 시험 DB 의
# migrate 가 pytest 기동·수집과 겹친다. 상태 파일은 그 뒤에 쓴다.
# 되살리기·저장·미리 만들기가 실패해도 시험은 막지 않는다 — 템플릿이 없으면 pytest 가 마이그레이션으로 만든다.
set -uo pipefail

cmd="${1:-}" pg="${2:-}" dir="${3:-}" last="${4:-}"
[ -n "$cmd" ] && [ -n "$pg" ] && [ -n "$dir" ] && [ -n "$last" ] \
  || { echo "사용: pgtpl.sh restore|save <컨테이너> <폴더> <상태 파일|템플릿 DB>" >&2; exit 2; }
dump="$dir/template.dump"

case "$cmd" in
  restore)
    trap 'echo ok > "$last"' EXIT
    build="${KIT_TEST_DB_BUILD:-}"
    [ -s "$dump" ] || { echo "pgtpl: 덤프 없음"; [ -n "$build" ] || exit 0; }
    # 초기화 중의 임시 서버는 TCP 를 열지 않는다 — TCP 로 확인해야 본 서버를 기다린다.
    for _ in $(seq 600); do
      docker exec "$pg" pg_isready -q -h 127.0.0.1 -U postgres > /dev/null 2>&1 && break
      sleep 0.1
    done
    if [ -s "$dump" ]; then
      docker exec -i "$pg" pg_restore -U postgres -d postgres --create --exit-on-error < "$dump" && exit 0
      echo "pgtpl: 덤프를 되살리지 못했다 — 지운다"
      docker exec "$pg" psql -qAt -U postgres -d postgres \
        -c "SELECT datname FROM pg_database WHERE datname LIKE 'kit\_tpl\_%'" \
        | while read -r name; do docker exec "$pg" dropdb -U postgres "$name"; done
    fi
    [ -z "$build" ] || bash -c "$build" || echo "pgtpl: 미리 만들지 못했다 — pytest 가 만든다"
    ;;
  save)
    mkdir -p "$dir"
    if docker exec "$pg" pg_dump -U postgres -Fc --create "$last" > "$dump.tmp"; then
      mv "$dump.tmp" "$dump"
      echo "pgtpl: 덤프 $(du -h "$dump" | cut -f1)"
    else
      rm -f "$dump.tmp"
      echo "pgtpl: 덤프를 남기지 못했다"
    fi
    ;;
  *) echo "알 수 없는 명령: $cmd" >&2; exit 2 ;;
esac
