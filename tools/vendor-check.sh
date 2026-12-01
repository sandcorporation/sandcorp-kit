#!/usr/bin/env bash
# K24 완료 판정 둘(spec/vendor.md): 고객 저장소(kit-vendor demo --with-deps 결과)를 두 컨테이너에서 빌드·시험.
#   ① 공개 레지스트리만 — GitHub·GitHub Packages 는 이름을 막고, 컨테이너에는 ssh 키·git 자격이 없다
#   ② 완전 차단 — --network none, vendor/ 의 제3자 의존성만으로
# 쓰기: tools/vendor-check.sh <고객 저장소> [online|offline]...
set -euo pipefail
demo="$(cd "$1" && pwd)"
shift
modes=("${@:-online offline}")
here="$(cd "$(dirname "$0")" && pwd)"
image=sandcorp-kit-vendor-check
docker build -q -t "$image" "$here/vendor" >/dev/null

blocked=(github.com api.github.com codeload.github.com raw.githubusercontent.com
  objects.githubusercontent.com npm.pkg.github.com maven.pkg.github.com ghcr.io
  pkg-containers.githubusercontent.com)
for mode in ${modes[@]}; do
  args=(--rm --ipc=host -v "$demo:/demo:ro" -v "$here/vendor/demo-check.sh:/check.sh:ro")
  if [ "$mode" = online ]; then
    for host in "${blocked[@]}"; do args+=(--add-host "$host:127.0.0.1"); done
  else
    args+=(--network none)
  fi
  echo "### $mode"
  docker run "${args[@]}" "$image" sh /check.sh "$mode"
done
