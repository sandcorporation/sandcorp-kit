#!/usr/bin/env bash
# 납품 묶음 시험(design.md §8) — 키트를 `build/vendor` 로 묶어 고객 저장소 꼴 표본(`vendor-check/`)이 그것만으로 빌드·시험되는지 본다.
#   1) 공개 저장소(mavenCentral)와 `vendor/maven` 만 쓰고, 잠금(`gradle.lockfile`)·검증 해시(`verification-metadata.xml`) strict 로 돈다.
#   2) 의존성을 한 번 받은 뒤 `--offline` 으로 다시 돌려 네트워크 없이도 되는지 본다.
# 사용: spring/tools/vendor-check.sh [작업 폴더]   (기본: 임시 폴더, 끝나면 남긴다)
set -euo pipefail
cd "$(dirname "$0")/.."
root="$(pwd)"
work="${1:-$(mktemp -d)}"
./gradlew --no-daemon -q kitVendor
rm -rf "$work/customer" && mkdir -p "$work/customer"
cp -R vendor-check/. "$work/customer/"
mkdir -p "$work/customer/vendor" && cp -R build/vendor/. "$work/customer/vendor/"
( cd "$work/customer/vendor" && shasum -a 256 -c SHA256SUMS --quiet )
cd "$work/customer"
./gradlew --no-daemon test --dependency-verification=strict -PvendorDir=vendor
./gradlew --no-daemon test --dependency-verification=strict -PvendorDir=vendor --offline --rerun-tasks
echo "납품 묶음 시험 통과: $work/customer ($root)"
