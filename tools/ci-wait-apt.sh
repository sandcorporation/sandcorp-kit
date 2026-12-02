#!/usr/bin/env bash
# DB 칸의 「apt 설치(백그라운드)」 단계가 끝나길 기다린다(최대 120초). 로그를 찍고, 설치가 실패했으면 실패.
set -u
for _ in $(seq 240); do
  [ -f "$RUNNER_TEMP/apt.status" ] && break
  sleep 0.5
done
cat "$RUNNER_TEMP/apt.log" 2>/dev/null
[ "$(cat "$RUNNER_TEMP/apt.status" 2>/dev/null)" = 0 ]
