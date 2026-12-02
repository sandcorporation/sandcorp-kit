# sandcorp-kit — Spring(Kotlin)

`kr.co.sandcorp.kit:kit-<모듈>` — Gradle 다중 모듈. 규약·적합성 벡터는 `../spec/`, 동작의 참고 구현은 `../django/`.

```sh
./gradlew build                    # 빌드·시험·벡터 (JDK 21 toolchain)
./gradlew :kit-core:test --tests '*PhoneVectorsTest*'
./gradlew :example:bootRun         # 예제 앱(H2 메모리)
./gradlew kitVendor                # 납품 묶음 → build/vendor/{maven,src,SHA256SUMS}
tools/vendor-check.sh              # 묶음만으로(샌드코프 저장소 없이) 고객 저장소 표본이 빌드·시험되는지
./gradlew resolveAndLockAll --write-locks   # 의존성을 바꾼 뒤 gradle.lockfile 갱신
```

| 모듈 | 내용 |
|---|---|
| `kit-core` | 오류·전이표·Slot/Adapter/Registry·바깥 HTTP 관문·운영 설정·이벤트 구독·전화번호 |
| `kit-spring-boot-starter` | 자동 구성(`KitAutoConfiguration`·`KitWebAutoConfiguration`) |
| `conformance` | `spec/vectors/` 읽기·실행 도우미(시험 전용, 납품 안 함) |
| `example` | 예제 앱 — 데모 백엔드, 시나리오 시험 `ScenarioTest` |
| `vendor-check` | 고객 저장소 꼴 표본(잠금·검증 해시) |

의존성 판은 `gradle/libs.versions.toml` 한 곳에서 고정하고 `gradle.lockfile` 로 잠근다. 고객 저장소는 `maven { url = uri("vendor/maven") }` 로 키트를, 공개 저장소로 나머지를 받는다.
