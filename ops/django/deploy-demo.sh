#!/usr/bin/env bash
# 공개 데모 이미지(앱·화면 둘)를 받아 교체한다: 받기 → 데이터베이스 → 마이그레이션·시드·데모 점검 → 교체(컨테이너 헬스를 기다린다).
# 헬스가 실패하면 앞에 떠 있던 두 이미지로 되돌린다. 운영 서버에서는 빌드하지 않는다.
# Jenkinsfile(sandcorpDeploy)이 배포 에이전트에서 부른다. compose 파일은 체크아웃(이 스크립트 옆)의 것이고,
# 설정(비밀값)은 KIT_DEMO_DIR(Jenkins 전역 변수, 필수 — 기본값 없음)의 .env 를 compose 에 --env-file 로 넘긴다.
# 다른 앱이 쓰는 전역 변수와 섞이지 않게 이 앱 전용 이름만 읽는다.
# 헬스는 컨테이너 기준이다 — 앱의 /healthz(compose 의 app healthcheck)·워커 박동(worker healthcheck)·화면의 /login(web healthcheck).
# Jenkins 실행기는 호스트가 아니라 컨테이너 안에서 돌 수 있어 호스트 포트(127.0.0.1:<포트>)로는 닿지 않는다.
#
#   APP_IMAGE=<앱 이미지> WEB_IMAGE=<화면 이미지> ops/django/deploy-demo.sh      (Jenkins 가 준다. KIT_IMAGE·KIT_WEB_IMAGE 도 된다)
#   ops/django/deploy-demo.sh <앱 이미지> <화면 이미지>                          예) <레지스트리>/<이름>:<커밋 sha>
#
# 환경 변수(모두 선택, .env 에 있어도 된다):
#   KIT_DEMO_DIR     (필수) .env 가 있는 폴더 — 비면 교체 전에 1 로 멈춘다
#   KIT_PROJECT      compose 프로젝트 이름(기본 kit-demo). 바꾸면 떠 있는 묶음과 다른 묶음이 생긴다.
#   KIT_DEMO_BIND    바깥 포트(화면)를 여는 호스트 주소(기본 127.0.0.1). 모든 인터페이스(0.0.0.0)는 거부한다.
#   KIT_DEMO_PORT    바깥 포트(기본 18700) — 하나뿐이다. 앱은 포트를 열지 않는다
#   KIT_DEMO_WAIT    교체한 컨테이너가 healthy 가 되기를 기다리는 초(기본 90)
#
# 종료 코드: 0 교체 완료, 1 교체 전에 실패(떠 있던 서비스는 그대로),
#           2 교체 중·뒤에 실패(앞 이미지로 되돌리는 데 성공했든 못 했든 — 어느 쪽인지는 출력의 마지막 줄을 본다).
# 실패 출력은 공개 PR 댓글에 실릴 수 있다 — 경로·주소·환경 값을 찍지 않는다(앱 로그도 덤프하지 않는다).
# 시드 판 맞춤(교체 뒤)이 실패하면 2 — 이미지는 새 판 그대로다(데이터 문제라 되돌려도 고쳐지지 않는다).
# 마이그레이션은 되돌리지 않는다 — 앞 이미지로 돌아가도 데이터베이스는 새 판 그대로다(데모는 매일 초기화된다).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
image="${1:-${APP_IMAGE:-${KIT_IMAGE:-}}}"
web_image="${2:-${WEB_IMAGE:-${KIT_WEB_IMAGE:-}}}"
[ -n "$image" ] || { echo "앱 이미지 참조가 없다(APP_IMAGE 또는 첫 인자)" >&2; exit 1; }
[ -n "$web_image" ] || { echo "화면 이미지 참조가 없다(WEB_IMAGE 또는 둘째 인자)" >&2; exit 1; }
case "$image$web_image" in *[[:space:]]*) echo "이미지 참조에 공백이 있다" >&2; exit 1 ;; esac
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

# 헬스: 교체한 app·worker·web 컨테이너의 healthcheck 가 healthy 인가(docker inspect — 호스트 포트에 붙지 않는다).
# 기다림은 swap 의 `up --wait` 가 한다 — 여기는 그 결과를 한 번 확인할 뿐이다(unhealthy 면 바로 실패).
healthy() {
  local service container state
  for service in app worker web; do
    container="$("${compose[@]}" ps -q "$service" 2>/dev/null | head -1)"
    [ -n "$container" ] || return 1
    state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container" 2>/dev/null)" || return 1
    [ "$state" = healthy ] || return 1
  done
}

