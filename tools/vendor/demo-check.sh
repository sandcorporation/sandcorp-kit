#!/usr/bin/env sh
# 컨테이너 안: 고객 저장소(/demo, 읽기 전용)를 복사해 데모 백엔드·프런트를 빌드하고 시험한다.
#   online  — 공개 레지스트리(PyPI·npm)만 열림, vendor/ 의 제3자 의존성은 지우고 시작
#   offline — 네트워크 없음(--network none), vendor/wheelhouse·npm-cache 만으로
set -eu
mode="$1"
cp -a /demo /work
cd /work

probe() { python3 -c "import sys,urllib.request as u; u.urlopen(sys.argv[1], timeout=5)" "$1" >/dev/null 2>&1; }
if [ "$mode" = online ]; then
  probe https://pypi.org/simple/django/ || { echo "PyPI 에 닿지 않는다"; exit 1; }
  probe https://registry.npmjs.org/zod || { echo "npm 레지스트리에 닿지 않는다"; exit 1; }
  ! probe https://github.com/ || { echo "github.com 이 열려 있다"; exit 1; }
  ! probe https://npm.pkg.github.com/ || { echo "GitHub Packages 가 열려 있다"; exit 1; }
else
  ! probe https://pypi.org/simple/ || { echo "네트워크가 열려 있다"; exit 1; }
fi
echo "== 네트워크 확인($mode)"

(cd vendor && sha256sum --quiet -c SHA256SUMS)
echo "== SHA256SUMS"

export TEST_CPU_LIMIT=1.5 GIT_SSH_COMMAND=false
if [ "$mode" = online ]; then
  rm -rf vendor/wheelhouse vendor/npm-cache
  uv sync --locked
else
  # uv sync 는 잠금의 PyPI 주소로만 받는다 — 잠금을 그대로(판·해시) 내보내 휠하우스에서 깐다.
  uv export --frozen --format requirements-txt --all-groups --no-emit-project -q -o /tmp/requirements.txt
  uv venv -q
  uv pip sync --offline --no-index --find-links vendor/wheelhouse /tmp/requirements.txt
fi
# 데모 Django(마이그레이션·씨앗)와 프런트 설치(npm ci)는 백엔드 시험과 겹쳐 돈다(#161) — 브라우저 시험은
# `KIT_E2E_DJANGO_UP` 으로 떠 있는 Django 를 쓴다. .pyc 도 미리 만든다(새 venv 라 시험이 첫 import 마다 컴파일한다).
uv run --no-sync python -m compileall -q -j 0 . > /dev/null 2>&1 || true
DJANGO_PORT=8765 \
DEMO_WEB_ORIGINS=http://localhost:3101,http://localhost:3102,http://localhost:3103,http://localhost:3104,http://localhost:3105 \
  sh web/e2e/serve-django.sh > /tmp/django.log 2>&1 &
django=$!
(
  cd web
  if [ "$mode" = online ]; then
    npm ci --no-audit --no-fund
  else
    npm ci --offline --no-audit --no-fund --cache ../vendor/npm-cache
  fi
) > /tmp/npm-ci.log 2>&1 &
npm_ci=$!
uv run --no-sync pytest -q
echo "== 백엔드 시험"
wait "$npm_ci" || { cat /tmp/npm-ci.log; exit 1; }
cat /tmp/npm-ci.log

cd web
# 린트·타입 검사는 빌드와 겹친다.
(npm run lint && npm run typecheck) > /tmp/check.log 2>&1 &
check=$!
DJANGO_URL=http://127.0.0.1:8765 npm run build
wait "$check" || { cat /tmp/check.log; exit 1; }
cat /tmp/check.log
# 떠 있는 Django 가 응답할 때까지(최대 60초) — 아직 뜨는 중에 브라우저 시험이 같은 자리를 또 띄우지 않게.
for _ in $(seq 120); do
  probe http://127.0.0.1:8765/healthz && break
  kill -0 "$django" 2> /dev/null || { cat /tmp/django.log; exit 1; }
  sleep 0.5
done
# 타입 다섯은 두 모드가 나눠 돈다 — 타입 사이의 차이는 설치 길과 무관하니 모드마다 모든 타입을 되풀이하지
# 않는다(타입 다섯 전부·시각 기준선은 키트 저장소 `web` 잡). 모든 타입이 한 번씩은 고객 저장소 꼴로 돈다.
if [ "$mode" = online ]; then themes=t1-classic,t2-minimal,t3-dark; else themes=t4-dense,t5-mobile; fi
KIT_E2E_DJANGO_UP=1 KIT_THEMES=$themes KIT_VISUAL=0 npx playwright test
echo "== 프런트 빌드·브라우저 시험 통과($mode)"
