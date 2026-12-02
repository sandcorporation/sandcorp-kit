plugins { id("kit.library-conventions") }

dependencies {
    api(project(":kit-core"))
    api(project(":kit-audit"))
    api(project(":kit-perm"))
    // JWT 서명·검증(Nimbus JOSE+JWT)과 비밀번호 해시(BCrypt). 인가 서버 필터 체인은 쓰지 않는다 — 명세 벡터의 규칙(resource·grant 판·CIMD)이 키트 도메인 코드이다.
    api("org.springframework.security:spring-security-oauth2-jose")
    api("org.springframework.security:spring-security-crypto")
    compileOnly("org.springframework.boot:spring-boot-starter-web")

    testImplementation(project(":conformance"))
    testImplementation("org.springframework.boot:spring-boot-starter-data-jpa-test")
    testRuntimeOnly("com.h2database:h2")
}
