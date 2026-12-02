plugins { id("kit.boot-application-conventions") }

dependencies {
    implementation(project(":kit-spring-boot-starter"))
    implementation("org.springframework.boot:spring-boot-starter-web")
    implementation("org.springframework.boot:spring-boot-starter-flyway")
    runtimeOnly("com.h2database:h2")

    testImplementation("org.springframework.boot:spring-boot-starter-webmvc-test")
    testImplementation(project(":conformance"))
    // 표 계약 시험(SchemaContractTest)이 CI 의 PostgreSQL·MySQL 칸에서 실제 DB 로 돈다(KIT_TEST_DB_*).
    testRuntimeOnly("org.postgresql:postgresql")
    testRuntimeOnly("com.mysql:mysql-connector-j")
}
