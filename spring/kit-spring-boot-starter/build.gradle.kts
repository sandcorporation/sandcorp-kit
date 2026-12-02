plugins { id("kit.library-conventions") }

dependencies {
    api(project(":kit-core"))
    api(project(":kit-perm"))
    api(project(":kit-audit"))
    api(project(":kit-auth"))
    api(project(":kit-mcp"))
    api(project(":kit-notify"))
    api(project(":kit-sheets"))
    api(project(":kit-ai"))
    compileOnly("org.springframework.boot:spring-boot-starter-web")
    compileOnly("org.springframework.security:spring-security-core")

    testImplementation("org.springframework.boot:spring-boot-starter-web")
    testImplementation("org.springframework.security:spring-security-core")
    testImplementation("org.springframework.boot:spring-boot-starter-webmvc-test")
    testRuntimeOnly("com.h2database:h2")
}
