#!/usr/bin/env bash
# 워크플로 파일의 문법·식 검사. 파싱이 깨진 pr-check.yml 은 검사가 아예 뜨지 않으므로 따로 돈다.
#   tools/actionlint.sh
# 판과 sha256 을 고정해 받는다. PATH 에 같은 판이 있으면 받지 않는다.
set -euo pipefail
version=1.7.12
sha256=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8 # linux_amd64.tar.gz
cd "$(dirname "$0")/.."

if command -v actionlint > /dev/null 2>&1 && [ "$(actionlint --version | head -1)" = "$version" ]; then
  exec actionlint
fi
dir="$(mktemp -d)"
trap 'rm -rf "$dir"' EXIT
curl -fsSL -o "$dir/actionlint.tar.gz" \
  "https://github.com/rhysd/actionlint/releases/download/v$version/actionlint_${version}_linux_amd64.tar.gz"
echo "$sha256  $dir/actionlint.tar.gz" | sha256sum -c -
tar -xzf "$dir/actionlint.tar.gz" -C "$dir" actionlint
"$dir/actionlint"
