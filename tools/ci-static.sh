#!/usr/bin/env bash
# DB 칸의 정적 검사(ruff·mypy·부수효과 AST 검사·마이그레이션 누락)를 서로 겹쳐 돌린다. 하나라도 실패하면 실패. `django/` 에서 부른다.
#   ci-static.sh bytecode  새 venv 의 .pyc 를 병렬로 미리 만든다(로컬 1초 안팎, CI 5초대). 새 러너의 venv 는 .pyc 가 없어
#                          시험이 첫 import 마다 컴파일해 전체 시험이 약 10% 느렸다(로컬 8.5초, #161).
#                          `-x` 로 mypy·mypyc 는 뺀다(시험이 import 하지 않는다).
#   ci-static.sh bytecode-start·bytecode-wait  같은 일을 백그라운드로 — 캐시 복원·시험 DB 해시 계산과 겹친다.
#   ci-static.sh start     검사를 백그라운드로 띄운다 — 시험과 겹쳐 시험 앞 4~6초가 준다. 검사는 가장 낮은 우선순위(nice 19)로
#                          돌려 시험·DB 가 코어를 먼저 쓴다(검사 여럿이 코어 넷을 다퉈 시험이 늦지 않게, #227). 러너 코어가 넷이다. 시험 CPU 한도는 CPU 초라 겹침에 안 걸린다.
#   ci-static.sh wait      `start` 한 검사가 끝나길 기다려 결과를 찍는다. 실패가 있으면 실패.
#   ci-static.sh           (인자 없음) 위 둘을 이어서 — 앞에서 끝까지.
set -u
mode="${1:-all}"
# 결과 폴더: `start`·`wait` 는 두 호출이 나눠 쓰니 러너의 작업 폴더(RUNNER_TEMP)를 요구한다 — 고정 경로를 쓰면
# 로컬에서 워크트리 여럿이 서로 지우고 섞는다. `all` 은 호출마다 새 임시 폴더다.
dir=""
need_runner_temp() {
  [ -n "${RUNNER_TEMP:-}" ] || { echo "ci-static.sh $mode 는 RUNNER_TEMP 가 필요하다" >&2; exit 2; }
  dir="$RUNNER_TEMP/ci-static"
}
# 테넌트 격리·상태 쓰기·어댑터·클라이언트·시험 대기/시계 검사는 여기 두지 않는다 — 같은 칸의 pytest 가 저장소
# 전체를 같은 검사기로 훑는다(`tests/shared/test_ci_scripts.py` 가 그 시험이 있는지 본다). 두 번 돌리면 pytest 기동·수집과
# 코어를 다툰다.
names=(ruff-check ruff-format mypy effects migrations)
cmds=(
  "uv run --no-sync ruff check . ../tools"
  "uv run --no-sync ruff format --check . ../tools"
  "uv run --no-sync mypy"
  "uv run --no-sync python ../tools/check_effects.py src example"
  # 모델과 마이그레이션이 어긋나면 실패. DB 칸의 접속 환경을 지우고 SQLite 메모리로 본다(서버 없이).
  "env -u DB_NAME DB_ENGINE=sqlite PYTHONPATH=example:. uv run --no-sync python -m django makemigrations --check --dry-run --skip-checks --settings=tests.settings"
)

bytecode() {
  # compileall 은 문법 오류가 있는 파일(시험 자료)이 있으면 0 이 아니게 끝난다 — 미리 만들기일 뿐이다.
  uv run --no-sync python -m compileall -q -j 0 -x '/site-packages/(mypy|mypyc)/' \
    .venv/lib src tests example ../tools > /dev/null 2>&1 || true
}

run_all() {
  local pids=() i
  for i in "${!cmds[@]}"; do
    (
      start=$(date +%s%N)
      nice -n 19 bash -c "${cmds[$i]}" > "$dir/${names[$i]}.log" 2>&1
      code=$?
      echo "$code $(( ($(date +%s%N) - start) / 1000000 ))" > "$dir/${names[$i]}.status"
    ) &
    pids+=($!)
  done
  wait "${pids[@]}"
  touch "$dir/done"
}

report() {
  local failed=0 i code ms
  for i in "${!cmds[@]}"; do
    # 상태 파일이 없으면(하위 셸이 죽은 경우) 앞 칸의 값이 남지 않게 실패로 친다.
    code=missing ms=0
    [ -f "$dir/${names[$i]}.status" ] && read -r code ms < "$dir/${names[$i]}.status"
    echo "::group::${names[$i]} — 종료 ${code}, ${ms}ms: ${cmds[$i]}"
    cat "$dir/${names[$i]}.log" 2> /dev/null
    echo "::endgroup::"
    [ "$code" = 0 ] || { echo "::error::${names[$i]} 실패(종료 ${code})"; failed=1; }
  done
  return "$failed"
}

case "$mode" in
  bytecode) bytecode ;;
  bytecode-start)
    need_runner_temp
    rm -f "$RUNNER_TEMP/bytecode.done"
    (bytecode; touch "$RUNNER_TEMP/bytecode.done") > /dev/null 2>&1 &
    ;;
  bytecode-wait)
    need_runner_temp
    for _ in $(seq 600); do
      [ -f "$RUNNER_TEMP/bytecode.done" ] && exit 0
      sleep 0.1
    done
    echo "::warning::.pyc 미리 만들기가 60초 안에 끝나지 않았다 — 그대로 간다"
    ;;
  start)
    need_runner_temp
    rm -rf "$dir" && mkdir -p "$dir"
    # 단계가 하위 셸의 출력을 기다리지 않게 표준 출력·오류를 떼어 둔다.
    (run_all) > /dev/null 2>&1 &
    ;;
  wait)
    need_runner_temp
    [ -d "$dir" ] || { echo "::error::ci-static.sh start 가 먼저 돌지 않았다"; exit 1; }
    for _ in $(seq 600); do
      [ -f "$dir/done" ] && break
      sleep 0.5
    done
    report
    ;;
  all)
    bytecode
    dir=$(mktemp -d)
    run_all
    report
    ;;
  *)
    echo "사용: ci-static.sh [bytecode|bytecode-start|bytecode-wait|start|wait]" >&2
    exit 2
    ;;
esac
