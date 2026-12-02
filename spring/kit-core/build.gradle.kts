plugins { id("kit.library-conventions") }

dependencies {
    api("org.springframework.boot:spring-boot-starter")
    api("org.springframework.boot:spring-boot-starter-data-jpa")
    api("org.springframework.boot:spring-boot-starter-jackson")
    api("org.jetbrains.kotlin:kotlin-reflect")
    api("org.flywaydb:flyway-core")
    runtimeOnly("org.flywaydb:flyway-database-postgresql")
    compileOnly("org.springframework.boot:spring-boot-starter-web")

    testImplementation(project(":conformance"))
    testImplementation("org.springframework.boot:spring-boot-starter-data-jpa-test")
    testRuntimeOnly("com.h2database:h2")
}
