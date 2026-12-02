#!/usr/bin/env bash
# 백업: DB 덤프 + 파일 저장소 묶음 → $KIT_BACKUP_DIR, 결과는 status.json (감시가 읽는다).
#   KIT_BACKUP_DIR=/srv/backups ops/backup.sh
# 파기 원장·복구 키는 이 묶음에 넣지 않는다(백업과 따로 두어야 복원 뒤 파기를 다시 적용할 수 있다).
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
compose_file="${KIT_COMPOSE_FILE:-$here/django/compose.yml}"
dir="${KIT_BACKUP_DIR:-./backups}"
keep_daily="${KIT_BACKUP_KEEP_DAILY:-7}"      # 최근 며칠은 하루에 하나(그날 가장 늦은 것)
keep_weekly="${KIT_BACKUP_KEEP_WEEKLY:-4}"    # 그 앞 몇 주는 주에 하나
keep_monthly="${KIT_BACKUP_KEEP_MONTHLY:-6}"  # 그 앞 몇 달은 달에 하나
compose=(${KIT_COMPOSE:-docker compose} -f "$compose_file")
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
# 덤프·묶음은 소유자만(600). 폴더는 지나가기만 열어(711) 감시 컨테이너(비루트)가 status.json 만 읽는다.
umask 077
mkdir -p "$dir"
chmod 711 "$dir"

status() {  # status <ok:true|false> <단계> [파일…]
  local ok="$1" step="$2" files=""
  shift 2
  for f in "$@"; do files+="\"$(basename "$f")\","; done
  printf '{"ok": %s, "step": "%s", "finished_at": "%s", "files": [%s]}\n' \
    "$ok" "$step" "$(date -u +%Y-%m-%dT%H:%M:%S+00:00)" "${files%,}" >"$dir/status.json.tmp"
  chmod 644 "$dir/status.json.tmp"
  mv "$dir/status.json.tmp" "$dir/status.json"
}

fail() {
  echo "백업 실패: $1" >&2
  rm -f "$dir/db-$stamp.dump.part" "$dir/storage-$stamp.tar.part"
  status false "$1"
  exit 1
}

"${compose[@]}" exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' \
  >"$dir/db-$stamp.dump.part" || fail dump
[ -s "$dir/db-$stamp.dump.part" ] || fail dump
mv "$dir/db-$stamp.dump.part" "$dir/db-$stamp.dump"

"${compose[@]}" exec -T app tar -C /data -cf - storage >"$dir/storage-$stamp.tar.part" || fail storage
mv "$dir/storage-$stamp.tar.part" "$dir/storage-$stamp.tar"

(cd "$dir" && sha256sum "db-$stamp.dump" "storage-$stamp.tar" >"SHA256SUMS-$stamp") || fail checksum

# 보관: 일 7·주 4·월 6(정본). 새 백업이 끝난 뒤에만 정리하므로 실패한 날에 옛 백업을 잃지 않는다.
prune() {
  local seen_d="" seen_w="" seen_m="" nd=0 nw=0 nm=0 keep stamp day week month
  # 덤프의 이름(db-<stamp>.dump)이 한 번의 백업을 가리킨다. 최신부터 본다.
  while read -r stamp; do
    day="${stamp:0:8}"
    week="$(date -u -d "$day" +%G-%V 2>/dev/null || echo "$day")"
    month="${stamp:0:6}"
    keep=""
    case " $seen_d " in *" $day "*) ;; *) seen_d+=" $day"; nd=$((nd + 1)); [ "$nd" -le "$keep_daily" ] && keep=1 ;; esac
    case " $seen_w " in *" $week "*) ;; *) seen_w+=" $week"; nw=$((nw + 1)); [ "$nw" -le "$keep_weekly" ] && keep=1 ;; esac
    case " $seen_m " in *" $month "*) ;; *) seen_m+=" $month"; nm=$((nm + 1)); [ "$nm" -le "$keep_monthly" ] && keep=1 ;; esac
    [ -n "$keep" ] || rm -f "$dir/db-$stamp.dump" "$dir/storage-$stamp.tar" "$dir/SHA256SUMS-$stamp"
  done < <(cd "$dir" && ls -1 db-*.dump 2>/dev/null | sed -e 's/^db-//' -e 's/\.dump$//' | sort -r)
}
prune

status true done "$dir/db-$stamp.dump" "$dir/storage-$stamp.tar"
echo "백업 완료: $dir/db-$stamp.dump $dir/storage-$stamp.tar"
