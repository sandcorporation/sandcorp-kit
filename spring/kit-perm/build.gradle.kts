plugins { id("kit.library-conventions") }

dependencies {
    api(project(":kit-core"))
    api(project(":kit-audit"))
    compileOnly("org.springframework.boot:spring-boot-starter-web")
    compileOnly("org.springframework.security:spring-security-core")

    testImplementation(project(":conformance"))
    testImplementation("org.springframework.boot:spring-boot-starter-data-jpa-test")
    testImplementation("org.springframework.security:spring-security-core")
    testRuntimeOnly("com.h2database:h2")
}
