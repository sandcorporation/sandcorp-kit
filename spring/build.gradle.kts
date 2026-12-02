// 공통 설정은 build-logic 의 kit.library-conventions 에 있다. 각 모듈이 그 플러그인을 쓴다.
//
// 납품 묶음(design.md §8) — `./gradlew kitVendor` 가 `build/vendor/` 에 고객 저장소 `vendor/` 꼴을 만든다:
//   maven/kr/co/sandcorp/kit/<모듈>/<판>/   jar·sources jar·POM·Gradle 모듈 메타데이터(.module)·체크섬
//   src/sandcorp-kit-spring-<판>.tar.gz     빌드 가능한 키트 전체 소스
//   SHA256SUMS                              위 모든 파일의 SHA-256
// 고객 저장소는 `maven { url = uri("vendor/maven") }` + `gradle.lockfile` + `gradle/verification-metadata.xml` 로 가리킨다.

val kitVersion: String = providers.gradleProperty("kitVersion").get()
val vendorDir = layout.buildDirectory.dir("vendor")
val shipped = listOf("kit-core", "kit-audit", "kit-perm", "kit-auth", "kit-mcp", "kit-notify", "kit-sheets", "kit-ai", "kit-spring-boot-starter")

val vendorMaven by tasks.registering {
    group = "distribution"
    description = "납품용 로컬 Maven 저장소를 build/vendor/maven 에 만든다"
    dependsOn(shipped.map { ":$it:publishAllPublicationsToVendorRepository" })
}

val vendorSource by tasks.registering(Tar::class) {
    group = "distribution"
    description = "빌드 가능한 키트 전체 소스 묶음"
    archiveFileName.set("sandcorp-kit-spring-$kitVersion.tar.gz")
    destinationDirectory.set(vendorDir.map { it.dir("src") })
    compression = Compression.GZIP
    isPreserveFileTimestamps = false
    isReproducibleFileOrder = true
    from(projectDir) {
        include("build.gradle.kts", "settings.gradle.kts", "gradle.properties", "gradlew", "gradlew.bat", "gradle/**", "build-logic/**", "conformance/**", "example/**")
        include(shipped.map { "$it/**" })
        exclude("**/build/**", "**/.gradle/**", "**/.kotlin/**")
        into("sandcorp-kit-spring-$kitVersion")
    }
}

val kitVendor by tasks.registering {
    group = "distribution"
    description = "납품 묶음(maven·src·SHA256SUMS)을 build/vendor 에 만든다"
    dependsOn(vendorMaven, vendorSource)
    doLast {
        val root = vendorDir.get().asFile
        val digest = { file: File -> java.security.MessageDigest.getInstance("SHA-256").digest(file.readBytes()).joinToString("") { "%02x".format(it) } }
        val lines = root.walkTopDown().filter { it.isFile && it.name != "SHA256SUMS" }.map { it.relativeTo(root).invariantSeparatorsPath to digest(it) }
            .sortedBy { it.first }.map { "${it.second}  ${it.first}" }.toList()
        root.resolve("SHA256SUMS").writeText(lines.joinToString("\n", postfix = "\n"))
    }
}
