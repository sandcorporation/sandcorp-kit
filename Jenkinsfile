@Library('sandcorp') _

// 공개 데모 배포. 이 잡은 production 브랜치 push 로만 돈다.
// 이미지 확인·커밋 상태 sandcorp/deploy 는 공용 라이브러리 sandcorpDeploy 가 맡고,
// 올리는 순서는 ops/django/deploy-demo.sh 에 있다. Jenkins 설정(전역 변수)에서 받는 값:
//   DEPLOY_AGENT   배포를 도는 에이전트 라벨
//   KIT_DEMO_DIR   .env 가 있는 폴더(compose 파일은 체크아웃의 것이다)
// DEPLOY_DIR 은 다른 앱도 쓰는 전역 변수라 읽지 않는다 — 스크립트가 읽는 DEPLOY_DIR 은 아래에서 KIT_DEMO_DIR 로 덮어 준다.

// 비면 라이브러리 기본 에이전트로 가므로 여기서 멈춘다.
if (!env.DEPLOY_AGENT?.trim()) {
  error('Jenkins 설정에 DEPLOY_AGENT 가 없다')
}
if (!env.KIT_DEMO_DIR?.trim()) {
  error('KIT_DEMO_DIR 이 비었다')
}

withEnv(["DEPLOY_DIR=${env.KIT_DEMO_DIR}"]) {
  sandcorpDeploy(
    name: 'Kit Demo',
    deployFrom: 'production',
    deployNode: env.DEPLOY_AGENT,
    images: [[repo: 'ghcr.io/sandcorporation/sandcorp-kit-demo', envVar: 'APP_IMAGE']],
    imageWaitHint: 'https://github.com/sandcorporation/sandcorp-kit/actions/workflows/demo.yml',
    composeProject: 'kit-demo',
    deployScript: 'ops/django/deploy-demo.sh',
    autoRollback: false,
    timeoutMinutes: 10,
  )
}
