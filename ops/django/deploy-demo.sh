#!/usr/bin/env bash
# 공개 데모 이미지를 받아 교체한다: 받기 → 데이터베이스 → 마이그레이션·시드·데모 점검 → 교체(컨테이너 헬스를 기다린다).
# 헬스가 실패하면 앞에 떠 있던 이미지로 되돌린다. 운영 서버에서는 빌드하지 않는다.
# Jenkinsfile(sandcorpDeploy)이 배포 에이전트에서 부른다. compose 파일은 체크아웃(이 스크립트 옆)의 것이고,
# 설정(비밀값)은 KIT_DEMO_DIR(Jenkins 전역 변수, 필수 — 기본값 없음)의 .env 를 compose 에 --env-file 로 넘긴다.
# 다른 앱이 쓰는 전역 변수와 섞이지 않게 이 앱 전용 이름만 읽는다.
# 헬스는 컨테이너 기준이다 — 앱의 /healthz(compose 의 app healthcheck)와 워커 박동(worker healthcheck).
# Jenkins 실행기는 호스트가 아니라 컨테이너 안에서 돌 수 있어 호스트 포트(127.0.0.1:<포트>)로는 닿지 않는다.
#
#   APP_IMAGE=<이미지 참조> ops/django/deploy-demo.sh      (Jenkins 가 준다. KIT_IMAGE 도 된다)
#   ops/django/deploy-demo.sh <이미지 참조>                 예) <레지스트리>/<이름>:<커밋 sha>
#
# 환경 변수(모두 선택, .env 에 있어도 된다):
#   KIT_DEMO_DIR     (필수) .env 가 있는 폴더 — 비면 교체 전에 1 로 멈춘다
#   KIT_PROJECT      compose 프로젝트 이름(기본 kit-demo). 바꾸면 떠 있는 묶음과 다른 묶음이 생긴다.
#   KIT_DEMO_BIND    앱 포트를 여는 호스트 주소(기본 127.0.0.1). 모든 인터페이스(0.0.0.0)는 거부한다.
#   KIT_DEMO_PORT    앱 포트(기본 18700)
#   KIT_DEMO_WAIT    교체한 컨테이너가 healthy 가 되기를 기다리는 초(기본 90)
#
# 종료 코드: 0 교체 완료, 1 교체 전에 실패(떠 있던 서비스는 그대로),
#           2 교체 중·뒤에 실패(앞 이미지로 되돌리는 데 성공했든 못 했든 — 어느 쪽인지는 출력의 마지막 줄을 본다).
# 실패 출력은 공개 PR 댓글에 실릴 수 있다 — 경로·주소·환경 값을 찍지 않는다(앱 로그도 덤프하지 않는다).
# 마이그레이션은 되돌리지 않는다 — 앞 이미지로 돌아가도 데이터베이스는 새 판 그대로다(데모는 매일 초기화된다).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
image="${1:-${APP_IMAGE:-${KIT_IMAGE:-}}}"
[ -n "$image" ] || { echo "이미지 참조가 없다(APP_IMAGE 또는 첫 인자)" >&2; exit 1; }
case "$image" in *[[:space:]]*) echo "이미지 참조에 공백이 있다" >&2; exit 1 ;; esac
[ -n "${KIT_DEMO_DIR:-}" ] || { echo "KIT_DEMO_DIR 이 비었다" >&2; exit 1; }
envdir="$(cd "$KIT_DEMO_DIR" 2>/dev/null && pwd)" || { echo "KIT_DEMO_DIR 에 들어갈 수 없다" >&2; exit 1; }
envfile="$envdir/.env"
[ -f "$envfile" ] || { echo "KIT_DEMO_DIR 에 .env 가 없다" >&2; exit 1; }

