plugins { id("kit.library-conventions") }

dependencies {
    api(project(":kit-core"))
    api(project(":kit-audit"))
    api(project(":kit-perm"))
    // 비밀번호 해시(Spring Security crypto). JWT 서명·검증은 JCA(Ed25519·RS256)로 직접 한다 — Nimbus 의 Ed25519 는 Tink 를 끌어온다.
    api("org.springframework.security:spring-security-crypto")
    compileOnly("org.springframework.boot:spring-boot-starter-web")

    testImplementation(project(":conformance"))
    testImplementation("org.springframework.boot:spring-boot-starter-data-jpa-test")
    testRuntimeOnly("com.h2database:h2")
}