# 지금 떠 있는 앱·화면의 이미지(없으면 빈 값). 되돌릴 곳이다. compose 가 읽는 데는 KIT_IMAGE·KIT_WEB_IMAGE 가 필요하다.
export KIT_IMAGE="$image" KIT_WEB_IMAGE="$web_image"
running_image() {
  docker inspect --format '{{.Config.Image}}' "$("${compose[@]}" ps -q "$1" 2>/dev/null | head -1)" 2>/dev/null || true
}
previous="$(running_image app)"
previous_web="$(running_image web)"

step "이미지 받기"
if ! "${compose[@]}" pull --quiet migrate web; then
  # 받기가 막혀도 같은 이미지가 이미 서버에 있으면(되돌리기·재시도) 그것으로 간다.
  for ref in "$image" "$web_image"; do
    docker image inspect "$ref" > /dev/null 2>&1 || { echo "이미지를 받지 못했다" >&2; exit 1; }
  done
  echo "경고: 받기에 실패해 서버에 있는 이미지를 쓴다" >&2
fi

step "데이터베이스"
"${compose[@]}" up -d --no-build --wait db || exit 1

# 화면(web)이 앱으로 넘기는 요청의 출처는 web 컨테이너다 — 그 망(compose 기본 망)도 신뢰 프록시에 더해야 앞단 프록시가 보낸
# X-Forwarded-For 를 읽어 방문자 IP 별 한도가 걸린다(앱은 오른쪽부터 신뢰 프록시를 건너뛴다). .env 의 값은 그대로 두고 더한다.
network_subnet="$(docker network inspect "${KIT_PROJECT}_default" -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' 2>/dev/null | awk '{print $1}')"
if [ -n "$network_subnet" ]; then
  trusted="${KIT_TRUSTED_PROXIES:-$(env_value KIT_TRUSTED_PROXIES)}"
  export KIT_TRUSTED_PROXIES="${trusted:+$trusted,}$network_subnet"
fi

step "마이그레이션·시드·데모 점검"
"${compose[@]}" run --rm --no-deps migrate || { echo "마이그레이션·점검 실패 — 교체하지 않았다" >&2; exit 1; }

step "교체"
# 앱을 먼저, 그다음 화면 — 앞 판은 앱이 바깥 포트를 쥐고 있어, 같은 호출로 올리면 화면이 그 포트를 두고 부딪힐 수 있다.
swap() {
  "${compose[@]}" up -d --no-build --no-deps --wait --wait-timeout "$wait_seconds" app worker watchdog \
    && "${compose[@]}" up -d --no-build --no-deps --wait --wait-timeout "$wait_seconds" web \
    && healthy
}
# 시드 판: 이미지의 시드 코드 판이 DB 에 남은 판과 다르면(옛 시드가 남은 채 새 이미지가 올라온 경우) 초기화를 한 번 돌린다.
# 같으면 아무것도 지우지 않는다. 출력은 명령이 찍는 한 줄(seed_version=…)뿐이다 — 실패하면 그 출력은 버린다.
seed_version() {
  local out
  out="$("${compose[@]}" exec -T worker python manage.py demo_reset --if-stale 2>/dev/null)" || return 1
  case "$out" in
    *seed_version=reset*) echo "시드 판이 달라 초기화했다" ;;
    *seed_version=current*) echo "시드 판이 같다" ;;
    *) return 1 ;;
  esac
}

if swap; then
  step "시드 판"
  if ! seed_version; then
    echo "시드 판 맞춤에 실패했다 — 교체한 이미지는 그대로다(앞 이미지로 되돌리지 않는다)" >&2
    exit 2
  fi
  echo "== 완료: $image $web_image"
  exit 0
fi

echo "교체 뒤 헬스 확인 실패" >&2
if [ -z "$previous" ] || [ -z "$previous_web" ] || { [ "$previous" = "$image" ] && [ "$previous_web" = "$web_image" ]; }; then
  echo "되돌릴 앞 이미지가 없다" >&2
  exit 2
fi
step "앞 이미지로 되돌림"
export KIT_IMAGE="$previous" KIT_WEB_IMAGE="$previous_web"
if swap; then
  echo "되돌렸다: $previous $previous_web" >&2
  exit 2
fi
echo "되돌리기도 실패했다 — 손으로 본다" >&2
exit 2
