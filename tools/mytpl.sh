#!/usr/bin/env bash
# MySQL 시험 DB 의 덤프를 잡 사이로 넘긴다(PostgreSQL 은 tools/pgtpl.sh). CI 의 MySQL 은 잡마다 새 컨테이너다.
#   mytpl.sh restore <컨테이너> <폴더> <상태 파일> <시험 DB>  덤프가 있으면 싣는다. 끝나면(성패와 무관) 상태 파일을 쓴다.
#   mytpl.sh save <컨테이너> <폴더> <시험 DB>                방금 migrate 한 시험 DB 를 덤프로 남긴다.
# MySQL 에는 DB 이름 바꾸기·템플릿 복제가 없다 — 시험 DB 이름에 바로 싣고, 실패하면 그 DB 를 지운다.
# `KIT_TEST_DB_BUILD=<명령>` 이면 덤프가 없거나 못 실었을 때 그 명령으로 시험 DB 를 미리 만든다(pytest 기동·수집과
# 겹친다). 상태 파일은 그 뒤에 쓴다.
# 싣기·저장·미리 만들기가 실패해도 시험은 막지 않는다 — DB 가 없으면 pytest 가 마이그레이션으로 만든다.
set -uo pipefail

cmd="${1:-}" my="${2:-}" dir="${3:-}"
usage() { echo "사용: mytpl.sh restore <컨테이너> <폴더> <상태 파일> <DB> | save <컨테이너> <폴더> <DB>" >&2; exit 2; }
[ -n "$cmd" ] && [ -n "$my" ] && [ -n "$dir" ] || usage
dump="$dir/template.sql"

case "$cmd" in
  restore)
    last="${4:-}" db="${5:-}"
    [ -n "$last" ] && [ -n "$db" ] || usage
    trap 'echo ok > "$last"' EXIT
    build="${KIT_TEST_DB_BUILD:-}"
    [ -s "$dump" ] || { echo "mytpl: 덤프 없음"; [ -n "$build" ] || exit 0; }
    # 초기화 중의 임시 서버는 TCP 를 열지 않는다 — TCP 로 확인해야 본 서버를 기다린다.
    for _ in $(seq 600); do
      docker exec "$my" mysqladmin -h 127.0.0.1 -uroot --silent ping > /dev/null 2>&1 && break
      sleep 0.1
    done
    if [ -s "$dump" ]; then
      docker exec "$my" mysql -uroot -e "CREATE DATABASE \`$db\`" \
        && docker exec -i "$my" mysql -uroot "$db" < "$dump" && exit 0
      echo "mytpl: 덤프를 싣지 못했다 — 지운다"
      docker exec "$my" mysql -uroot -e "DROP DATABASE IF EXISTS \`$db\`"
    fi
    [ -z "$build" ] || bash -c "$build" || echo "mytpl: 미리 만들지 못했다 — pytest 가 만든다"
    ;;
  save)
    db="${4:-}"
    [ -n "$db" ] || usage
    mkdir -p "$dir"
    if docker exec "$my" mysqldump -uroot --single-transaction --routines --triggers "$db" > "$dump.tmp"; then
      mv "$dump.tmp" "$dump"
      echo "mytpl: 덤프 $(du -h "$dump" | cut -f1)"
    else
      rm -f "$dump.tmp"
      echo "mytpl: 덤프를 남기지 못했다"
    fi
    ;;
  *) echo "알 수 없는 명령: $cmd" >&2; exit 2 ;;
esac
