plugins { id("kit.library-conventions") }

dependencies {
    api("org.springframework.boot:spring-boot-starter")
    api("org.springframework.boot:spring-boot-starter-data-jpa")
    api("org.springframework.boot:spring-boot-starter-jackson")
    api("org.jetbrains.kotlin:kotlin-reflect")
    api("org.flywaydb:flyway-core")
    runtimeOnly("org.flywaydb:flyway-database-postgresql")
    runtimeOnly("org.flywaydb:flyway-mysql")
    compileOnly("org.springframework.boot:spring-boot-starter-web")

    testImplementation(project(":conformance"))
    testImplementation(project(":kit-audit"))
    testImplementation(project(":kit-perm")) // 오류 벡터가 perm 의 오류 클래스(RoleProtected)를 읽는다
    testImplementation("org.springframework.boot:spring-boot-starter-data-jpa-test")
    testRuntimeOnly("com.h2database:h2")
}
