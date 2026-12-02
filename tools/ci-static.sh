#!/usr/bin/env bash
# DB 칸의 정적 검사(ruff·mypy·키트 AST 검사)를 서로 겹쳐 돌린다 — 모두 시험 전에 끝나며 시험과는 겹치지 않는다
# (시험과 겹치면 코어 둘 러너에서 서로 느려졌다, #151). 하나라도 실패하면 실패. `django/` 에서 부른다.
# 바이트코드(`compileall`)도 여기서 미리 만든다 — 새 러너의 새 venv 는 .pyc 가 없어 시험이 첫 import 마다
# 컴파일해 전체 시험이 약 10% 느렸다(로컬 8.5초). 병렬 컴파일은 1초 안팎이고 정적 검사와 겹친다(#161).
set -u
out=$(mktemp -d)
names=(ruff-check ruff-format mypy tenancy transitions effects adapters bytecode)
cmds=(
  "uv run --no-sync ruff check . ../tools"
  "uv run --no-sync ruff format --check . ../tools"
  "uv run --no-sync mypy"
  "uv run --no-sync python ../tools/check_tenancy.py src example"
  "uv run --no-sync python ../tools/check_transitions.py src example"
  "uv run --no-sync python ../tools/check_effects.py src example"
  "uv run --no-sync python ../tools/check_adapters.py src example"
  "uv run --no-sync python -m compileall -q -j 0 .venv/lib src tests example ../tools || true"
)
pids=()
for i in "${!cmds[@]}"; do
  (
    start=$(date +%s%N)
    bash -c "${cmds[$i]}" > "$out/${names[$i]}.log" 2>&1
    code=$?
    echo "$code $(( ($(date +%s%N) - start) / 1000000 ))" > "$out/${names[$i]}.status"
  ) &
  pids+=($!)
done
wait "${pids[@]}"
failed=0
for i in "${!cmds[@]}"; do
  # 상태 파일이 없으면(하위 셸이 죽은 경우) 앞 칸의 값이 남지 않게 실패로 친다.
  code=missing ms=0
  [ -f "$out/${names[$i]}.status" ] && read -r code ms < "$out/${names[$i]}.status"
  echo "::group::${names[$i]} — 종료 ${code}, ${ms}ms: ${cmds[$i]}"
  cat "$out/${names[$i]}.log"
  echo "::endgroup::"
  [ "$code" = 0 ] || { echo "::error::${names[$i]} 실패(종료 ${code})"; failed=1; }
done
exit "$failed"
