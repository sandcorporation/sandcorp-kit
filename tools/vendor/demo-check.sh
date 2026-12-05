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

if [ "$mode" = online ]; then rm -rf vendor/wheelhouse vendor/npm-cache; fi
# npm 설치는 파이썬 설치·백엔드 시험과 겹친다 — 시험은 코어 하나라 코어 넷을 나눠도 남는다(#241). 로그는
# 따로 받아 끝난 뒤에 찍는다.
(cd web && if [ "$mode" = online ]; then
  # 공개 레지스트리 요청이 멈추면 작업 한도(10분)까지 먹는다(#229) — 요청 하나는 20초에서 끊고 한 번만 다시 한다.
  # 최악은 20 + 1(대기) + 20 = 41초라 한도 안에 실패로 끝나 로그가 남는다(재시도 3회면 91초).
  # 어느 요청에서 기다렸는지 남기도록 http 수준으로 적는다.
  npm ci --no-audit --no-fund --fetch-timeout=20000 --fetch-retries=1 --fetch-retry-mintimeout=1000 \
    --fetch-retry-maxtimeout=5000 --loglevel=http
else
  npm ci --offline --no-audit --no-fund --cache ../vendor/npm-cache
fi) > /tmp/npm.log 2>&1 &
npm_pid=$!
export TEST_CPU_LIMIT=1.5 GIT_SSH_COMMAND=false
if [ "$mode" = online ]; then
  uv sync --locked
else
  # uv sync 는 잠금의 PyPI 주소로만 받는다 — 잠금을 그대로(판·해시) 내보내 휠하우스에서 깐다.
  uv export --frozen --format requirements-txt --all-groups --no-emit-project -q -o /tmp/requirements.txt
  uv venv -q
  uv pip sync --offline --no-index --find-links vendor/wheelhouse /tmp/requirements.txt
fi
# .pyc 를 미리 만든다(새 venv 라 시험이 첫 import 마다 컴파일한다, #161).
uv run --no-sync python -m compileall -q -j 0 . > /dev/null 2>&1 || true
stage 파이썬설치
# 데모 pytest 전체는 완전 차단 모드에서만 돈다 — 두 모드는 같은 잠금(판·해시)을 깔고, 휠하우스로 까는 쪽이
# 더 빡빡하다. 공개 레지스트리 쪽은 설정 점검과 시험 수집(import 가능)만 본다(#241).
if [ "$mode" = online ]; then
  DEMO_MODE=1 uv run --no-sync python manage.py check
  uv run --no-sync pytest -q --collect-only
else
  uv run --no-sync pytest -q
fi
echo "== 백엔드 시험"
stage 백엔드시험

cd web
# 타입 다섯은 두 모드가 나눠 돈다 — 타입 사이의 차이는 설치 길과 무관하니 모드마다 모든 타입을 되풀이하지
# 않는다(타입 다섯 전부·시각 기준선은 키트 저장소 `web` 잡). 모든 타입이 한 번씩은 고객 저장소 꼴로 돈다.
if [ "$mode" = online ]; then themes=t1-classic,t2-minimal,t3-dark; else themes=t4-dense,t5-mobile; fi
themes_list="$(echo "$themes" | tr , ' ')"
# 포트는 playwright.config.ts 와 같다(타입 순서대로 3101~3105).
port_of() { case "$1" in t1-classic) echo 3101;; t2-minimal) echo 3102;; t3-dark) echo 3103;; t4-dense) echo 3104;; t5-mobile) echo 3105;; esac; }
origins=""
for theme in $themes_list; do origins="$origins${origins:+,}http://localhost:$(port_of "$theme")"; done
# Django(마이그레이션·씨앗)는 npm 설치·빌드와 겹쳐 미리 띄운다 — Playwright 가 `KIT_E2E_DJANGO_UP=1` 이면 떠 있는
# 서버를 받는다(키트 저장소 `web` 잡과 같은 길, #227). 백엔드 시험이 끝난 뒤라 시험과 코어를 다투지 않는다.
DJANGO_PORT=8765 DEMO_WEB_ORIGINS="$origins" setsid ./e2e/serve-django.sh > /tmp/django.log 2>&1 &
django=$!
# 컨테이너는 --rm 이라 미리 띄운 서버의 로그는 실패 때 여기서 찍지 않으면 사라진다.
dump_logs() {
  echo "== django.log (끝 60줄)"; tail -60 /tmp/django.log 2>/dev/null || true
  for t in $themes_list; do echo "== next-$t.log (끝 20줄)"; tail -20 "/tmp/next-$t.log" 2>/dev/null || true; done
}
wait "$npm_pid" || { cat /tmp/npm.log; exit 1; }
cat /tmp/npm.log
stage npm설치
# 린트·타입 검사는 빌드와 겹친다(빌드가 코어를 여럿 쓴다). 소스는 두 모드가 같아 완전 차단 모드에서만 돈다(#241).
if [ "$mode" = offline ]; then
  (npm run lint && npm run typecheck) > /tmp/check.log 2>&1 &
else
  echo "린트·타입은 완전 차단 모드에서 본다" > /tmp/check.log &
fi
check=$!
DJANGO_URL=http://127.0.0.1:8765 npm run build
# Next 서버도 빌드 직후 띄워 린트·타입 기다림과 겹친다(`KIT_E2E_NEXT_UP=1`).
for theme in $themes_list; do
  DJANGO_URL=http://127.0.0.1:8765 KIT_THEME="$theme" setsid npx next start -p "$(port_of "$theme")" \
    > "/tmp/next-$theme.log" 2>&1 &
  echo $! > "/tmp/next-$theme.pid"
done
wait "$check" || { cat /tmp/check.log; exit 1; }
cat /tmp/check.log
stage 린트타입빌드
# 미리 띄운 서버가 응답할 때까지 기다린다 — 아직 응답하지 않는 서버를 Playwright 가 또 띄우려다 포트가
# 부딪치지 않게 여기서 먼저 확인한다. 고정 sleep 은 없다.
ready=""
for _ in $(seq 1200); do
  probe http://127.0.0.1:8765/healthz && ready=1 && break
  kill -0 "$django" 2>/dev/null || break
  sleep 0.1
done
[ -n "$ready" ] || { dump_logs; exit 1; }
for theme in $themes_list; do
  ready=""
  for _ in $(seq 1200); do
    probe "http://localhost:$(port_of "$theme")/login" && ready=1 && break
    # 서버가 벌써 죽었으면 작업 한도까지 기다리지 않고 로그를 찍고 끝낸다.
    kill -0 "$(cat "/tmp/next-$theme.pid")" 2>/dev/null || break
    sleep 0.1
  done
  [ -n "$ready" ] || { echo "Next 서버($theme)가 응답하지 않는다"; dump_logs; exit 1; }
done
stage 서버준비
KIT_THEMES=$themes KIT_VISUAL=0 KIT_E2E_DJANGO_UP=1 KIT_E2E_NEXT_UP=1 npx playwright test --reporter=list || {
  dump_logs
  exit 1
}
stage 브라우저시험
echo "== 프런트 빌드·브라우저 시험 통과($mode)"