export KIT_PROJECT="${KIT_PROJECT:-kit-demo}"
# compose 의 서비스 env_file 도 같은 파일을 쓴다(compose.demo.yml).
export KIT_ENV_FILE="$envfile"
unset COMPOSE_PROJECT_NAME COMPOSE_FILE
compose=(docker compose --env-file "$envfile"
  -f "$here/compose.yml" -f "$here/compose.public.yml" -f "$here/compose.demo.yml")

# .env 에서 값 하나(없으면 빈 값). source 하지 않는다 — 값에 쉘 기호가 있어도 안전하다.
env_value() { sed -n "s/^$1=//p" "$envfile" | tail -1; }

bind="${KIT_DEMO_BIND:-$(env_value KIT_DEMO_BIND)}"
port="${KIT_DEMO_PORT:-$(env_value KIT_DEMO_PORT)}"
export KIT_DEMO_BIND="${bind:-127.0.0.1}" KIT_DEMO_PORT="${port:-18700}"
case "$KIT_DEMO_BIND" in
  0.0.0.0 | :: | "[::]") echo "KIT_DEMO_BIND 에 모든 인터페이스는 쓰지 않는다" >&2; exit 1 ;;
esac
wait_seconds="${KIT_DEMO_WAIT:-90}"

step() { echo "== $*"; }
[ -n "${KIT_TRUSTED_PROXIES:-$(env_value KIT_TRUSTED_PROXIES)}" ] \
  || echo "경고: KIT_TRUSTED_PROXIES 가 비어 있다 — 앞단 프록시 뒤의 방문자가 모두 한 IP 로 보여 한도가 함께 걸린다" >&2

# 헬스: 교체한 app·worker 컨테이너의 healthcheck 가 healthy 인가(docker inspect — 호스트 포트에 붙지 않는다).
# 기다림은 swap 의 `up --wait` 가 한다 — 여기는 그 결과를 한 번 확인할 뿐이다(unhealthy 면 바로 실패).
healthy() {
  local service container state
  for service in app worker; do
    container="$("${compose[@]}" ps -q "$service" 2>/dev/null | head -1)"
    [ -n "$container" ] || return 1
    state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container" 2>/dev/null)" || return 1
    [ "$state" = healthy ] || return 1
  done
}

# 지금 떠 있는 앱의 이미지(없으면 빈 값). 되돌릴 곳이다. compose 가 읽는 데는 KIT_IMAGE 가 필요하다.
export KIT_IMAGE="$image"
previous="$(docker inspect --format '{{.Config.Image}}' "$("${compose[@]}" ps -q app 2>/dev/null | head -1)" 2>/dev/null || true)"

step "이미지 받기"
if ! "${compose[@]}" pull --quiet migrate; then
  # 받기가 막혀도 같은 이미지가 이미 서버에 있으면(되돌리기·재시도) 그것으로 간다.
  docker image inspect "$image" > /dev/null 2>&1 || { echo "이미지를 받지 못했다" >&2; exit 1; }
  echo "경고: 받기에 실패해 서버에 있는 이미지를 쓴다" >&2
fi

step "데이터베이스"
"${compose[@]}" up -d --no-build --wait db || exit 1

step "마이그레이션·시드·데모 점검"
"${compose[@]}" run --rm --no-deps migrate || { echo "마이그레이션·점검 실패 — 교체하지 않았다" >&2; exit 1; }

step "교체"
swap() { "${compose[@]}" up -d --no-build --no-deps --wait --wait-timeout "$wait_seconds" app worker watchdog && healthy; }
if swap; then
  echo "== 완료: $image"
  exit 0
fi

echo "교체 뒤 헬스 확인 실패" >&2
if [ -z "$previous" ] || [ "$previous" = "$image" ]; then
  echo "되돌릴 앞 이미지가 없다" >&2
  exit 2
fi
step "앞 이미지로 되돌림"
export KIT_IMAGE="$previous"
if swap; then
  echo "되돌렸다: $previous" >&2
  exit 2
fi
echo "되돌리기도 실패했다 — 손으로 본다" >&2
exit 2
