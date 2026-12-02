plugins { id("kit.library-conventions") }

dependencies {
    api(project(":kit-core"))
    api(project(":kit-perm"))
    api(project(":kit-audit"))
    // 승인 큐가 MCP 사람 승인 도구(`ProposalQueue`)를 구현한다.
    api(project(":kit-mcp"))

    testImplementation(project(":conformance"))
    testImplementation("org.springframework.boot:spring-boot-starter-data-jpa-test")
    testRuntimeOnly("com.h2database:h2")
}
