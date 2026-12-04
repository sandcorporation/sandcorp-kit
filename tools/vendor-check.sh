#!/usr/bin/env bash
# K24 완료 판정 둘(spec/vendor.md): 고객 저장소(kit-vendor demo --with-deps 결과)를 두 컨테이너에서 빌드·시험.
#   ① 공개 레지스트리만 — GitHub·GitHub Packages 는 이름을 막고, 컨테이너에는 ssh 키·git 자격이 없다
#   ② 완전 차단 — --network none, vendor/ 의 제3자 의존성만으로
# 쓰기: tools/vendor-check.sh <고객 저장소> [online|offline]...   (고른 모드는 동시에 돈다)
#       tools/vendor-check.sh --image                           (시험 이미지만 만든다)
# KIT_VENDOR_LOG: 모드 이름을 단 출력을 이 파일에도 덧붙인다(PR 요약이 `[단계]` 줄을 모은다, #192).
# KIT_VENDOR_RUN_ARGS: docker run 에 더할 인자(로컬에서 러너처럼 CPU 를 묶어 잴 때: --cpuset-cpus=0-3).
# 모드마다 컨테이너·네트워크가 따로라 포트·자료가 부딪히지 않는다. 컨테이너는 서로 아무것도 나누지 않으므로
# (캐시 없음 — 설치는 매번 빈 /tmp/uv-cache·npm 캐시에서) 동시에 돌려도 「공개 레지스트리만」 판정은 같다.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
image=sandcorp-kit-vendor-check
if [ "${1:-}" = --image ]; then
  # 이미지 만들기가 크리티컬 패스라(#241) 받기와 짓기의 시간을 따로 남긴다 — 워크플로가 PR 요약에 싣는다.
  t0="$(date +%s)"
  # 짓기 단계가 받을 이미지(FROM·COPY --from)를 먼저 한꺼번에 받아 받기 시간을 겹친다.
  for ref in $(sed -n -e 's/^FROM //p' -e 's/^COPY --from=\([^ ]*\) .*/\1/p' "$here/vendor/Dockerfile"); do
    docker pull -q "$ref" >/dev/null &
  done
  wait
  t1="$(date +%s)"
  echo "[이미지] 받기 $((t1 - t0))s"
  docker build -q -t "$image" "$here/vendor" >/dev/null
  echo "[이미지] 짓기 $(( $(date +%s) - t1 ))s"
  exit 0
fi
# CI 는 이미지를 `--image` 로 미리 만들어 두고 이 값을 켠다 — 같은 이미지를 한 번 더 짓지 않는다(#241).
if [ "${KIT_VENDOR_IMAGE_READY:-}" != 1 ]; then
  docker build -q -t "$image" "$here/vendor" >/dev/null
fi

demo="$(cd "$1" && pwd)"
shift
modes=("$@")
if [ "${#modes[@]}" -eq 0 ]; then modes=(online offline); fi

blocked=(github.com api.github.com codeload.github.com raw.githubusercontent.com
  objects.githubusercontent.com npm.pkg.github.com maven.pkg.github.com ghcr.io
  pkg-containers.githubusercontent.com)

run_mode() {
  local mode="$1" args
  # shellcheck disable=SC2206 # KIT_VENDOR_RUN_ARGS 는 낱말로 나눠 쓴다.
  args=(--rm --ipc=host ${KIT_VENDOR_RUN_ARGS:-} -v "$demo:/demo:ro" -v "$here/vendor/demo-check.sh:/check.sh:ro")
  if [ "$mode" = online ]; then
    for host in "${blocked[@]}"; do args+=(--add-host "$host:127.0.0.1"); done
  else
    args+=(--network none)
  fi
  echo "### $mode"
  docker run "${args[@]}" "$image" sh /check.sh "$mode"
}

# 모드마다 한 줄씩 앞에 이름을 달아 섞인 기록에서도 갈라 읽는다. 하나라도 실패하면 실패.
pids=()
for mode in "${modes[@]}"; do
  (
    set +e
    run_mode "$mode" 2>&1 | sed -u "s/^/[$mode] /" | tee -a "${KIT_VENDOR_LOG:-/dev/null}"
    exit "${PIPESTATUS[0]}"
  ) &
  pids+=($!)
done
status=0
for i in "${!pids[@]}"; do
  wait "${pids[$i]}" || { echo "실패: ${modes[$i]}" >&2; status=1; }
done
exit "$status"
