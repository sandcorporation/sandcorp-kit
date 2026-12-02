import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    `java-library`
    `maven-publish`
    id("org.jetbrains.kotlin.jvm")
    id("org.jetbrains.kotlin.plugin.spring")
    id("org.jetbrains.kotlin.plugin.jpa")
}

group = "kr.co.sandcorp.kit"
version = providers.gradleProperty("kitVersion").get()

val catalog = extensions.getByType<VersionCatalogsExtension>().named("libs")
val springBootVersion: String = catalog.findVersion("spring-boot").get().requiredVersion
val springAiVersion: String = catalog.findVersion("spring-ai").get().requiredVersion

java {
    toolchain { languageVersion.set(JavaLanguageVersion.of(21)) }
    withSourcesJar()
}

allOpen {
    // JPA 엔티티는 지연 로딩용 대리 객체(프록시)를 만들 수 있게 연다.
    annotations("jakarta.persistence.Entity", "jakarta.persistence.MappedSuperclass", "jakarta.persistence.Embeddable")
}

kotlin {
    jvmToolchain(21)
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_21)
        allWarningsAsErrors.set(true)
        freeCompilerArgs.addAll("-Xjsr305=strict")
    }
}

dependencies {
    api(platform("org.springframework.boot:spring-boot-dependencies:$springBootVersion"))
    api(platform("org.springframework.ai:spring-ai-bom:$springAiVersion"))
    testImplementation("org.springframework.boot:spring-boot-starter-test")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
}

tasks.withType<Test>().configureEach {
    useJUnitPlatform()
    // 시험 하나 CPU 한도는 CI 가 1.5초(로컬 1.0초). 벽시계 멈춤 방지는 JUnit 쪽에서.
    systemProperty("junit.jupiter.execution.timeout.default", "10 s")
    // 표 계약 시험(SchemaContractTest)이 환경 변수로 실제 DB 를 고른다 — 바뀌면 시험을 다시 돈다(최신 판정으로 건너뛰지 않는다).
    listOf("KIT_TEST_DB", "KIT_TEST_DB_URL", "KIT_TEST_DB_RESET").forEach { inputs.property(it, providers.environmentVariable(it).orElse("")) }
    testLogging {
        events("failed", "skipped")
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}

dependencyLocking {
    lockAllConfigurations()
}

// 같은 소스는 같은 jar — 납품 묶음의 체크섬이 빌드 시각에 흔들리지 않는다.
tasks.withType<org.gradle.api.tasks.bundling.AbstractArchiveTask>().configureEach {
    isPreserveFileTimestamps = false
    isReproducibleFileOrder = true
}

// `./gradlew resolveAndLockAll --write-locks` — 모든 모듈의 풀 수 있는 설정을 풀어 `gradle.lockfile` 을 쓴다.
tasks.register("resolveAndLockAll") {
    notCompatibleWithConfigurationCache("의존성을 풀어 잠금 파일을 쓴다")
    doFirst { require(gradle.startParameter.isWriteDependencyLocks) { "--write-locks 와 함께 돌린다" } }
    doLast { configurations.filter { it.isCanBeResolved }.forEach { it.resolve() } }
}

publishing {
    publications {
        create<MavenPublication>("maven") {
            from(components["java"])
            pom {
                name.set(project.name)
                description.set("sandcorp-kit ${project.name}")
                licenses { license { name.set("Proprietary — vendor/LICENSE.md") } }
            }
        }
    }
    repositories {
        maven {
            name = "vendor"
            url = uri(rootProject.layout.buildDirectory.dir("vendor/maven"))
        }
    }
}
