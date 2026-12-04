#!/usr/bin/env sh
# CI(`web` 잡) 전용 — 데모 프런트의 린트·타입 검사와 빌드를 겹쳐 돌리고, 끝나면 종료 코드를
# `$RUNNER_TEMP/{build,check}.status` 에 남긴다(임시 파일에 쓰고 옮겨 읽는 쪽이 빈 파일을 보지 않는다).
# 잡이 이 스크립트를 백그라운드로 띄워 Django 준비·브라우저 설치와 겹친다(pr-check.yml `web`).
set -u
cd "$(dirname "$0")/.."
out="${RUNNER_TEMP:?}"
rm -f "$out/build.status" "$out/check.status"
done_with() { echo "$2" > "$out/$1.tmp" && mv "$out/$1.tmp" "$out/$1.status"; }
(
  rc=0
  (npm run lint && npm run typecheck) > "$out/check.log" 2>&1 || rc=$?
  done_with check "$rc"
) &
rc=0
DJANGO_URL=http://127.0.0.1:8765 npm run build > "$out/build.log" 2>&1 || rc=$?
done_with build "$rc"
wait
