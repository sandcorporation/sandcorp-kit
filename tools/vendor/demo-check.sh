#!/usr/bin/env sh
# 컨테이너 안: 고객 저장소(/demo, 읽기 전용)를 복사해 데모 백엔드·프런트를 빌드하고 시험한다.
#   online  — 공개 레지스트리(PyPI·npm)만 열림, vendor/ 의 제3자 의존성은 지우고 시작
#   offline — 네트워크 없음(--network none), vendor/wheelhouse·npm-cache 만으로
set -eu
mode="$1"
# 단계 시각(컨테이너 시작부터 초) — PR 요약이 크리티컬 패스를 읽는다(#192). `[단계]` 줄만 모은다.
start="$(date +%s)"
stage() { echo "[단계] $(( $(date +%s) - start ))s $1"; }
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
stage 네트워크확인

(cd vendor && sha256sum --quiet -c SHA256SUMS)
echo "== SHA256SUMS"
stage SHA256SUMS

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
# .pyc 를 미리 만든다(새 venv 라 시험이 첫 import 마다 컴파일한다, #161). 데모 Django·npm ci 를 백엔드
# 시험과 겹쳐 보았으나 두 컨테이너가 코어 넷을 나눠 시험이 20초에서 39초로 늘었다 — 겹치지 않는다.
uv run --no-sync python -m compileall -q -j 0 . > /dev/null 2>&1 || true
stage 파이썬설치
uv run --no-sync pytest -q
echo "== 백엔드 시험"
stage 백엔드시험

cd web
if [ "$mode" = online ]; then
  npm ci --no-audit --no-fund
else
  npm ci --offline --no-audit --no-fund --cache ../vendor/npm-cache
fi
stage npm설치
# 린트·타입 검사는 빌드와 겹친다(빌드가 코어를 여럿 쓴다).
(npm run lint && npm run typecheck) > /tmp/check.log 2>&1 &
check=$!
DJANGO_URL=http://127.0.0.1:8765 npm run build
wait "$check" || { cat /tmp/check.log; exit 1; }
cat /tmp/check.log
stage 린트타입빌드
# 타입 다섯은 두 모드가 나눠 돈다 — 타입 사이의 차이는 설치 길과 무관하니 모드마다 모든 타입을 되풀이하지
# 않는다(타입 다섯 전부·시각 기준선은 키트 저장소 `web` 잡). 모든 타입이 한 번씩은 고객 저장소 꼴로 돈다.
if [ "$mode" = online ]; then themes=t1-classic,t2-minimal,t3-dark; else themes=t4-dense,t5-mobile; fi
KIT_THEMES=$themes KIT_VISUAL=0 npx playwright test
stage 브라우저시험
echo "== 프런트 빌드·브라우저 시험 통과($mode)"
