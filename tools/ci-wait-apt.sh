#!/usr/bin/env bash
# DB 칸의 「apt 설치(백그라운드)」 단계가 끝나길 기다린다(최대 120초). 로그를 찍고, 설치가 실패했으면 실패.
# MySQL 칸의 uv sync 가 휠을 빌드할 때만 쓴다 — 시험은 앞에서 기다리지 않고 conftest 가 문서 렌더러 앞에서 기다린다(#192).
set -u
for _ in $(seq 240); do
  [ -f "$RUNNER_TEMP/apt.status" ] && break
  sleep 0.5
done
cat "$RUNNER_TEMP/apt.log" 2>/dev/null
[ "$(cat "$RUNNER_TEMP/apt.status" 2>/dev/null)" = 0 ]
